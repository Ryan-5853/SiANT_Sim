#pragma once

#include "siant/cluster.hpp"

#include <ostream>

namespace simulation {
// Only fixed simulator reason codes and integer coordinates are emitted.
// An entire inference has global batch IDs, while each token is scheduled
// independently. Endpoint IDs, epochs, sequences and windows stay local.
inline void write_plan_issues(std::ostream& out, std::span<const siant::PlanIssue> issues,
                              std::uint32_t offset = 0) {
    if (issues.empty()) return;
    auto batch = [&](std::uint32_t id) {
        if (id) out << std::uint64_t{offset} + id;
        else out << "null";
    };
    auto optional = [&](auto value) {
        if (value) out << +*value;
        else out << "null";
    };
    out << ",\"plan_issues\":[";
    bool comma = false;
    for (const auto& issue : issues) {
        if (comma) out << ',';
        comma = true;
        out << "{\"reason\":\"" << issue.reason << "\",\"batch\":";
        batch(issue.batch);
        out << ",\"endpoint\":";
        optional(issue.endpoint);
        out << ",\"waits_for\":";
        batch(issue.waits_for);
        out << ",\"waits_for_endpoint\":";
        optional(issue.waits_for_endpoint);
        out << ",\"last_holder\":";
        batch(issue.last_holder);
        out << ",\"holder\":";
        if (issue.holder)
            out << "{\"endpoint\":" << +issue.holder->endpoint << ",\"epoch\":" << issue.holder->epoch
                << ",\"seq\":" << issue.holder->seq << '}';
        else out << "null";
        if (issue.window)
            out << ",\"window\":" << *issue.window << ",\"generation\":" << issue.generation.value();
        if (issue.attention_state) out << ",\"attention_state\":" << *issue.attention_state;
        out << '}';
    }
    out << ']';
}
} // namespace simulation
