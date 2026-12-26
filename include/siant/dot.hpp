#pragma once

#include "siant/memory.hpp"

namespace siant {
// RAW little-endian storage, IEEE binary32 values. A DOT is one GEMV row.
// Inputs may alias each other. The destination is exclusive, including ACC.
// Only scalar registers are required. Input byte counts and MACs are shared
// with the synthetic cost model.
struct DotLayout {
    Region dest{}, matrix{}, vector{};
    std::uint32_t rows = 0, columns = 0;
    bool accumulate = false;
    std::uint64_t macs() const { return std::uint64_t{rows} * columns; }
};
Check dot_layout(const Instruction& instruction, DotLayout& layout);
Check check_dot(const DotLayout& layout, const Memory& memory,
                std::span<const Region> pending = {});
Check execute_dot(const DotLayout& layout, Memory& memory);
std::array<std::uint8_t, 4> f32_bytes(float value);
float read_f32(View data, std::size_t index);
} // namespace siant
