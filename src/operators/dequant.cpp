#include "siant/dot.hpp"

#include <algorithm>
#include <cmath>

namespace siant {
Check dequant_layout(const Instruction& inst, DequantLayout& layout) {
    if (inst.op != Op::dequantize) return {Status::opcode, static_cast<std::uint8_t>(inst.op)};
    if (inst.fmt != 3) return {Status::format, 1};
    if (inst.flags) return {Status::format, 2};
    if (inst.reserved) return {Status::format, 3};
    if (inst.a[6]) return {Status::format, 28};
    const auto r = inst.a[3], c = inst.a[4];
    if (!r || !c) return {Status::shape, !r ? 3u : 4u};
    if (std::uint64_t{r} * c > UINT32_MAX / 4) return {Status::range, r * c * 4};
    for (auto i : {0, 1, 2, 5}) if (inst.a[i] % 4) return {Status::align, 4};
    layout = {{inst.a[0], 4 * r * c}, {inst.a[1], 4 * r * c},
              {inst.a[2], 4 * c}, {inst.a[5], 4 * r}, r, c};
    return {};
}

Check check_dequant(const DequantLayout& d, const Memory& memory,
                    std::span<const Region> pending) {
    if (auto c = memory.writable(d.dest); !c) return c;
    for (auto input : {d.input, d.scale, d.activation})
        if (auto c = memory.readable(input, pending); !c) return c;
    if (d.input != d.dest && overlaps(d.input, d.dest))
        return {Status::hazard, std::max(d.input.address, d.dest.address)};
    for (auto s : {d.scale, d.activation})
        if (overlaps(s, d.dest)) return {Status::hazard, std::max(s.address, d.dest.address)};
    return {};
}

Check execute_dequant(const DequantLayout& d, Memory& memory) {
    if (auto c = check_dequant(d, memory); !c) return c;
    if (!memory.numeric()) return memory.write(d.dest, {});
    const auto input = memory.observe(d.input), s = memory.observe(d.scale);
    const auto u = memory.observe(d.activation);
    for (std::uint32_t index = 0; index < d.rows * d.columns; ++index) {
        const float scale = read_f32(s, index % d.columns);
        const float activation = read_f32(u, index / d.columns);
        // Read I32 before overwriting it when D == X. No tensor temporary.
        const float weighted = static_cast<float>(read_i32(input, index)) * scale;
        const float value = weighted * activation;
        if (!(scale > 0) || !(activation > 0) || !std::isfinite(value) ||
            !std::isfinite(scale) || !std::isfinite(activation)) {
            memory.invalidate(d.dest);
            return {Status::numeric, index};
        }
        if (auto c = memory.write({d.dest.address + 4 * index, 4}, f32_bytes(value)); !c) return c;
    }
    return {};
}
} // namespace siant
