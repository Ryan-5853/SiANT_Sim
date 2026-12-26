#pragma once

#include "siant/cluster.hpp"

namespace siant {
constexpr std::uint32_t width = 4096;

struct Workload {
    std::uint32_t nodes = 4, rows = 4096;
    bool pipeline = true, replan = false;
};
struct Binding {
    std::string_view id;
    Region region;
    std::uint32_t alignment;
    std::uint32_t occupied() const {
        return (region.size + alignment - 1) & ~(alignment - 1);
    }
};
struct Partition {
    std::uint32_t node, first, rows;
    std::vector<Binding> locals;
    std::uint32_t peak_axi = 0, peak_dtcm = 0, high_axi = 0, high_dtcm = 0;
    Region local(std::string_view id) const;
};
struct W8Plan {
    Workload workload;
    std::uint32_t tile_rows = 0;
    SharedRegion w{}, x{}, s{}, u{}, y{};
    std::vector<Partition> partitions;
    std::vector<LogicalBatch> batches;
};
W8Plan make_plan(Workload options, const Hardware& hardware);

// Numeric data is observed only after all dependent FLUSH replies. Partial
// sums are a verification snapshot, never part of the data path.
struct W8Result {
    Schedule schedule;
    Bytes output;
    std::vector<std::int32_t> partial;
    bool checked = false;
    std::optional<std::uint32_t> mismatch;
    std::string_view stage = "probe";
    Time wall_ns = 0;
};
W8Result execute_plan(const W8Plan& plan, const Hardware& hardware, Policy policy, bool numeric);
} // namespace siant
