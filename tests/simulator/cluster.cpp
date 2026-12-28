#include "check.hpp"
#include "siant/cluster.hpp"
#include "../../apps/simulator/diagnostics.hpp"

#include <sstream>

namespace test {
using namespace siant;

static void host_dispatch() {
    Hardware hw;
    constexpr Time fee = 750'000, deadline = 500'000;
    hw.host_dispatch_ns = fee;
    Fabric f;
    Endpoint m0(f.windows(), 0), m1(f.windows(), 1), m2(f.windows(), 2);
    std::array<Endpoint*, 3> nodes{&m2, &m1, &m0};
    for (auto* device : nodes) {
        auto reset = Runtime(*device, hw, {}).reset(1);
        EQ(reset.status, Status::ok);
        EQ(reset.start_ns, 0u);
        CHECK(reset.end_ns < fee);
    }
    const std::vector<LogicalBatch> work{
        {1, {{Op::nop}}, {}}, {0, {{Op::nop}}, {}}, {2, {{Op::nop}}, {2}}
    };
    auto run = run_cluster(nodes, work, hw, {deadline, 0});
    EQ(run.status, Status::ok);
    const auto& first = run.transactions[1];
    const auto& second = run.transactions[0];
    const auto& third = run.transactions[2];
    EQ(first.start_ns, fee);
    EQ(first.ready_ns, 0u);
    EQ(second.start_ns, fee * 2);
    EQ(second.ready_ns, 0u);
    EQ(third.ready_ns, first.end_ns);
    EQ(third.start_ns, fee * 3);
    EQ(run.elapsed, first.end_ns + fee * 2);
    for (const auto& tx : run.transactions) {
        EQ(tx.request_frames, 1u);
        EQ(tx.events[0].type, "host_dispatch_ready");
        EQ(tx.events[1].type, "host_dispatch_start");
        EQ(tx.events[2].type, "host_dispatch_end");
        EQ(tx.events[3].type, "request_start");
        EQ(tx.events[3].slot.ready, tx.start_ns);
        CHECK(tx.events[1].slot == (Slot{tx.ready_ns, tx.start_ns - fee, tx.start_ns}));
    }
    // Lost first response. The retry is a transport operation, so there
    // is no second Host dispatch or second execution on the MCU.
    auto retry = run_cluster(nodes, std::span(work).first(1), hw, {deadline, 1}, nullptr,
        [](auto, const auto&) {
            return [](std::uint64_t attempt, Bytes&) { return attempt > 1; };
        });
    EQ(retry.status, Status::ok);
    const auto& sent = retry.transactions.front();
    EQ(sent.request_frames, 2u);
    EQ(sent.response_frames, 2u);
    EQ(sent.instructions, 1u);
    unsigned count = 0;
    for (const auto& e : sent.events) {
        count += e.type == "host_dispatch_start";
        if (e.type == "request_start" && e.attempt == 2)
            EQ(e.time_ns, fee + deadline);
    }
    EQ(count, 1u);
    EQ(retry.elapsed, fee + deadline + 346'668u);

    auto parallel = work;
    parallel[2].predecessors.clear();
    const auto seq1 = m1.next_seq(), seq2 = m2.next_seq();
    // One frame starts. A second batch owns the dispatcher, a third is
    // queued. Neither consumes a sequence at the endpoint or a wire byte.
    auto failed = run_cluster(nodes, parallel, hw, {7, 0});
    EQ(failed.status, Status::timeout);
    EQ(failed.elapsed, fee + 7);
    EQ(failed.failed_batch, 2u);
    EQ(failed.transactions[1].request_frames, 1u);
    EQ(failed.transactions[0].events.back().type, "host_dispatch_start");
    EQ(failed.transactions[2].events.back().type, "host_dispatch_ready");
    for (auto i : {0u, 2u}) {
        const auto& tx = failed.transactions[i];
        CHECK(tx.cancelled);
        CHECK(tx.request.empty());
        EQ(tx.end_ns, failed.elapsed);
        EQ(tx.request_frames + tx.request_bytes + tx.response_frames + tx.response_bytes, 0u);
    }
    EQ(m1.next_seq(), seq1);
    EQ(m2.next_seq(), seq2);
}

static void blocked_plans() {
    Fabric f;
    Endpoint m0(f.windows(), 0), m1(f.windows(), 1), q0(f, 0);
    std::array<Endpoint*, 3> endpoints{&q0, &m0, &m1};
    for (auto* device : endpoints)
        EQ((Runtime(*device, {}, {}).reset(1).status), Status::ok);

    // Batch 3 follows batch 1 on endpoint 1. The declared reverse edge
    // closes the cycle. Batch 4 also waits for 1, but 2 is not blocked.
    std::vector<LogicalBatch> plan{
        {1, {{Op::nop}}, {3}}, {0, {{Op::nop}}, {}},
        {1, {{Op::nop}}, {}}, {0, {{Op::nop}}, {1}}
    };
    auto cycle = run_cluster(endpoints, plan, {}, {});
    EQ(cycle.status, Status::plan);
    EQ(cycle.failed_batch, 1u);
    EQ(cycle.issues.size(), 3u);
    const auto& edges = cycle.issues;
    EQ(edges[0].reason, "endpoint_order");
    EQ(edges[0].batch, 3u);
    EQ(edges[0].waits_for, 1u);
    EQ(edges[1].reason, "predecessor");
    EQ(edges[1].batch, 4u);
    EQ(edges[1].waits_for, 1u);
    EQ(edges[1].endpoint.value(), 0u);
    EQ(edges[1].waits_for_endpoint.value(), 1u);
    EQ(edges[2].batch, 1u);
    EQ(edges[2].waits_for, 3u);
    for (const auto& edge : edges) {
        CHECK(!edge.last_holder);
        CHECK(!edge.holder);
    }
    CHECK(cycle.transactions.empty());
    EQ(cycle.elapsed, 0u);
    std::ostringstream json;
    simulation::write_plan_issues(json, edges, 200);
    CHECK(json.str().find(R"("batch":203,"endpoint":1,"waits_for":201)") != std::string::npos);
    CHECK(json.str().find(R"("last_holder":null,"holder":null)") != std::string::npos);
    plan[0].predecessors = {5};
    auto invalid = run_cluster(endpoints, plan, {}, {});
    EQ(invalid.issues.size(), 1u);
    EQ(invalid.issues[0].reason, "invalid_predecessor");
    EQ(invalid.issues[0].waits_for, 5u);
    CHECK(!invalid.issues[0].waits_for_endpoint);
    EQ(m1.next_seq(), 1u);

    // A residual window blocks the workload barrier. The later REPORT
    // used the same endpoint, but it never owned the window.
    plan = {{128, {{Op::reserve, {1, 1, 32}}}, {}},
            {128, {{Op::report}}, {}}};
    auto held = run_cluster(endpoints, plan, {}, {});
    EQ(held.status, Status::ok);
    finish_cluster(held, endpoints, f.windows());
    EQ(held.status, Status::plan);
    EQ(held.failed_batch, 1u);
    EQ(held.issues.size(), 1u);
    const auto& window = held.issues[0];
    EQ(window.reason, "unreleased_window");
    EQ(window.window.value(), 1u);
    EQ(window.generation.value(), 1u);
    EQ(window.last_holder, 1u);
    CHECK(window.holder == held.transactions[0].route);
    std::ostringstream owner;
    simulation::write_plan_issues(owner, held.issues, 200);
    CHECK(owner.str().find(R"("last_holder":201,"holder":{"endpoint":128,"epoch":1,"seq":1})")
          != std::string::npos);
    EQ(f.windows().state(1), WindowState::output_reserved);
    plan = {{0, {{Op::nop}}, {}}};
    auto unrelated = run_cluster(endpoints, plan, {}, {});
    finish_cluster(unrelated, endpoints, f.windows());
    EQ(unrelated.status, Status::plan);
    EQ(unrelated.issues[0].last_holder, 0u);
    CHECK(unrelated.issues[0].holder == window.holder);
    plan = {{128, {{Op::drop, {1, 1}}}, {}}};
    auto cleanup = run_cluster(endpoints, plan, {}, {});
    finish_cluster(cleanup, endpoints, f.windows());
    EQ(cleanup.status, Status::ok);
    CHECK(cleanup.issues.empty());

    const Route external{1, 1, m1.next_seq()};
    const auto command = encode_request(external, std::array{Instruction{Op::nop}});
    EQ(m1.receive(command).action, Action::dispatch);
    auto busy = run_cluster(endpoints, plan, {}, {});
    EQ(busy.status, Status::plan);
    CHECK(busy.transactions.empty());
    EQ(busy.issues[0].reason, "endpoint_busy");
    CHECK(busy.issues[0].holder == external);
    EQ(busy.issues[0].last_holder, 0u);
    CHECK(!m1.complete().empty());
}

// Four independent data lanes, eight windows and a single control lane.
// The MCU batch must wait for both PREFETCH and RESERVE. FLUSH also waits
// for the preceding control command, via implicit per-endpoint order.
static void shared_retry() {
    auto exercise = [](Time timeout, Time fee, Time reversal, bool lose_first) {
        Hardware hw;
        hw.host_dispatch_ns = fee;
        hw.data.turnaround_ns = hw.ddr.turnaround_ns = hw.control.turnaround_ns = reversal;
        Fabric f;
        std::vector<std::unique_ptr<Endpoint>> devices;
        std::vector<Endpoint*> endpoints;
        std::vector<LogicalBatch> plan;
        for (std::uint8_t node = 0; node < 4; ++node) {
            devices.push_back(std::make_unique<Endpoint>(f.windows(), node));
            endpoints.push_back(devices.back().get());
            devices.push_back(std::make_unique<Endpoint>(f, node));
            endpoints.push_back(devices.back().get());
        }
        for (auto* ep : endpoints) {
            Runtime link(*ep, hw, {});
            EQ(link.reset(1).status, Status::ok);
            if (!ep->is_fabric()) CHECK(ep->memory().allocate({axi, 4096}, 32));
        }
        CHECK(f.ddr().allocate({0, 2048}, false, Bytes(2048, 0x3c)));
        CHECK(f.ddr().allocate({4096, 8192}, true));
        for (unsigned i = 4; i-- > 0;) {
            const auto node = static_cast<std::uint8_t>(i);
            const auto queue = static_cast<std::uint8_t>(128 + i);
            const auto base = static_cast<std::uint32_t>(plan.size());
            plan.push_back({queue, {{Op::prefetch, {2*i, 1, 0, 0, 2048}}}, {}});
            plan.push_back({queue, {{Op::reserve, {2*i+1, 1, 2048}}}, {}});
            plan.push_back({node, {{Op::load_async, {axi, 2*i, 1, 2048, 1}},
                                   {Op::fill, {axi+2048, 2048, 0xb5}}, {Op::wait, {1}},
                                   {Op::store, {axi, 2*i+1, 1, 2048}}}, {base+1, base+2}});
            plan.push_back({queue, {{Op::flush, {2*i+1, 1, 4096+i*2048, 0, 2048}}}, {base+3}});
        }
        ReplyInjection loss;
        if (lose_first) loss = [](auto, const auto&) {
            return [](std::uint64_t n, Bytes&) { return n != 1; };
        };
        auto run = run_cluster(endpoints, plan, hw, {timeout, 3}, nullptr, loss);
        finish_cluster(run, endpoints, f.windows());
        if (run.status == Status::ok) {
            const auto bytes = f.ddr().observe({4096, 8192});
            EQ(bytes.size(), 8192u);
            for (auto b : bytes) EQ(b, 0x3cu);
        } else {
            CHECK(!f.ddr().check({4096, 2048}, false));
        }
        return run;
    };

    auto stopped = exercise(1, 0, 0, false);
    EQ(stopped.status, Status::timeout);
    EQ(stopped.failed_batch, 16u);
    EQ(stopped.elapsed, 1'179'763u);
    const auto& t = stopped.transactions;
    // One merged retry and one already sent retry. Its duplicate reply
    // drains after the first valid response. There is only one DDR fetch.
    EQ(t[12].request_frames, 3u);
    EQ(t[12].response_frames, 2u);
    EQ(t[12].ddr_read_bytes, 2048u);
    EQ(t[12].reply_ns.value(), 10'640u);
    EQ(t[12].end_ns, 12'160u);
    unsigned boundaries = 0;
    for (const auto& e : t[12].events) {
        if (e.attempt != 2) continue;
        if (e.type == "request_start" || e.type == "request_end") {
            CHECK(e.slot == (Slot{1, 6'080, 7'600}));
            ++boundaries;
        }
        if (e.type == "timeout") EQ(e.time_ns, 6'081u);
    }
    EQ(boundaries, 2u);
    // At 13,680 ns the queued retry wakes in the arbitration round that
    // grants the response. It must stay cancellable through 15,200 ns.
    EQ(t[13].request_frames, 1u);
    EQ(t[13].response_frames, 1u);
    EQ(t[13].end_ns, 15'200u);
    EQ(t[14].ready_ns, t[13].end_ns);
    EQ(t[14].data_write_bytes, 2048u);
    EQ(t[15].ready_ns, t[14].end_ns);
    EQ(t[15].start_ns, 1'175'202u);
    EQ(t[15].request_frames, 4u);
    EQ(t[15].response_frames, 0u);
    EQ(t[15].ddr_write_bytes, 2048u);
    CHECK(t[11].cancelled && t[11].request.empty());
    EQ(t[11].request_frames, 0u);
    // A different node has already delivered its first valid response,
    // but is still draining a duplicate at the global cutoff.
    CHECK(t[2].cancelled && t[2].reply);
    CHECK(t[2].reply_ns.value() < stopped.elapsed);
    EQ(t[2].response_frames, 2u);
    EQ(t[2].end_ns, stopped.elapsed);

    for (bool loss : {false, true}) {
        auto completed = exercise(2'000'000, 400, 521, loss);
        EQ(completed.status, Status::ok);
        Time last = 0;
        for (const auto& tx : completed.transactions) {
            EQ(tx.status, Status::ok);
            EQ(tx.request_frames, loss ? 2u : 1u);
            EQ(tx.response_frames, tx.request_frames);
            unsigned grants = 0;
            for (const auto& e : tx.events) grants += e.type == "host_dispatch_start";
            EQ(grants, 1u);
            if (tx.end_ns > last) last = tx.end_ns;
        }
        EQ(completed.elapsed, last);
        EQ(last, loss ? 8'702'522u : 781'714u);
    }
}

// A valid old DDR word must not hide an unsequenced read of a producer's
// result. Use sparse queue IDs and both directions of the dependency graph.
static void ddr_order() {
    using Plan = std::vector<LogicalBatch>;
    constexpr std::uint32_t addr = 0x800;
    const Plan base{
        {128, {{Op::reserve, {0, 1, 4}}}, {}},
        {0, {{Op::fill, {axi, 4, 0xa5}}, {Op::store, {axi, 0, 1, 4}}}, {1}},
        {128, {{Op::flush, {0, 1, addr, 0, 4}}}, {2}},
        {159, {{Op::prefetch, {1, 1, addr, 0, 4}}}, {}},
        {31, {{Op::load, {axi + 32, 1, 1, 4}}}, {4}}
    };
    auto execute = [&](const Plan& plan, Status status, std::uint8_t expected = 0xa5,
                       unsigned losses = 0, bool initialized = true) {
        Fabric fabric;
        Endpoint a(fabric.windows(), 0), b(fabric.windows(), 31), qa(fabric, 0), qb(fabric, 31);
        std::array<Endpoint*, 4> devices{&b, &qa, &a, &qb};
        for (auto* device : devices) EQ(Runtime(*device, {}, {}).reset(1).status, Status::ok);
        CHECK(a.memory().allocate({axi, 64}, 32));
        CHECK(b.memory().allocate({axi, 64}, 32));
        CHECK(fabric.ddr().allocate({addr - 4, 12}, true, initialized ? Bytes(12, 0x21) : Bytes{}));
        auto inject = [losses](std::uint32_t i, const LogicalBatch&) {
            return [i, losses](std::uint64_t n, Bytes&) { return i != 3 || n > losses; };
        };
        auto run = run_cluster(devices, plan, {}, {1'000'000, 1}, nullptr, inject);
        finish_cluster(run, devices, fabric.windows());
        EQ(run.status, status);
        auto bytes = fabric.ddr().observe({addr, 4});
        if (status == Status::plan) {
            CHECK(!run.issues.empty() && run.transactions.empty() && fabric.windows().idle());
            EQ(run.elapsed, 0u);
            for (auto* ep : devices) EQ(ep->next_seq(), 1u);
            EQ(a.memory().valid_bytes() + b.memory().valid_bytes(), 0u);
            EQ(hex(bytes), initialized ? "21212121" : "");
        } else if (status == Status::opcode) {
            EQ(run.failed_batch, 3u);
            EQ(run.transactions[2].request_frames, 1u);
            EQ(run.transactions[2].ddr_write_bytes, 0u);
            EQ(hex(bytes), "21212121");
        } else {
            EQ(hex(bytes), "a5a5a5a5");
            const auto& write = run.transactions.at(2);
            const auto& read = run.transactions.at(3);
            EQ(write.ddr_write_bytes, 4u);
            EQ(write.request_frames, losses ? 2u : 1u);
            if (status == Status::ok) {
                auto& dst = plan[4].endpoint ? b : a;
                EQ(hex(dst.memory().observe({axi + 32, 4})), hex(Bytes(4, expected)));
                if (expected == 0xa5) CHECK(read.start_ns >= write.end_ns);
            } else if (status == Status::timeout) {
                EQ(run.failed_batch, 3u);
                CHECK(read.request.empty() && run.transactions.at(4).request.empty());
                EQ(b.memory().valid_bytes(), 0u);
            }
        }
        return run;
    };
    auto unordered = [&](const Plan& p, std::uint32_t writer = 3) {
        const auto run = execute(p, Status::plan);
        EQ(run.failed_batch, 4u);
        const auto& issue = run.issues.front();
        EQ(issue.reason, "unordered_ddr_access");
        EQ(issue.batch, 4u);
        EQ(issue.endpoint.value(), 159u);
        EQ(issue.waits_for, writer);
        EQ(issue.waits_for_endpoint.value(), 128u);
        EQ(issue.window.value(), p[3].records[0].a[0]);
        EQ(issue.generation.value(), p[3].records[0].a[1]);
        CHECK(!issue.holder);
    };

    unordered(base);
    auto p = base;
    p[3].predecessors = {2}; // STORE is complete, but FLUSH has no success reply yet.
    unordered(p);
    execute(p, Status::plan, 0, 1, false);
    p[3].predecessors = {3};
    execute(p, Status::ok);
    execute(p, Status::ok, 0xa5, 1, false);
    execute(p, Status::timeout, 0, 2, false);

    // Read a snapshot of old data before overwrite (explicit reverse edge).
    p = base;
    p[2].predecessors.push_back(4);
    auto old = execute(p, Status::ok, 0x21);
    CHECK(old.transactions[3].end_ns <= old.transactions[2].start_ns);
    p[3].predecessors = {3}; // The existing cycle diagnostics take precedence.
    EQ(execute(p, Status::plan).issues.front().reason, "predecessor");

    // A later-numbered MCU batch propagates the writer's completion.
    p = base;
    p.push_back({0, {{Op::nop}}, {3}});
    p[3].predecessors = {6};
    execute(p, Status::ok);
    p = base;
    p[3].endpoint = 128;
    p[4].endpoint = 0;
    execute(p, Status::ok); // FIFO alone suffices on a single queue.

    // Reacquire the producer's released window for a different queue.
    p = base;
    p[3].records[0] = {Op::prefetch, {0, 2, addr, 0, 4}};
    p[4].records[0] = {Op::load, {axi + 32, 0, 2, 4}};
    unordered(p);
    p[3].predecessors = {3};
    execute(p, Status::ok);
    p[3].records[0].a[1] = 1;
    execute(p, Status::window);

    p = base;
    for (auto start : {addr - 4, addr + 4}) {
        p[3].records[0].a[2] = start;
        execute(p, Status::ok, 0x21);
    }
    for (auto start : {addr - 3, addr + 3}) {
        p[3].records[0].a[2] = start;
        unordered(p);
    }
    // A nested write ending before the read cannot hide the earlier writer.
    p.push_back({128, {{Op::reserve, {0, 2, 1}}}, {}});
    p.push_back({0, {{Op::store, {axi, 0, 2, 1}}}, {6}});
    p.push_back({128, {{Op::flush, {0, 2, addr + 1, 0, 1}}}, {7}});
    unordered(p);
    p[3].records[0].a[2] = addr;
    p[3].predecessors = {3};
    unordered(p, 8); // The first writer is ordered, the second is not.
    p[7].predecessors.push_back(4);
    execute(p, Status::ok);

    for (auto batch : {2u, 3u}) {
        p = base;
        auto& args = p[batch].records[0].a;
        const auto range = batch == 2 ? "output_range" : "input_range";
        args[4] = 0;
        EQ(execute(p, Status::plan).issues.front().reason, range);
        args[2] = UINT32_MAX - 2;
        args[3] = UINT32_MAX;
        args[4] = 4;
        EQ(execute(p, Status::plan).issues.front().reason, range);
    }
    // An invalid FLUSH sent to the MCU is not a competing Fabric write.
    p = base;
    p[2].endpoint = 0;
    execute(p, Status::opcode);
    p = base;
    p[3].endpoint = 129;
    EQ(execute(p, Status::plan).issues.front().reason, "unknown_endpoint");
    p = base;
    p[3].predecessors = {6};
    EQ(execute(p, Status::plan).issues.front().reason, "invalid_predecessor");
}

void arbitration() {
    ddr_order();
    shared_retry();
    host_dispatch();
    blocked_plans();
    Fabric f;
    Endpoint m0(f.windows(), 0), m1(f.windows(), 1), q0(f, 0), q1(f, 1);
    std::array<Endpoint*, 4> endpoints{&q1, &q0, &m1, &m0};
    for (auto* device : endpoints) {
        Runtime link(*device, {}, {});
        EQ(link.reset(1).status, Status::ok);
    }
    CHECK(f.ddr().allocate({0, 65536}, false, Bytes(65536, 123)));
    CHECK(m0.memory().allocate({axi, 65536}, 32));
    CHECK(m1.memory().allocate({axi, 65536}, 32));
    // Reverse submission order. Both control queues share a single wire
    // and DDR, while data links are allowed to overlap each other.
    const std::vector<LogicalBatch> plan{
        {129, {{Op::prefetch, {1, 1, 0, 0, 65536}}}, {}},
        {128, {{Op::prefetch, {0, 1, 0, 0, 65536}}}, {}},
        {1, {{Op::load, {axi, 1, 1, 65536}}}, {1}},
        {0, {{Op::load, {axi, 0, 1, 65536}}}, {2}}
    };
    auto run = run_cluster(endpoints, plan, {}, {});
    EQ(run.status, Status::ok);
    const auto& a = run.transactions[1];
    const auto& b = run.transactions[0];
    EQ(a.start_ns, 0u);
    EQ(b.ready_ns, 0u);
    EQ(b.start_ns, 1520u);
    EQ(a.end_ns, 208040u);
    EQ(b.end_ns, 413040u);
    EQ(run.transactions[2].start_ns, b.end_ns);
    EQ(run.transactions[3].start_ns, a.end_ns);
    EQ(run.elapsed, 413040u + 346668u + 100u + 1026000u);
    EQ(m0.memory().observe({axi, 65536})[65535], 123u);
    EQ(m1.memory().observe({axi, 65536})[0], 123u);
    CHECK(f.windows().idle());

    auto cycle = plan;
    cycle[0].predecessors = {3};
    EQ(run_cluster(endpoints, cycle, {}, {}).status, Status::plan);
    auto collision = std::vector<LogicalBatch>{
        {128, {{Op::flush, {0, 2, 4096, 0, 32}}}, {}},
        {129, {{Op::flush, {1, 2, 4127, 0, 32}}}, {}}
    };
    auto refused = run_cluster(endpoints, collision, {}, {});
    EQ(refused.status, Status::plan);
    EQ(refused.failed_batch, 2u);
    EQ(refused.issues[0].reason, "output_overlap");
    EQ(refused.issues[0].waits_for, 1u);
    EQ(refused.issues[0].waits_for_endpoint.value(), 128u);
    CHECK(!refused.issues[0].holder);
    CHECK(refused.transactions.empty());
    EQ(q0.next_seq(), 2u); // planning errors never went on the wire
    auto stale = run_cluster(endpoints, plan, {}, {});
    EQ(stale.status, Status::window);
    EQ(stale.failed_batch, 2u);
    CHECK(stale.transactions[2].request.empty());
    CHECK(stale.transactions[3].request.empty());

    // While control request 1 is on the wire, request 0 times out and
    // waits for the link. Its reply is ready before that grant. The reply
    // must cancel the unsent retry and no new timer may outlive the batch.
    Fabric queued;
    Endpoint q2(queued, 0), q3(queued, 1);
    std::array<Endpoint*, 2> pair{&q2, &q3};
    for (auto* device : pair) {
        Runtime link(*device, {}, {});
        EQ(link.reset(1).status, Status::ok);
    }
    CHECK(queued.ddr().allocate({0, 32}, false, Bytes(32, 10)));
    const std::vector<LogicalBatch> small{
        {128, {{Op::prefetch, {0, 1, 0, 0, 32}}}, {}},
        {129, {{Op::prefetch, {1, 1, 0, 0, 32}}}, {}}
    };
    auto delayed = run_cluster(pair, small, {}, {1600, 1});
    EQ(delayed.status, Status::ok);
    EQ(delayed.elapsed, 6080u);
    for (const auto& tx : delayed.transactions) {
        EQ(tx.status, Status::ok);
        EQ(tx.request_frames, 1u);
        EQ(tx.response_frames, 1u);
        EQ(tx.ddr_read_bytes, 32u);
    }
}
} // namespace test
