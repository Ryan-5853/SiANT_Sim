#pragma once
#include "siant/llama.hpp"

namespace siant::llama {
Layout wave_layout(Model, Options, const Hardware&);
Program wave_plan_step(const Layout&, const Hardware&, Size, Size, std::span<const Size>);

namespace wave {
// Base is the already validated norm (W8A8) or packed V2 (W4A8) step.
// Compare ordered per-route operations, barriers and window lifetime.
// Not an oracle for numerical equivalence or arbitrary input programs.
void verify(const Program& base, const Program& changed);
Program base_step(const Layout&, const Hardware&, Size, Size, std::span<const Size>);
} // namespace wave
} // namespace siant::llama
