#include "siant/llama.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <stdexcept>

namespace siant::llama {
namespace {
Size bits(float value) { return std::bit_cast<Size>(value); }
SharedRegion slice(const Tensor& t, Size first, Size count) {
    // A contiguous F32 vector in DDR. Its first or final byte need not lie
    // on an AXI line; the receiving and sending DMA addresses always do.
    if (t.type != Type::f32 || !count || first > t.region.size / 4 ||
        count > t.region.size / 4 - first) throw std::invalid_argument("invalid vector slice");
    return {t.region.address + 4ull * first, 4 * count};
}

class Builder {
public:
    Builder(const Layout& layout, const Hardware& hw, Program& program)
        : layout_(layout), model_(layout.model), hw_(hw), p_(program) {}

    void emit() {
        embedding();
        std::string previous = "input";
        for (Size layer = 0; layer < model_.layers; ++layer) {
            mark_.layer = layer;
            const auto prefix = layer_name(layer, "");
            norm(previous, prefix + "input_layernorm.weight", "u", "input_norm");
            const auto att = prefix + "self_attn.";
            linear("u", att + "q_proj.weight", prefix + "q", "q_proj");
            linear("u", att + "k_proj.weight", prefix + "k_raw", "k_proj");
            linear("u", att + "v_proj.weight", prefix + "v", "v_proj");
            attention(layer, prefix);
            linear(prefix + "heads", att + "o_proj.weight", "o", "o_proj");
            residual(previous, "o", prefix + "h", "attention_residual");
            norm(prefix + "h", prefix + "post_attention_layernorm.weight", "u", "post_norm");
            const auto mlp = prefix + "mlp.";
            linear("u", mlp + "gate_proj.weight", "gate", "gate_proj");
            linear("u", mlp + "up_proj.weight", "up", "up_proj");
            product();
            linear("product", mlp + "down_proj.weight", "down", "down_proj");
            previous = prefix + "x";
            residual(prefix + "h", "down", previous, "ffn_residual");
        }
        mark_.layer.reset();
        norm(previous, "model.norm.weight", "final", "final_norm");
        linear("final", "lm_head.weight", "logits", "lm_head");
    }

private:
    const Tensor& tensor(std::string_view id) const { return layout_.tensor(id); }
    Size address(std::string_view id) const { return layout_.local(id).address; }

    // Each phase joins only the final batches of its participating nodes.
    // The node-local chain permits a single window to be used in either
    // direction. Slot numbers and generations persist over token boundaries.
    template<class Action> void phase(std::string_view stage, Size nodes, Action action) {
        std::vector<Size> released;
        for (node_ = 0; node_ < nodes; ++node_) {
            auto before = p_.batches.size();
            mark_ = {mark_.layer, std::string(stage), {}, {}, {}, 0};
            block_.reset();
            pending_ = barrier_;
            action();
            if (p_.batches.size() != before) released.push_back(pending_.at(0));
        }
        if (released.empty()) throw std::logic_error("empty phase");
        barrier_ = std::move(released);
    }

    void submit(bool fabric, std::vector<Instruction> records, std::string_view object = {}) {
        auto ep = static_cast<std::uint8_t>(node_ + (fabric ? 128 : 0));
        p_.batches.push_back({ep, std::move(records), pending_, block_});
        mark_.tensor = object;
        p_.marks.push_back(mark_);
        pending_ = {static_cast<Size>(p_.batches.size())};
    }
    void compute(std::vector<Instruction> program) {
        for (std::size_t i = 0; i < program.size(); i += hw_.records) {
            auto end = std::min(i + hw_.records, program.size());
            submit(false, std::vector<Instruction>(program.begin() + i, program.begin() + end));
        }
    }

