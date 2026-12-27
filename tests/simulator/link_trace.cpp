// A fixed acquisition exercise for the offline checker. Emit actual v0.1
// frames and observations, never inferred start times or hardware samples.
#include "check.hpp"
#include "siant/cluster.hpp"

#include <algorithm>
#include <deque>
#include <iostream>
#include <string_view>

namespace {
using namespace siant;
using U = std::uint32_t;
constexpr U capacity = 65'536, work = 4096;
constexpr Time timeout = 10'000'000;
constexpr std::string_view provenance =
    R"("source":"synthetic","measured_hardware":false,"fit_eligible":false)";

void header(const Hardware& h) {
    std::cout << R"({"kind":"siant-link-trace-v1",)" << provenance
              << R"(,"clock":"cluster_ns","clock_hz":)" << h.clock_hz
              << R"(,"baud":)" << h.baud << R"(,"bits_per_byte":)" << h.bits_per_byte
              << R"(,"dispatch_cycles":)" << h.dispatch_cycles << R"(,"timeout_ns":)" << timeout;
    auto lane = [](std::string_view name, Lane l) {
        std::cout << ",\"" << name << "\":[" << l.bytes_per_second << ',' << l.setup_ns
                  << ',' << l.turnaround_ns << ']';
    };
    lane("data", h.data);
    lane("control", h.control);
    lane("ddr", h.ddr);
    std::cout << R"(,"event_columns":["time_ns","type","resource","ready_ns","start_ns","end_ns","instruction","attempt","cycles"]})" << '\n';
}

void emit(const Transaction& tx) {
    EQ(tx.status, Status::ok);
    CHECK(!tx.cancelled && tx.reply && tx.reply_ns == tx.end_ns);
    std::cout << R"({"request_hex":")" << hex(tx.request) << R"(","response_hex":")"
              << hex(tx.response) << R"(","ready_ns":)" << tx.ready_ns
              << R"(,"end_ns":)" << tx.end_ns << R"(,"request_bytes":)" << tx.request_bytes
              << R"(,"response_bytes":)" << tx.response_bytes << R"(,"events":[)";
    bool comma = false;
    for (const auto& ev : tx.events) {
        if (comma) std::cout << ',';
        comma = true;
        std::cout << '[' << ev.time_ns << ",\"" << ev.type << "\",\"" << ev.resource
                  << "\"," << ev.slot.ready << ',' << ev.slot.start << ',' << ev.slot.end
                  << ',' << ev.instruction << ',' << ev.attempt << ',' << ev.cycles << ']';
    }
    std::cout << "]}";
}

// One window per node, strict round trips, deliberately no inter-node edges.
// RRWWR gives cold, same-direction and reversed service in both directions.
void scene(const Hardware& h, U nodes, U n, std::string_view mode,
           std::string_view split, U nops = 0) {
    Fabric fabric;
    std::deque<Endpoint> devices;
    std::vector<Endpoint*> endpoints;
    std::vector<LogicalBatch> plan;
    const bool overlap = mode == "async" || mode == "retry";
    const Bytes input(n, 0x3c);
    if (n) CHECK(fabric.ddr().allocate({0, n}, false, input));
    for (U i = 0; i < nodes; ++i) {
        auto id = static_cast<std::uint8_t>(i);
        auto q = static_cast<std::uint8_t>(128 + i);
        endpoints.push_back(&devices.emplace_back(fabric.windows(), id));
        endpoints.push_back(&devices.emplace_back(fabric, id));
        for (auto* ep : {endpoints.at(2 * i), endpoints.at(2 * i + 1)}) {
            Runtime setup(*ep, h, {});
            EQ(setup.reset(1).status, Status::ok);
        }
        if (nops) {
            // Adjacent batches isolate stop-and-wait from Fabric work.
            for (U batch = 0; batch < 2; ++batch)
                plan.push_back({id, std::vector<Instruction>(nops), {}, std::nullopt});
            continue;
        }
        auto& memory = endpoints.at(2 * i)->memory();
        CHECK(memory.allocate({axi, capacity}, 32));
        CHECK(memory.allocate({axi + capacity, work}, 32));
        const auto dst = capacity * (i + 1);
        CHECK(fabric.ddr().allocate({dst, n}, true));

        std::vector<U> parents;
        auto submit = [&](std::uint8_t ep, std::vector<Instruction> records) {
            plan.push_back({ep, std::move(records), parents, std::nullopt});
            parents = {static_cast<U>(plan.size())};
        };
        U g = 0;
        for (bool write : {false, false, true, true, false}) {
            ++g;
            if (write) submit(q, {{Op::reserve, {i, g, n}}});
            else submit(q, {{Op::prefetch, {i, g, 0, 0, n}}});
            const auto op = overlap ? (write ? Op::store_async : Op::load_async)
                                    : (write ? Op::store : Op::load);
            std::vector<Instruction> records{{op, {axi, i, g, n, overlap ? 1u : 0u}},
                                             {Op::fill, {axi + capacity, work, 0xb5}}};
            if (overlap) records.push_back({Op::wait, {1}});
            submit(id, std::move(records));
            if (write) submit(q, {{Op::flush, {i, g, dst, 0, n}}});
        }
    }
    auto injection = [mode](U batch, const LogicalBatch&) {
        return [drop = mode == "retry" && batch == 2](std::uint64_t count, Bytes&) {
            return !drop || count != 1;
        };
    };
    auto run = run_cluster(endpoints, plan, h, {timeout, 1, true}, nullptr, injection);
    finish_cluster(run, endpoints, fabric.windows());
    EQ(run.status, Status::ok);
    for (U i = 0; n && i < nodes; ++i) {
        CHECK(std::ranges::equal(fabric.ddr().observe({capacity * (i + 1), n}), input));
        CHECK(std::ranges::equal(endpoints.at(2 * i)->memory().observe({axi + capacity, work}),
                                 Bytes(work, 0xb5)));
    }
    std::cout << '{' << provenance << R"(,"nodes":)" << nodes << R"(,"bytes":)" << n
              << R"(,"nops":)" << nops << R"(,"mode":")" << mode << R"(","split":")" << split
              << R"(","elapsed_ns":)" << run.elapsed << R"(,"batches":[)";
    for (std::size_t i = 0; i < run.transactions.size(); ++i) {
        if (i) std::cout << ',';
        emit(run.transactions[i]);
    }
    std::cout << "]}\n";
}
} // namespace

int main(int argc, char**) {
    if (argc != 1) return 2;
    try {
        const Hardware hw;
        header(hw);
        for (auto n : {1u, 2u, 4u, 8u, 16u})
            scene(hw, 1, 0, "nop", (n == 4 || n == 16) ? "holdout" : "train", n);
        for (auto n : {32u, 256u, 4096u, 65536u}) {
            scene(hw, 1, n, "sync", "train");
            scene(hw, 1, n, "async", "comparison");
        }
        for (auto n : {96u, 4095u, 4097u, 32768u})
            for (auto nodes : {1u, 2u, 4u})
                for (auto mode : {"sync", "async"})
                    scene(hw, nodes, n, mode, "holdout");
        scene(hw, 1, 1024, "retry", "diagnostic");
        return std::cout ? 0 : 2;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 2;
    }
}
