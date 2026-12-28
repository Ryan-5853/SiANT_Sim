#include "packed_plan.hpp"
#include <array>
#include <deque>
#include <stdexcept>

namespace siant::llama {
namespace {
// run_cluster validates the entire graph before invoking its ReplyInjection
// factory. Stop there, before construction of the first real Exchange.
// Only --wire uses this result as a proof of static eligibility.
struct Preflight {
    struct Valid {};
    Fabric fabric;
    std::deque<Endpoint> nodes;
    std::array<Endpoint*,8> devices{};

    Preflight() {
        for (std::uint8_t i = 0; i < 4; ++i) {
            devices[2*i] = &nodes.emplace_back(fabric.windows(),i);
            devices[2*i+1] = &nodes.emplace_back(fabric,i);
        }
        for (auto* ep : devices)
            if (Runtime(*ep,{},{}).reset(1).status != Status::ok)
                throw std::runtime_error("preflight RESET failed");
    }

    void inspect(const Hardware& h, std::span<const LogicalBatch> batches, bool expected) {
        bool valid = false;
        try {
            auto run = run_cluster(devices,batches,h,{},nullptr,
                [](std::uint32_t,const LogicalBatch&) -> ReplyFilter { throw Valid{}; });
            if (run.status != Status::plan || run.elapsed || !run.transactions.empty() ||
                run.issues.size() != 1 || run.issues.front().reason != "unordered_ddr_access")
                throw std::runtime_error("unexpected graph validation result");
        } catch (const Valid&) {
            valid = true;
        }
        if (valid != expected || !fabric.windows().idle())
            throw std::runtime_error("incorrect DDR preflight result");
        for (auto* ep : devices)
            if (ep->busy() || ep->state() != State::ready || ep->next_seq() != 1 ||
                !ep->events_empty() || !ep->attention_empty())
                throw std::runtime_error("preflight sent a command");
    }
};
} // namespace

Program checked_packed_plan_step(const Layout& l, const Hardware& h, Size p, Size token,
                                 std::span<const Size> generations) {
    auto plan = packed_plan_step(l,h,p,token,generations);
    static Preflight gate;
    if (p == 0) {
        // One common byte and no order between distinct Fabric owners.
        const std::array<LogicalBatch,2> bad{{
            {128,{{Op::flush,{0,1,0,0,4}}},{},{}},
            {129,{{Op::prefetch,{1,1,3,0,4}}},{},{}}
        }};
        gate.inspect(h,bad,false);
    }
    gate.inspect(h,plan.batches,true);
    return plan;
}
} // namespace siant::llama
