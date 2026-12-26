#pragma once

#include "siant/runtime.hpp"

namespace siant {
// Stable IDs are one-based indices in the logical batch table. Same-endpoint
// order is also an edge, even when a client omits it from predecessors.
struct LogicalBatch {
    std::uint8_t endpoint;
    std::vector<Instruction> records;
    std::vector<std::uint32_t> predecessors;
    std::optional<std::uint32_t> block;
};

// Host diagnostics, independent of wire status words. Batch IDs are
// one-based. Zero denotes a barrier or the absence of a matching batch.
// Static dependency failures have no holder: no command was sent.
struct PlanIssue {
    std::string_view reason;
    std::uint32_t batch = 0;
    std::optional<std::uint8_t> endpoint{};
    std::uint32_t waits_for = 0;
    std::optional<std::uint8_t> waits_for_endpoint{};
    std::uint32_t last_holder = 0;
    std::optional<Route> holder{};
    std::optional<std::uint32_t> window{}, generation{}, attention_state{};
};

struct Schedule {
    Status status = Status::ok;
    std::uint32_t failed_batch = 0;
    Time elapsed = 0;
    std::vector<Transaction> transactions;
    std::vector<PlanIssue> issues{};
};

// A drained token boundary releases the servers, but their last transfer
// directions still determine turnaround for the next token or Host read.
struct LinkHistory {
    Directions shared;
    std::array<Directions, 32> local;
};
using ReplyInjection = std::function<ReplyFilter(std::uint32_t, const LogicalBatch&)>;

// Endpoints must have completed the same RESET. Unsubmitted batches have no
// request bytes. One control lane and one DDR server serve all Fabric queues.
Schedule run_cluster(std::span<Endpoint* const> endpoints,
                     std::span<const LogicalBatch> plan, Hardware hardware, Policy policy,
                     LinkHistory* history = nullptr, const ReplyInjection& injection = {});

// Require final quiescence at a workload or token boundary. Low-level
// callers can deliberately chain subplans that leave windows resident.
void finish_cluster(Schedule& run, std::span<Endpoint* const> endpoints, const Windows& windows);
} // namespace siant