    void transfer(const Tensor& object, SharedRegion r, std::string_view slot, bool write) {
        const auto local = layout_.local(slot);
        const auto& t = object.region;
        if (!r.size || r.address < t.address || r.size > t.size ||
            r.address - t.address > t.size - r.size || r.size > local.size ||
            r.size > hw_.storage.window_bytes || local.address % 32 || local.address >= dtcm ||
            (write && object.role != Role::cache && object.role != Role::scratch))
            throw std::invalid_argument("invalid DMA slice of " + object.name);
        auto& generation = p_.generations.at(node_);
        if (generation == UINT32_MAX) throw std::invalid_argument("window generation exhausted");
        ++generation;
        const Size lo = static_cast<Size>(r.address), hi = static_cast<Size>(r.address >> 32);
        if (!write) {
            submit(true, {{Op::prefetch, {node_, generation, lo, hi, r.size}}}, object.name);
            submit(false, {{Op::load, {local.address, node_, generation, r.size}}}, object.name);
        } else {
            submit(true, {{Op::reserve, {node_, generation, r.size}}}, object.name);
            submit(false, {{Op::store, {local.address, node_, generation, r.size}}}, object.name);
            submit(true, {{Op::flush, {node_, generation, lo, hi, r.size}}}, object.name);
        }
    }
    void read(std::string_view id, std::string_view slot) {
        const auto& t = tensor(id);
        transfer(t, t.region, slot, false);
    }
    void write(std::string_view id, std::string_view slot) {
        const auto& t = tensor(id);
        transfer(t, t.region, slot, true);
    }
    void scales(const Tensor& weights, Size row, Size n) {
        const auto& object = tensor(weights.name + ".scale");
        transfer(object, slice(object, row, n), "S", false);
    }

    void embedding() {
        phase("embedding", 1, [&] {
            const auto& t = tensor("model.embed_tokens.weight");
            mark_.first_row = p_.input_id;
            mark_.rows = 1;
            transfer(t, t.slice(p_.input_id, 1), "W", false);
            if (t.type == Type::i8) {
                scales(t, p_.input_id, 1);
                compute({{Op::dequantize, {address("X"), address("W"), address("S"),
                                           1, model_.hidden}, 2}});
                write("input", "X");
            } else write("input", "W");
        });
    }
    void norm(std::string_view x, std::string_view gain, std::string_view out,
              std::string_view stage) {
        phase(stage, 1, [&] {
            read(x, "X");
            read(gain, "G");
            compute({{Op::rmsnorm, {address("Y"), address("X"), address("G"),
                                    1, model_.hidden, bits(model_.epsilon)}, 1}});
            write(out, "Y");
        });
    }
    void residual(std::string_view x, std::string_view y, std::string_view out,
                  std::string_view stage) {
        phase(stage, 1, [&] {
            read(x, "X");
            read(y, "G");
            compute({{Op::add, {address("Y"), address("X"), address("G"), model_.hidden}, 1}});
            write(out, "Y");
        });
    }
    void product() {
        phase("swiglu", 1, [&] {
            read("gate", "X");
            read("up", "G");
            const auto n = model_.intermediate, x = address("X");
            compute({{Op::silu, {x, x, n}, 1}, {Op::mul, {x, x, address("G"), n}, 1}});
            write("product", "X");
        });
    }

    void linear(std::string_view input, std::string_view weights, std::string_view output,
                std::string_view stage) {
        const auto& w = tensor(weights);
        const auto& out = tensor(output);
        const auto k = w.columns, m = w.rows, nodes = layout_.options.nodes;
        if (tensor(input).region.size != k * 4 || out.region.size != m * 4)
            throw std::invalid_argument("wrong linear dimensions for " + w.name);
        auto tile = std::min({layout_.options.tile_rows, layout_.local("W").size / w.stride(),
                             hw_.storage.window_bytes / 4, layout_.local("Y").size / 4});
        if (model_.quantized()) tile = std::min(tile, layout_.local("S").size / 4);
        if (w.type == Type::i4) tile = std::min(tile, layout_.local("decoded").size / k);
        if (!tile) throw std::invalid_argument("no fitting row tile");
        phase(stage, nodes, [&] {
            const Size begin = node_ * m / nodes, end = (node_ + 1) * m / nodes;
            if (begin == end) return;
            // Each participant sees the entire reduction dimension. Dynamic
            // quantization uses the full activation before slicing outputs.
            read(input, "X");
            if (model_.quantized()) {
                compute({{Op::quantize, {address("codes"), address("X"), address("U"), 1, k}, 2}});
            }
            for (Size row = begin; row < end; row += tile) {
                const Size n = std::min(tile, end - row);
                block_ = (row - begin) / tile;
                mark_.first_row = row;
                mark_.rows = n;
                transfer(w, w.slice(row, n), "W", false);
                const auto y = address("Y");
                if (!model_.quantized()) {
                    compute({{Op::gemv, {y, address("W"), address("X"), n, k}, 1}});
                } else {
                    scales(w, row, n);
                    auto local_weights = address("W");
                    std::vector<Instruction> ops;
                    if (w.type == Type::i4) {
                        local_weights = address("decoded");
                        ops.push_back({Op::unpack4, {local_weights, address("W"), n, k}, 4});
                    }
                    ops.push_back({Op::gemv, {y, local_weights, address("codes"), n, k}, 2});
                    ops.push_back({Op::dequantize, {y, y, address("S"), 1, n, address("U")}, 3});
                    compute(std::move(ops));
                }
                transfer(out, slice(out, row, n), "Y", true);
            }
        });
    }

