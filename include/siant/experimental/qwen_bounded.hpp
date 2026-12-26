#pragma once
#include "siant/experimental/qwen_device.hpp"
#include "siant/experimental/qwen_layer.hpp"

namespace siant::qwen::bounded {
constexpr Index layers = 24;
struct Projection {
    SharedRegion rows, factors;
    Index height, width, bits;
};
struct Block {
    bool linear;
    SharedRegion input_gain{}, post_gain{};
    Projection gate{}, up{}, down{}, q{}, k{}, v{}, z{}, a{}, b{}, output{};
    SharedRegion taps{}, bias{}, log_a{}, gain{}, query_gain{}, key_gain{};
    std::array<SharedRegion, 2> states{}, history{};
    SharedRegion keys{}, values{};
};
struct Workspace {
    SharedRegion residual, skip, normalized, gate, up, product;
    SharedRegion mixed, convolution, z, a, b, heads, query_gate, kv, logits;
};
struct Parameter {
    Index owner, slot;
    SharedRegion range;
};
// slot follows the checked launcher table. The external address is
// allocated independently from the file offset and contains no oracles.
using Reader = std::function<siant::Bytes(Index owner, Index slot, Index bytes)>;
struct Model {
    Model(Limits limits, Index bits, Index columns);
    void bind(Device& device, const Reader& loader) const;
    const Limits limits;
    const Index bits, columns;
    Layout layout;
    std::vector<Parameter> parameters;
    std::uint64_t weight_bytes = 0;
    std::array<Block, layers> blocks{};
    Projection tied{};
    SharedRegion final_gain{}, rotary{};
    Workspace work{};
};
struct Local {
    Local(Device& device, Index bits);
    // Registered resources can be reused only after the preceding
    // operation has finished. All LOAD and STORE transfers use AXI.
    Region weight, expansion, x, scale, y, aux;
    Region codes, factor, vector, scores, gain, coefficients;
};
} // namespace siant::qwen::bounded
