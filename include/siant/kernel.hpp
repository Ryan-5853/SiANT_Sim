#pragma once

#include "siant/memory.hpp"

namespace siant {
// Each local tensor occupies one contiguous allocation. Operand numbering
// matches the ISA. Bit i in reads/writes denotes argument ai. An allowed
// in-place input may match a0 exactly, never partially. No tensor scratch
// space is allocated by these kernels: SOFTMAX uses its destination for
// temporary exponents, and online attention has an explicit state operand.
struct Kernel {
    Instruction inst{};
    std::array<Region, 4> operands{};
    std::uint32_t reads = 0, writes = 1, inplace = 0;
    std::array<std::uint64_t, 4> bytes{};
    std::uint64_t arithmetic = 0;
    bool reads_arg(unsigned i) const { return (reads & (1u << i)) != 0; }
    bool writes_arg(unsigned i) const { return (writes & (1u << i)) != 0; }
};
Check kernel_layout(const Instruction& inst, Kernel& kernel);
Check check_kernel(const Kernel& kernel, const Memory& memory,
                   std::span<const Region> pending = {});
Check execute_kernel(const Kernel& kernel, Memory& memory);
void invalidate_outputs(const Kernel& kernel, Memory& memory);
} // namespace siant
