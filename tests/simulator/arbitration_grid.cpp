#include "check.hpp"
#include "siant/cluster.hpp"

#include <algorithm>
#include <array>
#include <cstdint>
#include <deque>
#include <iostream>
#include <map>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace {
using namespace siant;

constexpr std::uint32_t payload = 2048;
constexpr std::uint32_t output_base = 4096;
constexpr std::uint8_t pattern = 0x3c;

struct Scenario {
    std::uint32_t nodes;
    Time turnaround, dispatch, timeout;
    std::uint32_t retries, drop_every;
    bool operator==(const Scenario&) const = default;
};

struct Totals {
    std::uint64_t plans = 0, ok = 0, timeout = 0, requests = 0, responses = 0;
    std::uint64_t duplicates = 0, merged = 0, dispatches = 0, transfers = 0;
    unsigned race_checks = 0;
};

struct Fixture {
    Hardware hw;
    Fabric fabric;
    std::deque<Endpoint> devices; // Endpoint addresses remain stable across insertions.
    std::vector<Endpoint*> endpoints;
    std::vector<LogicalBatch> plan;

    explicit Fixture(const Scenario& c) {
        hw.host_dispatch_ns = c.dispatch;
        hw.control.turnaround_ns = hw.ddr.turnaround_ns = hw.data.turnaround_ns = c.turnaround;
        for (std::uint32_t i = 0; i < c.nodes; ++i) {
            const auto id = static_cast<std::uint8_t>(i);
            endpoints.push_back(&devices.emplace_back(fabric.windows(), id));
            endpoints.push_back(&devices.emplace_back(fabric, id));
        }
        // Very short workload deadlines must not interfere with bring-up.
        for (auto* ep : endpoints) {
            Runtime link(*ep, hw, {});
            EQ(link.reset(1).status, Status::ok);
        }
        CHECK(fabric.ddr().allocate({0, payload}, false, Bytes(payload, pattern)));
        CHECK(fabric.ddr().allocate({output_base, payload * c.nodes}, true));
        // Reverse submission order so call order cannot substitute for arbitration.
        for (auto i = c.nodes; i > 0; --i) add_node(i - 1);
    }

    void add_node(std::uint32_t i) {
        const auto node = static_cast<std::uint8_t>(i);
        const auto queue = static_cast<std::uint8_t>(128 + i);
        const auto base = static_cast<std::uint32_t>(plan.size());
        const auto input = 2 * i, output = input + 1;
        CHECK(endpoints.at(2 * i)->memory().allocate({axi, 2 * payload}, 32));
        plan.push_back({queue, {{Op::prefetch, {input, 1, 0, 0, payload}}}, {}, std::nullopt});
        plan.push_back({queue, {{Op::reserve, {output, 1, payload}}}, {}, std::nullopt});
        plan.push_back({node, {{Op::load_async, {axi, input, 1, payload, 1}},
                               {Op::fill, {axi + payload, payload, 0xb5}},
                               {Op::wait, {1}},
                               {Op::store, {axi, output, 1, payload}}},
                        {base + 1, base + 2}, std::nullopt});
        plan.push_back({queue, {{Op::flush, {output, 1, output_base + payload * i, 0, payload}}},
                        {base + 3}, std::nullopt});
    }

    Schedule run(const Scenario& c) {
        // Drop the first response of every Nth logical batch. N=0 disables loss.
        auto inject = [every = c.drop_every](std::uint32_t batch, const LogicalBatch&) {
            const bool drop = every && batch % every == 0;
            return [drop](std::uint64_t response, Bytes&) { return !drop || response != 1; };
        };
        auto result = run_cluster(endpoints, plan, hw, {c.timeout, c.retries, true}, nullptr, inject);
        finish_cluster(result, endpoints, fabric.windows());
        return result;
    }
};

struct Service {
    Slot slot;
    std::uint64_t units;
    bool write;
};
using LaneKey = std::pair<std::string_view, unsigned>;
using Timeline = std::map<LaneKey, std::vector<Service>>;

