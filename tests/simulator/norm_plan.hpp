#pragma once

#include "siant/llama.hpp"

namespace siant::llama {
// Dedicated W8A8 experiment. Only NormSession calls this planner.
Layout norm_layout(Model, Options, const Hardware&);
Program norm_plan_step(const Layout&, const Hardware&, Size, Size, std::span<const Size>);

// Check against a freshly generated ordinary paired step at this exact input.
void verify_norm_plan(const Layout&, const Hardware&, const Program&, std::span<const Size>);
} // namespace siant::llama
