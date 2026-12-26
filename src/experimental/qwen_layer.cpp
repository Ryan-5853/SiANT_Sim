#include "siant/experimental/qwen_layer.hpp"
#include "qwen_kernels.hpp"

namespace siant::qwen {
namespace {
template<class Run>
LayerResult complete(Input x, const LayerWeights& w, Projections& mlp, Run attention) {
    if (x.size() != hidden || w.input_gain.size() != hidden || w.post_gain.size() != hidden ||
        w.gate.size() != intermediate * hidden || w.up.size() != w.gate.size() ||
        w.down.size() != w.gate.size()) throw std::invalid_argument("decoder layer shape");
    LayerResult result;
    std::copy(x.begin(), x.end(), result.hidden_states.begin());
    kernel::rms(result.hidden_states, w.input_gain, true);
    result.attention = attention(result.hidden_states, [&](const Result& a) {
        result.residual = a.output;
        kernel::add(result.residual, x);
        result.post_norm = result.residual;
        kernel::rms(result.post_norm, w.post_gain, true);

        std::array<float, intermediate> gate;
        kernel::project(w.gate, result.post_norm, gate, mlp);
        kernel::project(w.up, result.post_norm, result.product, mlp);
        kernel::gate(result.product, gate, false);
        kernel::project(w.down, result.product, result.output, mlp);
        kernel::add(result.output, result.residual);
    });
    return result;
}
} // namespace

LayerResult layer_step(LinearBlock& block, Input x, const LinearWeights& a,
                       const LayerWeights& w, Projections& mlp, Fault fault, Ticket ticket) {
    return complete(x, w, mlp, [&](Input data, const BeforeCommit& finish) {
        return block.step(data, a, fault, finish, ticket);
    });
}

LayerResult layer_step(FullBlock& block, Input x, const FullWeights& a,
                       const LayerWeights& w, Projections& mlp, Fault fault, Ticket ticket) {
    if ((fault.site != Fault::Site::none && fault.site != Fault::Site::commit) || fault.tile)
        throw std::invalid_argument("unsupported full attention fault");
    return complete(x, w, mlp, [&](Input data, const BeforeCommit& finish) {
        return block.step(data, a, fault.site == Fault::Site::commit, finish, ticket);
    });
}

void final_norm(Output x, Input gain) {
    if (x.size() != hidden) throw std::invalid_argument("final norm shape");
    kernel::rms(x, gain, true);
}

void logits(Output values, Input rows, Input normalized, Projections& traffic) {
    if (normalized.size() != hidden)
        throw std::invalid_argument("normalized hidden width");
    kernel::checked(siant_qwen_project(kernel::out(values), kernel::in(rows), kernel::in(normalized)));
    traffic.record(values.size(), normalized.size());
}
} // namespace siant::qwen
