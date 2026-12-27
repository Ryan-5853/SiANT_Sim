#pragma once

#include "siant/llama.hpp"

namespace siant::llama {
// Test-only replacements, bound just to the isolated executables in CMake.
Layout packed_layout(Model, Options, const Hardware&);
Program packed_plan_step(const Layout&, const Hardware&, Size, Size, std::span<const Size>);

namespace packed {
Program transform(const Layout&, const Hardware&, const Program&, std::span<const Size>);
void equivalent(const Layout&, const Program&, const Program&, std::span<const Size>);
} // namespace packed
} // namespace siant::llama
