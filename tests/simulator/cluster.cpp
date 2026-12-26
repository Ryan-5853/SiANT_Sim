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

void arbitration() {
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
