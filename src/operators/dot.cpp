#include "siant/dot.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace siant {
static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);

template<class Word>
std::array<std::uint8_t, 4> word_bytes(Word value) {
    auto bits = std::bit_cast<std::uint32_t>(value);
    std::array<std::uint8_t, 4> out{};
    for (std::size_t i = 0; i < 4; ++i) out[i] = static_cast<std::uint8_t>(bits >> (8 * i));
    return out;
}

std::uint32_t read_word(View data, std::size_t index) {
    if (index >= data.size() / 4) throw std::out_of_range("word index outside view");
    std::uint32_t bits = 0;
    for (std::size_t i = 0; i < 4; ++i)
        bits |= std::uint32_t{data[4 * index + i]} << (8 * i);
    return bits;
}
std::array<std::uint8_t, 4> f32_bytes(float value) { return word_bytes(value); }
std::array<std::uint8_t, 4> i32_bytes(std::int32_t value) { return word_bytes(value); }
float read_f32(View data, std::size_t index) { return std::bit_cast<float>(read_word(data, index)); }
std::int32_t read_i32(View data, std::size_t index) {
    return std::bit_cast<std::int32_t>(read_word(data, index));
}

Check dot_layout(const Instruction& inst, DotLayout& layout) {
    if (!is_dot(inst.op)) return {Status::opcode, static_cast<std::uint8_t>(inst.op)};
    if (inst.fmt != 1 && inst.fmt != 2) return {Status::format, 1};
    if (inst.flags & ~1) return {Status::format, 2};
    if (inst.reserved) return {Status::format, 3};
    const auto dot = inst.op == Op::dot;
    const auto gemm = inst.op == Op::gemm;
    const unsigned k_arg = dot ? 3u : gemm ? 5u : 4u;
    for (unsigned i = k_arg + 1; i < 7; ++i)
        if (inst.a[i]) return {Status::format, 4 + 4 * i};
    const auto m = dot ? 1u : inst.a[3], k = inst.a[k_arg], t = gemm ? inst.a[4] : 1u;
    if (!m) return {Status::shape, 3};
    if (!t) return {Status::shape, 4};
    if (!k) return {Status::shape, k_arg};
    // The product of two u32 fits in u64. Check the byte count before
    // scaling the storage width or narrowing it to the ISA local length.
    const auto width = inst.fmt == 2 ? 1u : 4u;
    if (std::uint64_t{t} * m > UINT32_MAX / 4) return {Status::range, t * m * 4};
    for (auto n : {m, t})
        if (std::uint64_t{n} * k > UINT32_MAX / width)
            return {Status::range, n * k * width};
    for (int i = 0; i < (inst.fmt == 2 ? 1 : 3); ++i)
        if (inst.a[i] % 4) return {Status::align, 4};
    layout = {{inst.a[0], t * m * 4}, {inst.a[1], m * k * width}, {inst.a[2], t * k * width},
              m, k, (inst.flags & 1) != 0, inst.fmt == 2, t};
    return {};
}

Check check_dot(const DotLayout& layout, const Memory& memory, std::span<const Region> pending) {
    for (auto range : {layout.dest, layout.matrix, layout.vector})
        if (auto c = memory.writable(range); !c) return c;
    for (auto input : {layout.matrix, layout.vector}) {
        if (overlaps(input, layout.dest))
            return {Status::hazard, std::max(input.address, layout.dest.address)};
        if (auto c = memory.readable(input, pending); !c) return c;
    }
    if (layout.accumulate) return memory.readable(layout.dest, pending);
    return {};
}

Check execute_dot(const DotLayout& layout, Memory& memory) {
    if (auto c = check_dot(layout, memory); !c) return c;
    if (!memory.numeric()) return memory.write(layout.dest, {});
    const auto matrix = memory.observe(layout.matrix);
    const auto vector = memory.observe(layout.vector);
    const auto prior = layout.accumulate ? memory.observe(layout.dest) : View{};
    auto numeric_fault = [&](std::uint32_t index) {
        memory.invalidate(layout.dest);
        return Check{Status::numeric, index};
    };
    for (std::uint32_t row = 0; row < layout.tokens * layout.rows; ++row) {
        const auto row_w = row % layout.rows * layout.columns;
        const auto row_x = row / layout.rows * layout.columns;
        if (layout.quantized) {
            std::int64_t sum = layout.accumulate ? read_i32(prior, row) : 0;
            for (std::uint32_t k = 0; k < layout.columns; ++k) {
                const auto index = row_w + k;
                const auto w = std::bit_cast<std::int8_t>(matrix[index]);
                const auto x = std::bit_cast<std::int8_t>(vector[row_x + k]);
                if (w == -128) return numeric_fault(index);
                if (x == -128) return numeric_fault(row_x + k);
                sum += w * x;
                if (sum < INT32_MIN || sum > INT32_MAX) return numeric_fault(row);
            }
            auto bytes = i32_bytes(static_cast<std::int32_t>(sum));
            if (auto c = memory.write({layout.dest.address + 4 * row, 4}, bytes); !c) return c;
            continue;
        }
        float sum = layout.accumulate ? read_f32(prior, row) : 0.0f;
        if (!std::isfinite(sum)) return numeric_fault(row);
        for (std::uint32_t k = 0; k < layout.columns; ++k) {
            auto index = row_w + k;
            const float w = read_f32(matrix, index);
            const float x = read_f32(vector, row_x + k);
            if (!std::isfinite(w)) return numeric_fault(index);
            if (!std::isfinite(x)) return numeric_fault(row_x + k);
            // Separate IEEE-754 rounding, compiled with -ffp-contract=off.
            const float product = w * x;
            sum = sum + product;
            if (!std::isfinite(sum)) return numeric_fault(row);
        }
        if (auto c = memory.write({layout.dest.address + 4 * row, 4}, f32_bytes(sum)); !c)
            return c;
    }
    return {};
}
} // namespace siant
