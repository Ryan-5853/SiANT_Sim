#pragma once

#include "siant/wire.hpp"

namespace siant {
struct Hardware;

struct CostFactor {
    std::uint32_t scale_ppm = 0, extra_cycles = 0;
};

// Only arithmetic op/format pairs can be overridden. Links, DMA and
// protocol dispatch are independent resources accounted elsewhere.
class CpuCostProfile {
public:
    explicit CpuCostProfile(std::uint32_t axi_ppm = 1'000'000,
                            std::uint32_t dtcm_ppm = 250'000);
    const std::uint32_t axi_ppm, dtcm_ppm;
    void set(Op op, std::uint8_t fmt, CostFactor factor);
    CostFactor get(Op op, std::uint8_t fmt) const;
private:
    std::array<std::array<CostFactor, 5>, 47> table_{};
};

struct CpuCost {
    std::uint64_t arithmetic_base_cycles = 0, axi_bytes = 0, dtcm_bytes = 0;
    std::uint32_t dispatch_cycles = 0, scale_ppm = 1'000'000, extra_cycles = 0;
    std::uint64_t arithmetic_cycles = 0, traffic_cycles = 0, total_cycles = 0;
};
CpuCost cost_breakdown(const Instruction& inst, const Hardware& hw);
std::uint64_t cycles(const Instruction& inst, const Hardware& hw);
} // namespace siant
