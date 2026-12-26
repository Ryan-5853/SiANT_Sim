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

// Endpoints must have completed the same RESET. Unsubmitted batches have no
// request bytes. One control lane and one DDR server serve all Fabric queues.
Schedule run_cluster(std::span<Endpoint* const> endpoints,
                     std::span<const LogicalBatch> plan, Hardware hardware, Policy policy);
} // namespace siant
