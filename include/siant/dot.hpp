#pragma once

#include "siant/memory.hpp"

namespace siant {
// RAW little-endian storage, IEEE binary32 or symmetric I8 with I32 sums.
// A DOT is one GEMV row. GEMM applies the same weights to T contiguous
// vectors, writing D[T,M] in order without a temporary transpose.
// Inputs may alias each other. The destination is exclusive, including ACC.
// Only scalar registers are required. Input byte counts and MACs are shared
// with the synthetic cost model.
struct DotLayout {
    Region dest{}, matrix{}, vector{};
    std::uint32_t rows = 0, columns = 0;
    bool accumulate = false, quantized = false;
    std::uint32_t tokens = 1;
    std::uint64_t macs() const { return std::uint64_t{tokens} * rows * columns; }
};
Check dot_layout(const Instruction& instruction, DotLayout& layout);
Check check_dot(const DotLayout& layout, const Memory& memory,
                std::span<const Region> pending = {});
Check execute_dot(const DotLayout& layout, Memory& memory);
std::array<std::uint8_t, 4> f32_bytes(float value);
float read_f32(View data, std::size_t index);
std::array<std::uint8_t, 4> i32_bytes(std::int32_t value);
std::int32_t read_i32(View data, std::size_t index);

struct DequantLayout {
    Region dest{}, input{}, scale{}, activation{};
    std::uint32_t rows = 0, columns = 0;
    bool i8 = false;
};
Check dequant_layout(const Instruction& inst, DequantLayout& layout);
Check check_dequant(const DequantLayout& layout, const Memory& memory,
                    std::span<const Region> pending = {});
Check execute_dequant(const DequantLayout& layout, Memory& memory);
} // namespace siant
