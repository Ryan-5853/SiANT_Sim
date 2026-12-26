#include "check.hpp"
#include "siant/cluster.hpp"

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

void arbitration() {
    host_dispatch();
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
