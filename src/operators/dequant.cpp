#include "siant/dot.hpp"

#include <algorithm>
#include <bit>
#include <cmath>

namespace siant {
Check dequant_layout(const Instruction& inst, DequantLayout& layout) {
    if (inst.op != Op::dequantize) return {Status::opcode, static_cast<std::uint8_t>(inst.op)};
    const bool i8 = inst.fmt == 2;
    if (!i8 && inst.fmt != 3) return {Status::format, 1};
    if (inst.flags) return {Status::format, 2};
    if (inst.reserved) return {Status::format, 3};
    if (i8 && inst.a[5]) return {Status::format, 24};
    if (inst.a[6]) return {Status::format, 28};
    const auto r = inst.a[3], c = inst.a[4];
    if (!r || !c) return {Status::shape, !r ? 3u : 4u};
    if (std::uint64_t{r} * c > UINT32_MAX / 4) return {Status::range, r * c * 4};
    for (auto i : {0, 1, 2, 5})
        if ((!i8 || i != 1) && inst.a[i] % 4) return {Status::align, 4};
    layout = {{inst.a[0], 4 * r * c}, {inst.a[1], (i8 ? 1u : 4u) * r * c},
              {inst.a[2], 4 * (i8 ? r : c)}, {inst.a[5], i8 ? 0u : 4 * r}, r, c, i8};
    return {};
}

Check check_dequant(const DequantLayout& d, const Memory& memory,
                    std::span<const Region> pending) {
    if (auto c = memory.writable(d.dest); !c) return c;
    for (auto input : {d.input, d.scale, d.activation}) {
        if (!input.size) continue;
        if (auto c = memory.readable(input, pending); !c) return c;
    }
    if ((d.i8 || d.input != d.dest) && overlaps(d.input, d.dest))
        return {Status::hazard, std::max(d.input.address, d.dest.address)};
    for (auto s : {d.scale, d.activation})
        if (s.size && overlaps(s, d.dest)) return {Status::hazard, std::max(s.address, d.dest.address)};
    return {};
}

Check execute_dequant(const DequantLayout& d, Memory& memory) {
    if (auto c = check_dequant(d, memory); !c) return c;
    if (!memory.numeric()) return memory.write(d.dest, {});
    const auto input = memory.observe(d.input), s = memory.observe(d.scale);
    const auto u = d.i8 ? View{} : memory.observe(d.activation);
    for (std::uint32_t index = 0; index < d.rows * d.columns; ++index) {
        const float scale = read_f32(s, d.i8 ? index / d.columns : index % d.columns);
        const float activation = d.i8 ? 1.0f : read_f32(u, index / d.columns);
        // Read I32 before overwriting it when D == X. No tensor temporary.
        const auto raw = d.i8 ? std::bit_cast<std::int8_t>(input[index]) : read_i32(input, index);
        const float weighted = static_cast<float>(raw) * scale;
        const float value = weighted * activation;
        if ((d.i8 && raw == -128) || !(scale > 0) || !(activation > 0) || !std::isfinite(value) ||
            !std::isfinite(scale) || !std::isfinite(activation)) {
            memory.invalidate(d.dest);
            return {Status::numeric, index};
        }
        if (auto c = memory.write({d.dest.address + 4 * index, 4}, f32_bytes(value)); !c) return c;
    }
    return {};
}
} // namespace siant
