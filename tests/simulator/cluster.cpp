#include "check.hpp"
#include "siant/cluster.hpp"

namespace test {
using namespace siant;
void arbitration() {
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
