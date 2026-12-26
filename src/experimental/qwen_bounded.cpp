#include "siant/experimental/qwen_bounded.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <cmath>

namespace siant::qwen::bounded {
namespace {
std::string prefix(Index layer) { return "layer." + std::to_string(layer) + "."; }
siant::Bytes rotation_table(Index positions) {
    siant::Bytes data;
    data.reserve(positions * 64 * 4);
    for (Index p = 0; p < positions; ++p) {
        for (Index i = 0; i < 32; ++i) {
            const float inv = 1.0f / std::pow(10000000.0f, static_cast<float>(i) / 32.0f);
            const float angle = static_cast<float>(p) * inv;
            for (float x : {std::cos(angle), std::sin(angle)}) {
                const auto bytes = f32_bytes(x);
                data.insert(data.end(), bytes.begin(), bytes.end());
            }
        }
    }
    return data;
}
} // namespace

Model::Model(Limits capacity, Index width, Index stripe)
    : limits(capacity), bits(width), columns(stripe), layout(capacity.ddr_bytes) {
    limits.validate();
    if (bits != 4 && bits != 8)
        throw std::invalid_argument("bounded execution needs W8A8 or W4A8, F32 exceeds 1 GiB");
    if (!columns || columns > linear_width || columns % 8 || linear_width % columns ||
        columns * linear_width * 4 > limits.window_bytes)
        throw std::invalid_argument("state stripes must divide 128, use whole lines and fit a window");
    Index owner = layers, slot = 0;
    std::string stem = "model.";
    auto param = [&](const std::string& name, Index bytes) {
        const auto object = layout.add(stem + name, bytes, false);
        parameters.push_back({owner, slot++, object});
        return object;
    };
    auto vector = [&](const std::string& name, Index count) { return param(name, 4 * count); };
    auto matrix = [&](const std::string& name, Index h, Index w) {
        const Index code = owner == layers ? 8u : bits;
        const auto data = param(name, h * (w * code / 8));
        const auto scales = vector(name + ".scale", h);
        return Projection{data, scales, h, w, code};
    };
    tied = matrix("embed_tokens.weight", vocabulary, hidden);
    final_gain = vector("norm.weight", hidden);
    for (owner = 0; owner < layers; ++owner) {
        slot = 1; // skip validation input
        stem = prefix(owner);
        auto& b = blocks[owner];
        b.linear = owner % 4 != 3;
        b.input_gain = vector("input_layernorm.weight", hidden);
        b.post_gain = vector("post_attention_layernorm.weight", hidden);
        b.gate = matrix("mlp.gate_proj.weight", intermediate, hidden);
        b.up = matrix("mlp.up_proj.weight", intermediate, hidden);
        b.down = matrix("mlp.down_proj.weight", hidden, intermediate);
        if (b.linear) {
            stem += "linear_attn.";
            b.q = matrix("in_proj_qkv.weight", channels, hidden);
            b.z = matrix("in_proj_z.weight", projected, hidden);
            b.a = matrix("in_proj_a.weight", linear_heads, hidden);
            b.b = matrix("in_proj_b.weight", linear_heads, hidden);
            b.taps = vector("conv1d.weight", 4 * channels);
            b.bias = vector("dt_bias", linear_heads);
            b.log_a = vector("A_log", linear_heads);
            b.gain = vector("norm.weight", linear_width);
            b.output = matrix("out_proj.weight", hidden, projected);
        } else {
            stem += "self_attn.";
            b.q = matrix("q_proj.weight", 2 * projected, hidden);
            b.k = matrix("k_proj.weight", kv_width, hidden);
            b.v = matrix("v_proj.weight", kv_width, hidden);
            b.query_gain = vector("q_norm.weight", full_width);
            b.key_gain = vector("k_norm.weight", full_width);
            b.output = matrix("o_proj.weight", hidden, projected);
        }
    }
    weight_bytes = layout.size();

    for (Index l = 0; l < layers; ++l) {
        auto& b = blocks[l];
        if (b.linear) {
            for (Index bank = 0; bank < 2; ++bank) {
                const auto start = prefix(l) + "bank." + std::to_string(bank);
                b.states[bank] = layout.add(start + ".state", 4 * projected * linear_width, true);
                b.history[bank] = layout.add(start + ".history", 4 * 3 * channels, true);
            }
        } else {
            const Index bytes = 4 * kv_width * limits.context;
            b.keys = layout.add(prefix(l) + "keys", bytes, true);
            b.values = layout.add(prefix(l) + "values", bytes, true);
        }
    }
    rotary = layout.add("rotary", 4 * limits.context * 64, false);
    auto temp = [&](const std::string& name, Index count) {
        return layout.add("scratch." + name, count * 4, true);
    };
    work = {
        temp("residual", hidden), temp("skip", hidden), temp("normalized", hidden),
        temp("gate", intermediate), temp("up", intermediate), temp("product", intermediate),
        temp("qkv", channels), temp("convolution", channels), temp("z", projected),
        temp("a", linear_heads), temp("b", linear_heads), temp("heads", projected),
        temp("query_gate", projected * 2), temp("kv", kv_width * 2), temp("logits", vocabulary)
    };
}

void Model::bind(Device& device, const Reader& loader) const {
    if (device.limits().ddr_bytes != limits.ddr_bytes || device.limits().context != limits.context ||
        device.limits().window_bytes != limits.window_bytes)
        throw std::invalid_argument("incompatible bounded model and device");
    const auto& all = layout.entries();
    for (std::size_t i = 0; i < parameters.size(); ++i) {
        const auto& ref = parameters[i];
        const auto raw = loader(ref.owner, ref.slot, ref.range.size);
        device.bind(all.at(i), raw);
    }
    for (std::size_t i = parameters.size(); i < all.size(); ++i) {
        const auto& object = all[i];
        if (object.range.address == rotary.address) device.bind(object, rotation_table(limits.context));
        else {
            const auto initial = [&](const Block& b) {
                return b.linear && (object.range.address == b.states[0].address ||
                                    object.range.address == b.history[0].address);
            };
            if (std::any_of(blocks.begin(), blocks.end(), initial))
                device.bind(object, siant::Bytes(object.range.size));
            else device.bind(object);
        }
    }
}

Local::Local(Device& device, Index bits) {
    const auto length = device.limits().window_bytes;
    weight = device.local("weight", std::max(16384u, length));
    expansion = device.local("decoded_or_state", std::max(16384u, length * (bits == 4 ? 2u : 1u)));
    x = device.local("input", channels * 4);
    scale = device.local("row_scales", 512);
    y = device.local("output", channels * 4);
    aux = device.local("aux", 4096);
    codes = device.local("codes", channels, true);
    factor = device.local("activation_scale", 4, true);
    vector = device.local("vectors", 4 * 4 * full_width, true);
    scores = device.local("scores", 4 * device.limits().context, true);
    gain = device.local("gain", 4 * full_width, true);
    coefficients = device.local("coefficients", 2 * 4 * linear_heads, true);
}
} // namespace siant::qwen::bounded
