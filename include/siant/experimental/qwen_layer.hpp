#pragma once
#include "siant/experimental/qwen.hpp"

namespace siant::qwen {
constexpr Index intermediate = 3584, vocabulary = 248320;

struct LayerWeights {
    Input input_gain, post_gain;
    Matrix gate, up, down;
};
struct LayerResult {
    std::array<float, hidden> hidden_states{}, residual{}, post_norm{}, output{};
    std::array<float, intermediate> product{};
    Result attention;
    std::array<float, 3> scales{};
};

// Attention publishes its candidate state only after the finishing function
// has completed both residuals and the entire MLP. A caller can retry a
// failed position with the untouched state and original residual input.
LayerResult layer_step(LinearBlock& block, Input residual, const LinearWeights& attention,
                       const LayerWeights& weights, Projections& mlp, Fault fault = {}, Ticket ticket = 0);
LayerResult layer_step(FullBlock& block, Input residual, const FullWeights& attention,
                       const LayerWeights& weights, Projections& mlp, Fault fault = {}, Ticket ticket = 0);
void final_norm(Output hidden_state, Input gain);
// One output tile of the tied embedding, at most 16 contiguous rows.
void logits(Output values, Input rows, Input normalized, Projections& traffic);
// I8 tied rows. The same complete activation covers every tile.
void logits(Output values, Matrix rows, const Activation& x, Projections& traffic);
void embedding(Output value, Bytes row, float scale);
} // namespace siant::qwen