    void attention(Size layer, const std::string& prefix) {
        const auto& m = model_;
        const Size d = m.dim, group = m.group(), n = group * d;
        const auto q = address("Q"), k = address("K"), v = address("V"), p = address("P");
        const auto alpha = bits(1.0f / std::sqrt(static_cast<float>(d)));
        const Size participants = std::min(m.kv_heads, layout_.options.nodes);
        phase("rotate_kv", participants, [&] {
            read_position_table();
            for (Size head = node_; head < m.kv_heads; head += participants) {
                mark_.head = head;
                block_.reset();
                auto part = [&](std::string suffix, Size count, std::string_view slot, bool put) {
                    const auto& t = tensor(prefix + suffix);
                    transfer(t, slice(t, head * count, count), slot, put);
                };
                part("q", n, "Q", false);
                part("k_raw", d, "K", false);
                part("v", d, "V", false);
                compute({{Op::rope, {q, q, p, group, d, d}, 1},
                         {Op::rope, {k, k, p, 1, d, d}, 1}});
                part("q_rope", n, "Q", true);
                transfer(tensor("Kcache"), layout_.cache(true, layer, head, p_.position, 1), "K", true);
                transfer(tensor("Vcache"), layout_.cache(false, layer, head, p_.position, 1), "V", true);
            }
        });
        // All current K and V heads of the layer must be committed before
        // any participant may issue its first historical read.
        phase("attention", participants, [&] {
            for (Size head = node_; head < m.kv_heads; head += participants) {
                mark_.head = head;
                const auto& rotated = tensor(prefix + "q_rope");
                transfer(rotated, slice(rotated, head * n, n), "Q", false);
                auto state = [&](Size i) { return address("state") + i * (d + 2) * 4; };
                const Size length = p_.position + 1, block = layout_.options.block;
                for (Size first = 0; first < length; first += block) {
                    const auto count = std::min(block, length - first);
                    block_ = first / block;
                    mark_.first_row = first;
                    mark_.rows = count;
                    transfer(tensor("Kcache"), layout_.cache(true, layer, head, first, count), "K", false);
                    transfer(tensor("Vcache"), layout_.cache(false, layer, head, first, count), "V", false);
                    std::vector<Instruction> queries;
                    for (Size i = 0; i < group; ++i)
                        queries.push_back({Op::att_step, {state(i), q + i * d * 4, k, v, count, d, alpha},
                                           1, static_cast<std::uint8_t>(first ? 0 : 8)});
                    compute(std::move(queries));
                }
                block_.reset();
                mark_.first_row.reset();
                mark_.rows = 0;
                std::vector<Instruction> queries;
                for (Size i = 0; i < group; ++i)
                    queries.push_back({Op::att_end, {address("heads") + i * d * 4, state(i), d}, 1});
                compute(std::move(queries));
                const auto& out = tensor(prefix + "heads");
                transfer(out, slice(out, head * n, n), "heads", true);
            }
        });
    }
    void read_position_table() {
        const auto& rope = tensor("rope");
        transfer(rope, rope.slice(p_.position, 1), "P", false);
    }

    const Layout& layout_;
    const Model& model_;
    const Hardware& hw_;
    Program& p_;
    Mark mark_{};
    std::optional<Size> block_;
    Size node_ = 0;
    std::vector<Size> pending_, barrier_;
};
} // namespace

Program plan_step(const Layout& layout, const Hardware& hw, Size position, Size input_id,
                  std::span<const Size> generations) {
    if (input_id >= layout.model.vocabulary || position >= layout.model.capacity)
        throw std::invalid_argument("token ID or position out of range");
    if (generations.size() != layout.options.nodes || !hw.records || hw.records > max_records)
        throw std::invalid_argument("invalid plan counters");
    Program program;
    program.input_id = input_id;
    program.position = position;
    program.generations.assign(generations.begin(), generations.end());
    Builder(layout, hw, program).emit();
    return program;
}
} // namespace siant::llama
