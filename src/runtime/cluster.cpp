#include "siant/cluster.hpp"
#include "exchange.hpp"

#include <algorithm>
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

    template<class Unfinished>
    void describe_waits(std::span<const LogicalBatch> plan, Unfinished unfinished,
                        Schedule& result) const {
        // Only edges between unresolved vertices remain relevant. Include
        // the implicit per-endpoint FIFO edges, even for a static cycle.
        for (std::uint32_t p = 0; p < plan.size(); ++p) {
            if (!unfinished(p)) continue;
            for (auto i : successors[p]) {
                if (!unfinished(i)) continue;
                const auto& parents = plan[i].predecessors;
                const bool declared = std::find(parents.begin(), parents.end(), p + 1) != parents.end();
                PlanIssue issue{declared ? "predecessor" : "endpoint_order",
                                i + 1, plan[i].endpoint, p + 1, plan[p].endpoint};
                if (!result.transactions.empty() && result.transactions[p].request_frames) {
                    issue.last_holder = p + 1;
                    issue.holder = result.transactions[p].route;
                }
                result.issues.push_back(issue);
            }
        }
    }

    Check validate(std::span<const LogicalBatch> plan, const std::array<Endpoint*, 256>& devices,
                   const Hardware& hardware, Schedule& result) {
        struct Write { std::uint64_t start, end; std::uint8_t owner; std::uint32_t batch; };
        std::vector<Write> outputs;
        std::array<std::uint32_t, 256> previous{};
        for (std::uint32_t i = 0; i < plan.size(); ++i) {
            const auto& batch = plan[i];
            const auto id = batch.endpoint;
            const auto count = batch.records.size();
            auto reject = [&](std::string_view reason, std::uint32_t parent = 0) {
                PlanIssue issue{reason, i + 1, id, parent};
                if (parent && parent <= plan.size()) issue.waits_for_endpoint = plan[parent - 1].endpoint;
                result.issues.push_back(issue);
                return Check{Status::plan, i + 1};
            };
            if (!devices[id]) return reject("unknown_endpoint");
            if (!count || count > hardware.records ||
                (devices[id]->is_fabric() && count != 1)) return reject("record_count");
            std::set<std::uint32_t> parents(batch.predecessors.begin(), batch.predecessors.end());
            if (previous[id]) parents.insert(previous[id]);
            previous[id] = i + 1;
            for (auto p : parents) {
                if (!p || p > plan.size()) return reject("invalid_predecessor", p);
                successors[p - 1].push_back(i);
                ++pending[i];
            }
            for (const auto& inst : batch.records) {
                if (inst.op != Op::flush) continue;
                const auto address = (std::uint64_t{inst.a[3]} << 32) | inst.a[2];
                if (!inst.a[4] || address > UINT64_MAX - inst.a[4]) return reject("output_range");
                const auto end = address + inst.a[4];
                for (auto write : outputs)
                    if (write.owner != id && address < write.end && write.start < end)
                        return reject("output_overlap", write.batch);
                outputs.push_back({address, end, id, i + 1});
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
        for (std::uint32_t i = 0; i < plan.size(); ++i) {
            if (!degree[i]) continue;
            describe_waits(plan, [&](auto j) { return degree[j] != 0; }, result);
            return {Status::plan, i + 1};
        }
        return {};
    }
};
} // namespace

Schedule run_cluster(std::span<Endpoint* const> endpoints,
                     std::span<const LogicalBatch> plan, Hardware hardware, Policy policy,
                     LinkHistory* history, const ReplyInjection& injection) {
    if (plan.empty() || plan.size() >= UINT32_MAX || endpoints.empty() ||
        !hardware.records || hardware.records > max_records || !policy.timeout_ns)
        return {Status::plan, 0, 0, {}, {{"invalid_cluster"}}};
    std::array<Endpoint*, 256> by_id{};
    std::array<std::uint32_t, 256> sequences{};
    std::uint32_t epoch = 0;
    for (auto* ep : endpoints) {
        if (!ep || ep->busy() || ep->state() != State::ready || !ep->epoch() || by_id[ep->id()] ||
            (epoch && ep->epoch() != epoch)) {
            PlanIssue issue{ep && ep->busy() ? "endpoint_busy" : "endpoint_state"};
            if (ep) {
                issue.endpoint = ep->id();
                issue.holder = ep->in_flight();
            }
            return {Status::plan, 0, 0, {}, {issue}};
        }
        by_id[ep->id()] = ep;
        sequences[ep->id()] = ep->next_seq();
        epoch = ep->epoch();
    }
    DependencyGraph graph(plan.size());
    Schedule result;
    if (auto c = graph.validate(plan, by_id, hardware, result); !c) {
        result.status = c.status;
        result.failed_batch = c.detail;
        return result;
    }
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
            PlanIssue issue{endpoint.busy() ? "endpoint_busy" : "sequence_exhausted", index + 1, id};
            issue.holder = endpoint.in_flight();
            result.issues.push_back(issue);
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
    const bool stalled = result.status == Status::ok && finished != plan.size();
    if (stalled) result.status = Status::plan;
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
    if (stalled) {
        auto unfinished = [&](auto i) {
            const auto& tx = result.transactions[i];
            return !active[i] || tx.cancelled;
        };
        for (std::uint32_t i = 0; i < plan.size(); ++i) {
            if (!unfinished(i) || graph.pending[i]) continue;
            if (!result.failed_batch) result.failed_batch = i + 1;
            PlanIssue issue{"event_queue_empty", i + 1, plan[i].endpoint};
            if (result.transactions[i].request_frames) {
                issue.last_holder = i + 1;
                issue.holder = result.transactions[i].route;
            }
            result.issues.push_back(issue);
        }
        graph.describe_waits(plan, unfinished, result);
    }
    return result;
}

void finish_cluster(Schedule& run, std::span<Endpoint* const> endpoints, const Windows& windows) {
    if (run.status != Status::ok) return;
    auto blocked = [&](PlanIssue issue) {
        if (issue.holder) {
            // A resource can predate this subplan. Only an exact match of
            // endpoint, epoch and sequence identifies a local holder batch.
            for (std::size_t i = 0; i < run.transactions.size(); ++i) {
                const auto& tx = run.transactions[i];
                if (tx.request_frames && tx.route == *issue.holder) {
                    issue.last_holder = static_cast<std::uint32_t>(i + 1);
                    break;
                }
            }
            if (!run.failed_batch) run.failed_batch = issue.last_holder;
        }
        run.issues.push_back(issue);
        run.status = Status::plan;
    };
    for (const auto& window : windows.held()) {
        PlanIssue issue{"unreleased_window"};
        issue.holder = window.holder;
        issue.window = window.index;
        issue.generation = window.generation;
        blocked(issue);
    }
    for (const auto* ep : endpoints) {
        if (!ep) {
            blocked({"endpoint_state"});
            continue;
        }
        if (ep->busy() || ep->state() != State::ready || !ep->events_empty()) {
            PlanIssue issue{ep->events_empty() ? "endpoint_state" : "unconsumed_event", 0, ep->id()};
            issue.holder = ep->in_flight();
            blocked(issue);
        }
        for (const auto& [address, route] : ep->held_queries()) {
            PlanIssue issue{"unfinished_attention", 0, ep->id()};
            issue.holder = route;
            issue.attention_state = address;
            blocked(issue);
        }
    }
}
} // namespace siant
