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

struct Schedule {
    Status status = Status::ok;
    std::uint32_t failed_batch = 0;
    Time elapsed = 0;
    std::vector<Transaction> transactions;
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
} // namespace siant
