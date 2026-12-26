#pragma once
#include "siant/experimental/qwen.hpp"
#include "siant/experimental/qwen_kernels.h"

#include <algorithm>

namespace siant::qwen::kernel {
inline Index length(std::size_t n) {
    if (n > SIANT_QWEN_TILE_FLOATS) throw std::invalid_argument("Qwen kernel tile too large");
    return static_cast<Index>(n);
}
inline siant_qwen_input in(Input x) { return {x.data(), length(x.size())}; }
inline siant_qwen_output out(Output x) { return {x.data(), length(x.size())}; }
inline void checked(siant_qwen_status status) {
    if (status == SIANT_QWEN_OK) return;
    if (status == SIANT_QWEN_NUMERIC) throw std::domain_error("nonfinite Qwen kernel result");
    throw std::invalid_argument("invalid Qwen kernel buffers");
}
inline void rms(Output x, Input gain, bool centered) {
    checked(siant_qwen_rms(out(x), in(gain), centered));
}
inline void gate(Output x, Input factor, bool sigmoid_only) {
    checked(siant_qwen_gate(out(x), in(factor), sigmoid_only));
}
inline void add(Output x, Input value) {
    checked(siant_qwen_add(out(x), in(value)));
}

// The host owns the complete matrix. Only a copied row tile is visible
// to the leaf kernel. This experiment accounts explicit bytes, not time.
inline void project(Input matrix, Input x, Output y, Projections& traffic) {
    if (x.empty() || y.empty() || x.size() > SIANT_QWEN_TILE_FLOATS ||
        matrix.size() != x.size() * y.size()) throw std::invalid_argument("projection shape");
    const auto rows = SIANT_QWEN_TILE_FLOATS / x.size();
    std::vector<float> tile(std::min(rows, y.size()) * x.size());
    for (std::size_t first = 0; first < y.size(); first += rows) {
        const auto n = std::min(rows, y.size() - first), count = n * x.size();
        std::copy_n(matrix.begin() + first * x.size(), count, tile.begin());
        checked(siant_qwen_project(out(y.subspan(first, n)), in(Input(tile).first(count)), in(x)));
        traffic.record(n, x.size());
    }
}
} // namespace siant::qwen::kernel
