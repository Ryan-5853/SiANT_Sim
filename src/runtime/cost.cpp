#include "siant/cost.hpp"
#include "siant/runtime.hpp"
#include "siant/dot.hpp"
#include "siant/kernel.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
namespace {
constexpr std::uint32_t million = 1'000'000;
bool valid_scale(std::uint32_t ppm) { return ppm && ppm <= 100 * million; }
bool adjustable(Op op, std::uint8_t fmt) {
    if (op == Op::fill || op == Op::copy) return fmt == 0;
    if (is_dot(op)) return fmt == 1 || fmt == 2;
    if (op == Op::add) return fmt == 1 || fmt == 3;
    if (op == Op::quantize) return fmt == 2;
    if (op == Op::dequantize) return fmt == 2 || fmt == 3;
    if (op == Op::unpack4) return fmt == 4;
    return is_kernel(op) && fmt == 1;
}

std::uint64_t add_cycles(std::uint64_t a, std::uint64_t b) {
    if (b > UINT64_MAX - a) throw std::overflow_error("CPU cycle count");
    return a + b;
}

std::uint64_t scaled(std::uint64_t value, std::uint32_t ppm) {
    // Keep arithmetic integral and round only the final quotient upward.
    const auto units = value / million;
    const auto tail = ((value % million) * ppm + million - 1) / million;
    if (units > (UINT64_MAX - tail) / ppm) throw std::overflow_error("scaled CPU cost");
    return units * ppm + tail;
}
} // namespace

CpuCostProfile::CpuCostProfile(std::uint32_t axi, std::uint32_t dtcm)
    : axi_ppm(axi), dtcm_ppm(dtcm) {
    if (!valid_scale(axi) || !valid_scale(dtcm))
        throw std::invalid_argument("invalid AXI or DTCM multiplier");
}

void CpuCostProfile::set(Op op, std::uint8_t fmt, CostFactor factor) {
    if (!adjustable(op, fmt) || !valid_scale(factor.scale_ppm))
        throw std::invalid_argument("invalid CPU cost target or multiplier");
    auto& entry = table_.at(static_cast<unsigned>(op)).at(fmt);
    if (entry.scale_ppm) throw std::invalid_argument("duplicate CPU cost target");
    entry = factor;
}

CostFactor CpuCostProfile::get(Op op, std::uint8_t fmt) const {
    const auto& entry = table_.at(static_cast<unsigned>(op)).at(fmt);
    return entry.scale_ppm ? entry : CostFactor{million, 0};
}

CpuCost cost_breakdown(const Instruction& inst, const Hardware& hw) {
    std::uint64_t axi_bytes = 0, dtcm_bytes = 0;
    auto charge = [&](std::uint32_t address, std::uint64_t n) {
        if ((address >> 24) == 1) axi_bytes += n;
        else if ((address >> 24) == 2) dtcm_bytes += n;
        else throw std::invalid_argument("unrecognized memory region");
    };
    std::uint64_t n = 0;
    switch (inst.op) {
    case Op::fill:
        n = inst.a[1];
        charge(inst.a[0], inst.a[1]);
        break;
    case Op::copy:
        n = inst.a[2];
        charge(inst.a[0], inst.a[2]);
        charge(inst.a[1], inst.a[2]);
        break;
    case Op::dot: case Op::gemv: case Op::gemm: {
        DotLayout d;
        if (!dot_layout(inst, d)) throw std::invalid_argument("invalid dot-product layout");
        for (auto r : {d.dest, d.matrix, d.vector}) charge(r.address, r.size);
        if (d.accumulate) charge(d.dest.address, d.dest.size);
        n = (d.quantized ? 2u : 3u) * d.macs();
        break;
    }
    case Op::dequantize: {
        DequantLayout d;
        if (!dequant_layout(inst, d)) throw std::invalid_argument("invalid dequantization layout");
        for (auto r : {d.dest, d.input, d.scale, d.activation}) if (r.size) charge(r.address, r.size);
        n = std::uint64_t{4} * d.rows * d.columns;
        break;
    }
    case Op::signal: case Op::wait:
    case Op::load: case Op::load_async: case Op::store: case Op::store_async:
    case Op::nop: case Op::halt: case Op::reset: case Op::report:
        break;
    default: {
        Kernel kernel;
        if (!kernel_layout(inst, kernel)) throw std::invalid_argument("no cost model for instruction");
        for (unsigned i = 0; i < kernel.operands.size(); ++i)
            if (kernel.bytes[i]) charge(kernel.operands[i].address, kernel.bytes[i]);
        n = kernel.arithmetic;
        break;
    }
    }
    static const CpuCostProfile baseline;
    const auto& profile = hw.cpu_cost ? *hw.cpu_cost : baseline;
    const auto factor = profile.get(inst.op, inst.fmt);
    CpuCost result{n, axi_bytes, dtcm_bytes, hw.dispatch_cycles,
                   factor.scale_ppm, factor.extra_cycles};
    result.arithmetic_cycles = scaled(n, factor.scale_ppm);
    result.traffic_cycles = add_cycles(scaled(axi_bytes, profile.axi_ppm),
                                       scaled(dtcm_bytes, profile.dtcm_ppm));
    const auto body = std::max(result.arithmetic_cycles, result.traffic_cycles);
    result.total_cycles = add_cycles(add_cycles(body, result.extra_cycles), result.dispatch_cycles);
    return result;
}

std::uint64_t cycles(const Instruction& inst, const Hardware& hw) {
    return cost_breakdown(inst, hw).total_cycles;
}
} // namespace siant