// Derive durations independently of the simulated clock and cost helpers.
// All products in this fixed grid fit within uint64_t.
Time duration(std::uint64_t count, std::uint64_t rate) {
    return (count * 1'000'000'000 + rate - 1) / rate;
}

Time service_ns(const Hardware& hw, std::string_view lane, const Service& s,
                std::optional<bool> previous) {
    if (lane == "control" || lane == "data" || lane == "ddr") {
        const auto& settings = lane == "control" ? hw.control : lane == "data" ? hw.data : hw.ddr;
        const bool reverse = previous && *previous != s.write;
        return duration(s.units, settings.bytes_per_second) + settings.setup_ns +
               (reverse ? settings.turnaround_ns : 0);
    }
    if (lane == "uart_tx" || lane == "uart_rx") return duration(s.units * 10, hw.baud);
    if (lane == "cpu") return duration(s.units, hw.clock_hz);
    EQ(lane, "host_dispatch");
    return hw.host_dispatch_ns;
}

void check_timeline(Timeline& timeline, const Hardware& hw) {
    for (auto& [lane, services] : timeline) {
        std::sort(services.begin(), services.end(), [](const Service& a, const Service& b) {
            return a.slot.start < b.slot.start;
        });
        Time last = 0;
        std::optional<bool> previous;
        for (const auto& service : services) {
            CHECK(service.slot.start >= last);
            EQ(service.slot.end - service.slot.start, service_ns(hw, lane.first, service, previous));
            last = service.slot.end;
            previous = service.write;
        }
    }
}

struct Activity {
    std::uint64_t sent = 0, received = 0, dispatches = 0, cpu = 0;
    std::uint64_t data_read = 0, data_write = 0, ddr_read = 0, ddr_write = 0;
    Time reply_end = 0;
    std::set<std::uint16_t> transfers;

    std::optional<Service> observe(const Observation& e, const LogicalBatch& batch,
                                   const Scenario& c, Totals& total) {
        if (e.type == "request_start") {
            ++total.requests;
            ++sent;
            EQ(e.attempt, sent);
            return Service{e.slot, 20 + 32 * batch.records.size(), false};
        }
        if (e.type == "response_start") {
            ++total.responses;
            ++received;
            return Service{e.slot, 52, true};
        }
        if (e.type == "transfer_start") {
            ++total.transfers;
            CHECK(transfers.insert(e.instruction).second);
            const auto& inst = batch.records.at(e.instruction);
            const bool write = inst.op == Op::flush || inst.op == Op::store;
            const bool ddr = batch.endpoint >= 128;
            const auto bytes = inst.a[ddr ? 4 : 3];
            if (ddr) (write ? ddr_write : ddr_read) += bytes;
            else (write ? data_write : data_read) += bytes;
            return Service{e.slot, bytes, write};
        }
        if (e.type == "host_dispatch_start") {
            ++total.dispatches;
            ++dispatches;
            return Service{e.slot, c.dispatch, false};
        }
        if (e.type == "instruction_start") {
            ++cpu;
            return Service{e.slot, e.cycles, false};
        }
        if (e.type == "response_duplicate") ++total.duplicates;
        if (e.type == "merged") ++total.merged;
        if (e.type == "response_end") reply_end = e.time_ns;
        return std::nullopt;
    }

    void check_counts(const Transaction& tx, const LogicalBatch& batch, const Scenario& c) const {
        CHECK(dispatches <= 1);
        if (tx.request_frames) EQ(dispatches, c.dispatch ? 1u : 0u);
        EQ(sent, tx.request_frames);
        EQ(received, tx.response_frames);
        EQ(tx.request_bytes, sent * (20 + 32 * batch.records.size()));
        EQ(tx.response_bytes, received * 52);
        EQ(tx.data_read_bytes, data_read);
        EQ(tx.data_write_bytes, data_write);
        EQ(tx.ddr_read_bytes, ddr_read);
        EQ(tx.ddr_write_bytes, ddr_write);
        if (!sent) CHECK(tx.cancelled && !received && !reply_end && tx.request.empty());
        if (tx.status == Status::ok) {
            CHECK(reply_end > 0 && tx.reply_ns == reply_end);
            EQ(tx.instructions, batch.records.size());
            if (tx.route.endpoint < 128) {
                EQ(cpu, 4u);
                EQ(data_read, payload);
                EQ(data_write, payload);
            }
        }
    }
};

void check_batch(const Transaction& tx, const LogicalBatch& batch, const Schedule& run,
                 const Scenario& c, Timeline& timeline, Totals& total) {
    if (!tx.request_frames && !tx.cancelled) {
        EQ(run.status, Status::timeout);
        CHECK(tx.events.empty());
        return;
    }
    EQ(tx.route.endpoint, batch.endpoint);
    CHECK(tx.ready_ns <= tx.end_ns && tx.end_ns <= run.elapsed);
    EQ(tx.elapsed, tx.end_ns - tx.ready_ns);
    Activity activity;
    for (const auto& e : tx.events) {
        CHECK(e.time_ns <= tx.end_ns);
        CHECK(e.slot.start >= e.slot.ready);
        const auto service = activity.observe(e, batch, c, total);
        if (!service) continue;
        EQ(e.slot.start, e.time_ns);
        CHECK(e.slot.end > e.slot.start);
        // A service in progress at a timeout can end after the cutoff.
        if (run.status == Status::ok) CHECK(e.slot.end <= tx.end_ns);
        if (e.type == "request_start" && e.attempt == 1) {
            EQ(tx.start_ns, e.slot.start);
            CHECK(tx.ready_ns + c.dispatch <= tx.start_ns);
        }
        const bool shared = e.resource == "host_dispatch" || tx.route.endpoint >= 128;
        timeline[{e.resource, shared ? 0u : tx.route.endpoint}].push_back(*service);
    }
    activity.check_counts(tx, batch, c);
}

void check_outcome(const Schedule& run, Fixture& fixture, const Scenario& c, Totals& total) {
    if (run.status == Status::ok) {
        ++total.ok;
        CHECK(fixture.fabric.windows().idle());
        for (std::uint32_t i = 0; i < c.nodes; ++i) {
            const auto bytes = fixture.fabric.ddr().observe({output_base + i * payload, payload});
            EQ(bytes.size(), payload);
            CHECK(std::all_of(bytes.begin(), bytes.end(), [](auto b) { return b == pattern; }));
        }
    } else {
        ++total.timeout;
        CHECK(run.failed_batch);
        const auto& failed = run.transactions.at(run.failed_batch - 1);
        EQ(failed.status, Status::timeout);
        EQ(failed.request_frames, c.retries + 1);
    }
    // Same-tick grant regression. An unsent RESERVE retry used to outlive
    // its valid reply and release FLUSH before STORE had drained.
    if (c == Scenario{4, 0, 0, 1, 3, 0}) {
        ++total.race_checks;
        EQ(run.status, Status::timeout);
        EQ(run.failed_batch, 16u);
        EQ(run.elapsed, 1'179'763u);
        const auto& reserve = run.transactions.at(13);
        EQ(reserve.request_frames, 1u);
        EQ(reserve.end_ns, 15'200u);
        EQ(run.transactions.at(15).ready_ns, run.transactions.at(14).end_ns);
    }
}

void exercise(const Scenario& c, Totals& total) {
    Fixture fixture(c);
    const auto run = fixture.run(c);
    if (run.status != Status::ok && run.status != Status::timeout) {
        throw std::runtime_error("unexpected " + std::string(name(run.status)) +
            " batch=" + std::to_string(run.failed_batch) + " time_ns=" + std::to_string(run.elapsed));
    }
    EQ(run.transactions.size(), fixture.plan.size());
    Timeline timeline;
    Time last = 0;
    for (std::size_t i = 0; i < run.transactions.size(); ++i) {
        const auto& tx = run.transactions[i];
        try {
            check_batch(tx, fixture.plan[i], run, c, timeline, total);
        } catch (const std::exception& error) {
            throw std::runtime_error("batch=" + std::to_string(i + 1) + " endpoint=" +
                std::to_string(fixture.plan[i].endpoint) + " " + error.what());
        }
        last = std::max(last, tx.end_ns);
    }
    EQ(run.elapsed, last);
    check_timeline(timeline, fixture.hw);
    check_outcome(run, fixture, c, total);
    ++total.plans;
}

void scan(const Scenario& c, Totals& total) {
    try {
        exercise(c, total);
    } catch (const std::exception&) {
        std::cerr << "nodes=" << c.nodes << " turnaround_ns=" << c.turnaround
                  << " host_dispatch_ns=" << c.dispatch << " timeout_ns=" << c.timeout
                  << " max_retries=" << c.retries << " drop_every=" << c.drop_every << '\n';
        throw;
    }
}

// Include grants either side of a 1,520 ns control frame, a 3,040 ns
// control exchange and the lab UART frame and dispatch boundaries.
constexpr std::array<Time, 23> deadlines{
    1, 1'519, 1'520, 1'600, 3'039, 3'040, 3'041, 5'000, 7'869, 9'640, 10'000, 25'000,
    173'333, 173'334, 300'000, 346'667, 346'668, 346'768, 500'000, 700'000, 1'000'000,
    2'000'000, 10'000'000
};

void scan_policy(std::uint32_t nodes, Time turnaround, Time dispatch, Totals& total) {
    for (Time timeout : deadlines)
        for (auto retries : {0u, 1u, 3u})
            for (auto loss : {0u, 1u, 2u})
                scan({nodes, turnaround, dispatch, timeout, retries, loss}, total);
}

Totals grid() {
    Totals total;
    for (auto nodes : {1u, 2u, 4u})
        for (Time turnaround : {0, 521})
            for (Time dispatch : {0, 400, 25'000, 1'200'000})
                scan_policy(nodes, turnaround, dispatch, total);

    EQ(total.plans, 4'968u);
    EQ(total.ok, 1'826u);
    EQ(total.timeout, 3'142u);
    EQ(total.race_checks, 1u);
    return total;
}
} // namespace

int main() {
    try {
        const auto t = grid();
        std::cout << "plans=" << t.plans << " ok=" << t.ok << " timeout=" << t.timeout
                  << " requests=" << t.requests << " responses=" << t.responses
                  << " duplicate=" << t.duplicates << " merged=" << t.merged
                  << " dispatches=" << t.dispatches << " transfer_starts=" << t.transfers << '\n';
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "p3.arbitration_grid: " << error.what() << '\n';
        return 1;
    }
}
