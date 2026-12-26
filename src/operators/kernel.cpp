#include "siant/kernel.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <stdexcept>

namespace siant {
namespace {
using U = std::uint32_t;
using Wide = std::uint64_t;

Check encoding(const Instruction& inst) {
    U words, flags = 0;
    bool valid = inst.fmt == 1;
    switch (inst.op) {
    case Op::add: words = 4; valid |= inst.fmt == 3; break;
    case Op::mul: case Op::scale: words = 4; break;
    case Op::silu: words = 3; break;
    case Op::rmsnorm: words = 6; break;
    case Op::softmax: words = 5; break;
    case Op::rope: words = 6; flags = 4; break;
    case Op::quantize: words = 5; flags = 2; valid = inst.fmt == 2; break;
    case Op::att_step: words = 7; flags = 8; break;
    case Op::att_end: words = 3; break;
    case Op::unpack4: words = 4; valid = inst.fmt == 4; break;
    default: return {Status::opcode, static_cast<U>(inst.op)};
    }
    if (!valid) return {Status::format, 1};
    if (inst.flags & ~flags) return {Status::format, 2};
    if (inst.reserved) return {Status::format, 3};
    for (auto i = words; i < 7; ++i)
        if (inst.a[i]) return {Status::format, 4 + 4 * i};
    return {};
}

Check shape(const Instruction& inst, Kernel& out) {
    const auto& a = inst.a;
    if (inst.op == Op::att_step || inst.op == Op::att_end) {
        const bool step = inst.op == Op::att_step;
        const U length = step ? a[4] : 1, d = step ? a[5] : a[2];
        if (!length) return {Status::shape, 4};
        if (!d) return {Status::shape, step ? 5u : 2u};
        if (step && !std::isfinite(std::bit_cast<float>(a[6]))) return {Status::shape, 6};
        if (d > UINT32_MAX / 4 - 2) return {Status::range, (d + 2) * 4};
        if (Wide{length} * d > UINT32_MAX / 4) return {Status::range, length * d * 4};
        const U state = (d + 2) * 4;
        out.operands[0] = {a[0], step ? state : d * 4};
        out.operands[1] = {a[1], step ? d * 4 : state};
        if (step) {
            out.operands[2] = {a[2], length * d * 4};
            out.operands[3] = {a[3], length * d * 4};
            out.reads = inst.flags ? 14 : 15;
            out.arithmetic = length * (8ull * d + 80);
        } else {
            out.reads = 2;
            out.arithmetic = 2ull * d;
        }
        return {};
    }
    // At most two u32 dimensions. Check every byte product before deriving
    // traffic, row offsets and arithmetic costs, which may exceed 32 bits.
    const bool two_args = inst.op == Op::scale || inst.op == Op::silu ||
                          inst.op == Op::softmax || inst.op == Op::unpack4;
    const bool matrix = inst.op == Op::rmsnorm || inst.op == Op::softmax ||
                        inst.op == Op::rope || inst.op == Op::quantize || inst.op == Op::unpack4;
    const U axis = two_args ? 2 : 3;
    const U r = matrix ? a[axis] : 1;
    const U c = a[axis + matrix];
    if (!r) return {Status::shape, axis};
    if (!c) return {Status::shape, axis + matrix};
    const Wide n = Wide{r} * c;
    const U width = inst.op == Op::unpack4 ? 1 : 4;
    if (n > UINT32_MAX / width) return {Status::range, r * c * width};
    const U bytes = r * c * width;
    out.reads = two_args ? 2 : 6;
    out.inplace = 2;
    out.operands[0] = {a[0], bytes};
    out.operands[1] = {a[1], bytes};
    if (!two_args) out.operands[2] = {a[2], bytes};
    switch (inst.op) {
    case Op::add: case Op::mul:
        out.inplace = 6;
        out.arithmetic = 2 * n;
        break;
    case Op::scale:
        if (!std::isfinite(std::bit_cast<float>(a[3]))) return {Status::shape, 3};
        out.arithmetic = 2 * n;
        break;
    case Op::silu:
        out.arithmetic = 40 * n;
        break;
    case Op::rmsnorm: {
        const auto eps = std::bit_cast<float>(a[5]);
        if (!std::isfinite(eps) || !(eps > 0)) return {Status::shape, 5};
        out.operands[2].size = c * 4;
        out.bytes[1] = 4 * n; // second pass over X
        out.arithmetic = 5 * n + 24ull * r;
        break;
    }
    case Op::softmax: {
        if (a[4] > c) return {Status::shape, 4};
        const Wide v = Wide{r} * a[4];
        out.bytes[0] = 8 * v; // temporary exponent write + read
        out.bytes[1] = 8 * v; // maximum + exponential over valid prefix only
        out.arithmetic = 40 * v + n;
        break;
    }
    case Op::rope:
        if (!a[5] || a[5] % 2 || a[5] > c) return {Status::shape, 5};
        out.operands[2].size = 4 * a[5];
        out.arithmetic = 8ull * r * (a[5] / 2);
        break;
    case Op::quantize:
        out.inplace = 0;
        out.operands[0].size = r * c;
        out.operands[2].size = r * 4;
        if (!inst.flags) {
            out.reads = 2;
            out.writes = 5;
            out.bytes[1] = 4 * n; // dynamic scale scan
        }
        out.arithmetic = 10 * n;
        break;
    case Op::unpack4:
        out.inplace = 0;
        out.operands[1].size = r * (c / 2 + c % 2);
        out.arithmetic = 3 * n;
        break;
    default: throw std::logic_error("bad kernel encoding");
    }
    return {};
}
} // namespace

Check kernel_layout(const Instruction& inst, Kernel& out) {
    out = {};
    out.inst = inst;
    if (auto c = encoding(inst); !c) return c;
    if (auto c = shape(inst, out); !c) return c;
    for (unsigned i = 0; i < out.operands.size(); ++i) {
        auto r = out.operands[i];
        if (!r.size) continue;
        if (inst.op != Op::unpack4 && (inst.op != Op::quantize || i) && r.address % 4)
            return {Status::align, 4};
        if (out.reads_arg(i) && !(inst.op == Op::softmax && i == 1)) out.bytes[i] += r.size;
        if (out.writes_arg(i)) out.bytes[i] += r.size;
    }
    return {};
}

Check check_kernel(const Kernel& kernel, const Memory& memory, std::span<const Region> pending) {
    const auto& inst = kernel.inst;
    for (unsigned i = 0; i < kernel.operands.size(); ++i) {
        const auto r = kernel.operands[i];
        if (!r.size) continue;
        if (auto c = memory.writable(r); !c) return c;
        for (unsigned j = 0; j < i; ++j) {
            const auto p = kernel.operands[j];
            if (!p.size || !overlaps(p, r)) continue;
            if (p == r && !j && (kernel.inplace & (1u << i))) continue;
            if (kernel.writes_arg(j) || kernel.writes_arg(i) || inst.op == Op::quantize)
                return {Status::hazard, std::max(r.address, p.address)};
        }
        if (!kernel.reads_arg(i)) continue;
        if (inst.op == Op::softmax && i == 1) {
            const auto prefix = inst.a[4] * 4;
            if (!prefix) continue;
            for (U row = 0; row < inst.a[2]; ++row) {
                const Region visible{r.address + row * inst.a[3] * 4, prefix};
                if (auto c = memory.readable(visible, pending); !c) return c;
            }
        } else if (auto c = memory.readable(r, pending); !c) return c;
    }
    return {};
}

void invalidate_outputs(const Kernel& k, Memory& memory) {
    for (unsigned i = 0; i < k.operands.size(); ++i)
        if (k.writes_arg(i)) memory.invalidate(k.operands[i]);
}
} // namespace siant
