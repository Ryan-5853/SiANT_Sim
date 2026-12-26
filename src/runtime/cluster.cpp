#include "siant/cluster.hpp"
#include "exchange.hpp"

#include <set>

namespace siant {
namespace {
struct Links {
    Resource command, data;
    Directions directions;
};

struct DependencyGraph {
    std::vector<std::vector<std::uint32_t>> successors;
    std::vector<std::uint32_t> pending;
    explicit DependencyGraph(std::size_t n) : successors(n), pending(n) {}

    Check validate(std::span<const LogicalBatch> plan, const std::array<Endpoint*, 256>& devices,
                   const Hardware& hardware) {
        struct Write { std::uint64_t start, end; std::uint8_t owner; };
        std::vector<Write> outputs;
        std::array<std::uint32_t, 256> previous{};
        for (std::uint32_t i = 0; i < plan.size(); ++i) {
            const auto& batch = plan[i];
            const auto id = batch.endpoint;
            const auto count = batch.records.size();
            if (!devices[id] || !count || count > hardware.records ||
                (devices[id]->is_fabric() && count != 1)) return {Status::plan, i + 1};
            std::set<std::uint32_t> parents(batch.predecessors.begin(), batch.predecessors.end());
            if (previous[id]) parents.insert(previous[id]);
            previous[id] = i + 1;
            for (auto p : parents) {
                if (!p || p > plan.size()) return {Status::plan, i + 1};
                successors[p - 1].push_back(i);
                ++pending[i];
            }
            for (const auto& inst : batch.records) {
                if (inst.op != Op::flush) continue;
                const auto address = (std::uint64_t{inst.a[3]} << 32) | inst.a[2];
                if (!inst.a[4] || address > UINT64_MAX - inst.a[4]) return {Status::plan, i + 1};
                const auto end = address + inst.a[4];
                for (auto write : outputs)
                    if (write.owner != id && address < write.end && write.start < end)
                        return {Status::plan, i + 1};
                outputs.push_back({address, end, id});
            }
        }
        // Reject cycles before the first frame, including cycles formed by
        // an explicit cross-node edge and an implicit endpoint-order edge.
        auto degree = pending;
        std::vector<std::uint32_t> queue;
        for (std::uint32_t i = 0; i < plan.size(); ++i) if (!degree[i]) queue.push_back(i);
        for (std::size_t head = 0; head < queue.size(); ++head)
            for (auto next : successors[queue[head]])
                if (--degree[next] == 0) queue.push_back(next);
        for (std::uint32_t i = 0; i < plan.size(); ++i)
            if (degree[i]) return {Status::plan, i + 1};
        return {};
    }
};
} // namespace

Schedule run_cluster(std::span<Endpoint* const> endpoints,
                     std::span<const LogicalBatch> plan, Hardware hardware, Policy policy,
                     LinkHistory* history, const ReplyInjection& injection) {
    if (plan.empty() || plan.size() >= UINT32_MAX || endpoints.empty() ||
        !hardware.records || hardware.records > max_records || !policy.timeout_ns)
        return {Status::plan, 0, 0, {}};
    std::array<Endpoint*, 256> by_id{};
    std::array<std::uint32_t, 256> sequences{};
    std::uint32_t epoch = 0;
    for (auto* ep : endpoints) {
        if (!ep || ep->state() != State::ready || !ep->epoch() || by_id[ep->id()] ||
            (epoch && ep->epoch() != epoch)) return {Status::plan, 0, 0, {}};
        by_id[ep->id()] = ep;
        sequences[ep->id()] = ep->next_seq();
        epoch = ep->epoch();
    }
    DependencyGraph graph(plan.size());
    if (auto c = graph.validate(plan, by_id, hardware); !c)
        return {c.status, c.detail, 0, {}};

    Schedule result;
    std::vector<std::unique_ptr<detail::Exchange>> active(plan.size());
    Clock clock;
    Resource host;
    Links shared;
    std::array<Links, 32> local;
    if (history) {
        shared.directions = history->shared;
        for (std::size_t i = 0; i < local.size(); ++i) local[i].directions = history->local[i];
    }
    std::size_t finished = 0;
    std::function<void(std::uint32_t)> submit = [&](std::uint32_t index) {
        const auto& batch = plan[index];
        const auto id = batch.endpoint;
        auto& endpoint = *by_id[id];
        if (sequences[id] == UINT32_MAX || endpoint.busy()) {
            result.status = Status::plan;
            result.failed_batch = index + 1;
            return;
        }
        auto& links = endpoint.is_fabric() ? shared : local.at(id);
        const Route route{id, epoch, sequences[id]++};
        active[index] = std::make_unique<detail::Exchange>(
            endpoint, hardware, policy, route, batch.records,
            injection ? injection(index + 1, batch) : ReplyFilter{}, links.directions,
            clock, links.command, links.data, index + 1);
        active[index]->start([&, index](Status status) {
            if (status != Status::ok) {
                result.status = status;
                result.failed_batch = index + 1;
                return;
            }
            ++finished;
            for (auto next : graph.successors[index]) {
                if (--graph.pending[next] != 0) continue;
                const Key key{plan[next].endpoint, next + 1, 0};
                clock.post(clock.now(), Phase::arrive, key, [&, next] { submit(next); });
            }
        }, &host);
    };
    for (std::uint32_t i = 0; i < plan.size(); ++i) if (!graph.pending[i]) submit(i);
    while (result.status == Status::ok && clock.step()) {}
    if (result.status == Status::ok && finished != plan.size()) result.status = Status::plan;
    result.elapsed = clock.now();
    if (history) {
        history->shared = shared.directions;
        for (std::size_t i = 0; i < local.size(); ++i) history->local[i] = local[i].directions;
    }
    result.transactions.resize(plan.size());
    for (std::size_t i = 0; i < plan.size(); ++i) {
        if (!active[i]) continue;
        auto& tx = result.transactions[i];
        tx = active[i]->take();
        if (result.status != Status::ok && !tx.end_ns) {
            tx.cancelled = true;
            if (!tx.request_frames) tx.request.clear();
            tx.end_ns = result.elapsed;
            tx.elapsed = tx.end_ns - tx.ready_ns;
        }
    }
    return result;
}
} // namespace siant
