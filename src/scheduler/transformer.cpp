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
            const auto qkv = normalized(previous, prefix + "input_layernorm.weight", "input_norm");
            const auto att = prefix + "self_attn.";
            if (layout_.options.paired()) paired_projections(qkv, prefix, true);
            else {
                linear(qkv, att + "q_proj.weight", prefix + "q", "q_proj");
                linear(qkv, att + "k_proj.weight", prefix + "k_raw", "k_proj");
                linear(qkv, att + "v_proj.weight", prefix + "v", "v_proj");
            }
            attention(layer, prefix);
            linear(prefix + "heads", att + "o_proj.weight", "o", "o_proj");
            residual(previous, "o", prefix + "h", "attention_residual");
            const auto ffn = normalized(prefix + "h", prefix + "post_attention_layernorm.weight", "post_norm");
            const auto mlp = prefix + "mlp.";
            if (layout_.options.paired()) paired_projections(ffn, prefix, false);
            else {
                linear(ffn, mlp + "gate_proj.weight", "gate", "gate_proj");
                linear(ffn, mlp + "up_proj.weight", "up", "up_proj");
            }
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
    // Serial experiments additionally chain participating nodes in order.
    // Window assignments and generations persist over token boundaries.
    template<class Action> void phase(std::string_view stage, Size nodes, Action action, Size first = 0) {
        std::vector<Size> released;
        for (Size rank = 0; rank < nodes; ++rank) {
            node_ = first + rank;
            auto before = p_.batches.size();
            mark_ = {mark_.layer, std::string(stage), {}, {}, {}, 0};
            block_.reset();
            if (layout_.options.strategy == Strategy::serial && !released.empty())
                pending_ = {released.back()};
            else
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

    Instruction prepare(const Tensor& object, SharedRegion r, std::string_view slot, bool write,
                        Size bank = 0) {
        const auto local = layout_.local(slot);
        const auto& t = object.region;
        if (!r.size || r.address < t.address || r.size > t.size ||
            r.address - t.address > t.size - r.size || r.size > local.size ||
            r.size > hw_.storage.window_bytes || local.address % 32 || local.address >= dtcm ||
            (write && object.role != Role::cache && object.role != Role::scratch))
            throw std::invalid_argument("invalid DMA slice of " + object.name);
        const auto window = node_ + bank * layout_.options.nodes;
        auto& generation = p_.generations.at(window);
        if (generation == UINT32_MAX) throw std::invalid_argument("window generation exhausted");
        ++generation;
        const Size lo = static_cast<Size>(r.address), hi = static_cast<Size>(r.address >> 32);
        if (write)
            submit(true, {{Op::reserve, {window, generation, r.size}}}, object.name);
        else
            submit(true, {{Op::prefetch, {window, generation, lo, hi, r.size}}}, object.name);
        return {write ? Op::store : Op::load, {local.address, window, generation, r.size}};
    }
    void flush(const Tensor& t, SharedRegion r, const Instruction& store) {
        submit(true, {{Op::flush, {store.a[1], store.a[2], static_cast<Size>(r.address),
                                   static_cast<Size>(r.address >> 32), r.size}}}, t.name);
    }
    void transfer(const Tensor& object, SharedRegion r, std::string_view slot, bool write) {
        const auto dma = prepare(object, r, slot, write);
        submit(false, {dma}, object.name);
        if (write) flush(object, r, dma);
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

    // A unary operation uses one input and one reserved output window.
    // With two inputs, release both source windows before RESERVE. This
    // never aliases a ticket within the frame, even for in-place kernels.
    void paired_vector(std::string_view x, const Tensor* second, std::string_view source,
                       std::vector<Instruction> ops, std::string_view dest, std::string_view out) {
        const auto& input = tensor(x);
        const auto& output = tensor(out);
        const auto first = prepare(input, input.region, "X", false);
        if (second) {
            const auto other = prepare(*second, second->region, source, false, 1);
            submit(false, {first, other});
        } else {
            ops.insert(ops.begin(), first);
        }
        const auto store = prepare(output, output.region, dest, true, second ? 0 : 1);
        ops.push_back(store);
        submit(false, std::move(ops), out);
        flush(output, output.region, store);
    }

    void embedding() {
        phase("embedding", 1, [&] {
            const auto& t = tensor("model.embed_tokens.weight");
            mark_.first_row = p_.input_id;
            mark_.rows = 1;
            if (layout_.options.paired()) {
                const auto& out = tensor("input");
                const auto row = prepare(t, t.slice(p_.input_id, 1), "W", false);
                const bool quant = t.type == Type::i8;
                Records ops;
                if (quant) {
                    const auto& s = tensor(t.name + ".scale");
                    const auto scale = prepare(s, slice(s, p_.input_id, 1), "S", false, 1);
                    submit(false, {row, scale}, t.name);
                    ops.push_back({Op::dequantize, {address("X"), address("W"), address("S"),
                                                   1, model_.hidden}, 2});
                } else ops.push_back(row);
                auto store = prepare(out, out.region, quant ? "X" : "W", true, quant ? 0 : 1);
                ops.push_back(store);
                submit(false, std::move(ops), out.name);
                flush(out, out.region, store);
                return;
            }
            transfer(t, t.slice(p_.input_id, 1), "W", false);
            if (t.type == Type::i8) {
                scales(t, p_.input_id, 1);
                compute({{Op::dequantize, {address("X"), address("W"), address("S"),
                                           1, model_.hidden}, 2}});
                write("input", "X");
            } else write("input", "W");
        });
    }
    std::string normalized(std::string_view x, std::string_view gain, std::string_view stage) {
        const auto owner = layout_.norm_owner(tensor(gain));
        const auto output = owner ? "u." + std::to_string(owner) : "u";
        norm(x, gain, output, stage);
        return output;
    }
    void norm(std::string_view x, std::string_view gain, std::string_view out,
              std::string_view stage) {
        const auto& weight = tensor(gain);
        const auto slot = layout_.norm_slot(weight);
        phase(stage, 1, [&] {
            // Only an already committed first position permits reuse. A
            // failed session cannot resume, and RESET clears local validity.
            const bool load = !p_.position || layout_.options.norms != NormPolicy::resident;
            const Instruction rms{Op::rmsnorm, {address("Y"), address("X"), address(slot),
                                               1, model_.hidden, bits(model_.epsilon)}, 1};
            if (layout_.options.paired())
                return paired_vector(x, load ? &weight : nullptr, slot, {rms}, "Y", out);
            read(x, "X");
            if (load) read(gain, slot);
            compute({rms});
            write(out, "Y");
        }, layout_.norm_owner(weight));
    }
    void residual(std::string_view x, std::string_view y, std::string_view out,
                  std::string_view stage) {
        phase(stage, 1, [&] {
            const Instruction add{Op::add, {address("Y"), address("X"), address("G"), model_.hidden}, 1};
            if (layout_.options.paired()) return paired_vector(x, &tensor(y), "G", {add}, "Y", out);
            read(x, "X");
            read(y, "G");
            compute({add});
            write(out, "Y");
        });
    }
    void product() {
        phase("swiglu", 1, [&] {
            const auto n = model_.intermediate, x = address("X");
            Records ops{{Op::silu, {x, x, n}, 1}, {Op::mul, {x, x, address("G"), n}, 1}};
            if (layout_.options.paired())
                return paired_vector("gate", &tensor("up"), "G", std::move(ops), "X", "product");
            read("gate", "X");
            read("up", "G");
            compute(std::move(ops));
            write("product", "X");
        });
    }

    using Records = std::vector<Instruction>;

    Instruction quantize(Size k) const {
        return {Op::quantize, {address("codes"), address("X"), address("U"), 1, k}, 2};
    }

    Records multiply(const Tensor& w, std::string_view slot, Size n, Size offset) const {
        const Size k = w.columns, y = address("Y") + 4 * offset;
        auto weights = address(slot);
        if (!model_.quantized())
            return {{Op::gemv, {y, weights, address("X"), n, k}, 1}};
        Records ops;
        if (w.type == Type::i4) {
            ops.push_back({Op::unpack4, {address("decoded"), weights, n, k}, 4});
            weights = address("decoded");
        }
        ops.push_back({Op::gemv, {y, weights, address("codes"), n, k}, 2});
        ops.push_back({Op::dequantize, {y, y, address("S") + 4 * offset, 1, n, address("U")}, 3});
        return ops;
    }

    void mark_rows(Size first, Size count, Size block) {
        mark_.first_row = first;
        mark_.rows = count;
        block_ = block;
    }

    // An asynchronous event belongs to one MCU request. The matching WAIT
    // is always in that request, even if the DMA finished during the GEMV.
    void group(Records before, Instruction load, const Records& independent, const Tensor& w) {
        const bool overlap = (layout_.options.strategy == Strategy::pipeline ||
                              layout_.options.paired()) && !independent.empty();
        if (overlap) {
            load.op = Op::load_async;
            load.a[4] = 1;
        }
        before.push_back(load);
        before.insert(before.end(), independent.begin(), independent.end());
        if (overlap) before.push_back({Op::wait, {1}});
        submit(false, std::move(before), w.name);
    }

    // Scale and output slices stay in real AXI allocations. A chunk can
    // cover several weight tiles, but one STORE must still fit a window.
    // W and W_next alternate. The compressed W4 path reuses a single DTCM
    // decode buffer only after the previous GEMV has consumed it.
    void grouped_linear(const Tensor& input, const Tensor& w, const Tensor& out,
                        Size begin, Size end, Size tile) {
        const auto capacity = std::min(hw_.storage.window_bytes, layout_.local("Y").size) / 4;
        const bool two = layout_.options.windows_per_node == 2;
        const bool quant = model_.quantized();
        Size block = 0;
        for (Size base = begin; base < end; base += capacity) {
            const auto limit = std::min(end, base + capacity);
            const auto count = limit - base;
            Records before, independent;
            mark_rows(base, count, block);
            if (base == begin) {
                if (two) before.push_back(prepare(input, input.region, "X", false));
                else read(input.name, "X");
                if (quant) independent.push_back(quantize(w.columns));
            } else if (quant) {
                const auto& s = tensor(w.name + ".scale");
                if (two) before.push_back(prepare(s, slice(s, base, count), "S", false));
                else scales(w, base, count);
            }
            const Size first = std::min(tile, count);
            mark_rows(base, first, block);
            const auto load = prepare(w, w.slice(base, first), "W", false, before.empty() ? 0 : 1);
            group(std::move(before), load, independent, w);
            if (base == begin && quant) {
                mark_rows(base, count, block);
                scales(w, base, count);
            }

            std::string_view active = "W", spare = "W_next";
            for (Size row = base; row < limit; row += tile, ++block) {
                const Size n = std::min(tile, limit - row), next = row + n;
                auto ops = multiply(w, active, n, row - base);
                if (next != limit) {
                    const auto rows = std::min(tile, limit - next);
                    mark_rows(next, rows, block + 1);
                    auto following = prepare(w, w.slice(next, rows), spare, false);
                    mark_rows(row, n, block);
                    group({}, following, ops, w);
                    std::swap(active, spare);
                } else {
                    const auto region = slice(out, base, count);
                    mark_rows(base, count, block);
                    auto store = prepare(out, region, "Y", true);
                    ops.push_back(store);
                    mark_rows(row, n, block);
                    submit(false, std::move(ops), out.name);
                    mark_rows(base, count, block);
                    flush(out, region, store);
                }
            }
        }
    }

    Size tile_rows(const Tensor& w) const {
        auto tile = std::min({layout_.options.tile_rows, layout_.local("W").size / w.stride(),
                             hw_.storage.window_bytes / 4, layout_.local("Y").size / 4});
        if (model_.quantized()) tile = std::min(tile, layout_.local("S").size / 4);
        if (w.type == Type::i4) tile = std::min(tile, layout_.local("decoded").size / w.columns);
        if (!tile) throw std::invalid_argument("no fitting row tile");
        return tile;
    }

    // One node can process two consecutive tiles in a single MCU frame.
    // Each async LOAD has its own prepared window and a WAIT before either
    // the slot or the previous local tile buffer can be reused.
    void paired_slice(const Tensor& input, const Tensor& w, const Tensor& out,
                      std::string_view stage, Size rank, Size ranks, bool input_ready) {
        const auto k = w.columns, m = w.rows;
        const Size begin = rank * m / ranks, end = (rank + 1) * m / ranks;
        if (input.region.size != k * 4 || out.region.size != m * 4 || begin >= end)
            throw std::invalid_argument("invalid paired linear dimensions");
        mark_ = {mark_.layer, std::string(stage), {}, {}, {}, 0};
        const auto tile = tile_rows(w);
        const auto capacity = std::min(hw_.storage.window_bytes, layout_.local("Y").size) / 4;
        const bool quant = model_.quantized();
        Size block = 0;
        for (Size base = begin; base < end; base += capacity) {
            const auto limit = std::min(end, base + capacity), count = limit - base;
            const auto first = std::min(tile, count);
            const bool load_input = !input_ready && base == begin;
            auto load_scale = [&](Size bank) {
                const auto& scale = tensor(w.name + ".scale");
                mark_rows(base, count, block);
                return prepare(scale, slice(scale, base, count), "S", false, bank);
            };
            Records initial;
            if (load_input) {
                mark_rows(base, count, block);
                initial.push_back(prepare(input, input.region, "X", false));
            } else if (quant) initial.push_back(load_scale(0));

            mark_rows(base, first, block);
            std::string_view active = "W", spare = "W_next";
            auto weight = prepare(w, w.slice(base, first), active, false, initial.empty() ? 0 : 1);
            Records independent;
            if (load_input && quant) independent.push_back(quantize(k));
            group(std::move(initial), weight, independent, w);

            const auto dest = slice(out, base, count);
            for (Size row = base; row < limit; ) {
                const auto start = row, first_block = block;
                Records ops;
                Size bank = 0;
                // X and W consumed both initial windows. Load this chunk's
                // scales once into their full AXI allocation before use.
                if (row == base && load_input && quant) ops.push_back(load_scale(bank++));
                std::optional<Instruction> store;
                for (; bank < 2 && row < limit; ++bank, ++block) {
                    const auto n = std::min(tile, limit - row), next = row + n;
                    const auto work = multiply(w, active, n, row - base);
                    if (next < limit) {
                        const auto rows = std::min(tile, limit - next);
                        mark_rows(next, rows, block + 1);
                        auto load = prepare(w, w.slice(next, rows), spare, false, bank);
                        load.op = Op::load_async;
                        load.a[4] = 1;
                        ops.push_back(load);
                        ops.insert(ops.end(), work.begin(), work.end());
                        ops.push_back({Op::wait, {1}});
                        std::swap(active, spare);
                    } else {
                        mark_rows(base, count, block);
                        store = prepare(out, dest, "Y", true, bank);
                        ops.insert(ops.end(), work.begin(), work.end());
                        ops.push_back(*store);
                    }
                    row = next;
                }
                mark_rows(start, row - start, first_block);
                submit(false, std::move(ops), store ? out.name : w.name);
                if (store) {
                    mark_rows(base, count, block - 1);
                    flush(out, dest, *store);
                }
            }
        }
    }

    // A paired phase has disjoint output owners. The Q projection and its
    // immediately following K or V projection consume exactly the same input
    // object. Only W, W_next, S, Y and optional decoded are written between
    // them. No other phase may assume X, codes or U are still valid.
    void paired_projections(std::string_view source, const std::string& prefix, bool qkv) {
        const auto& input = tensor(source);
        const auto nodes = layout_.options.nodes, half = nodes / 2;
        phase(qkv ? "q_proj" : "gate_proj", nodes, [&] {
            const bool second = node_ >= half;
            if (qkv) {
                const auto att = prefix + "self_attn.";
                paired_slice(input, tensor(att + "q_proj.weight"), tensor(prefix + "q"),
                             "q_proj", node_, nodes, false);
                const std::string stage = second ? "v_proj" : "k_proj";
                paired_slice(input, tensor(att + stage + ".weight"),
                             tensor(prefix + (second ? "v" : "k_raw")), stage,
                             node_ % half, half, true);
            } else {
                const std::string stage = second ? "up_proj" : "gate_proj";
                paired_slice(input, tensor(prefix + "mlp." + stage + ".weight"),
                             tensor(second ? "up" : "gate"), stage, node_ % half, half, false);
            }
        });
    }

    void linear(std::string_view input, std::string_view weights, std::string_view output,
                std::string_view stage) {
        const auto& w = tensor(weights);
        const auto& out = tensor(output);
        const auto k = w.columns, m = w.rows, nodes = layout_.options.nodes;
        if (tensor(input).region.size != k * 4 || out.region.size != m * 4)
            throw std::invalid_argument("wrong linear dimensions for " + w.name);
        const auto tile = tile_rows(w);
        if (layout_.options.paired()) {
            phase(stage, nodes, [&] {
                paired_slice(tensor(input), w, out, stage, node_, nodes, false);
            });
            return;
        }
        phase(stage, nodes, [&] {
            const Size begin = node_ * m / nodes, end = (node_ + 1) * m / nodes;
            if (begin == end) return;
            // Each participant sees the entire reduction dimension. Dynamic
            // quantization uses the full activation before slicing outputs.
            if (layout_.options.grouped()) {
                grouped_linear(tensor(input), w, out, begin, end, tile);
                return;
            }
            read(input, "X");
            if (model_.quantized()) compute({quantize(k)});
            for (Size row = begin; row < end; row += tile) {
                const Size n = std::min(tile, end - row);
                mark_rows(row, n, (row - begin) / tile);
                transfer(w, w.slice(row, n), "W", false);
                if (model_.quantized()) scales(w, row, n);
                compute(multiply(w, "W", n, 0));
                transfer(out, slice(out, row, n), "Y", true);
            }
        });
    }

    void paired_rotate(const std::string& prefix, Size layer, Size head, Size n) {
        const auto d = model_.dim, group = model_.group();
        const auto q = address("Q"), k = address("K"), p = address("P");
        const auto& raw_q = tensor(prefix + "q");
        const auto& raw_k = tensor(prefix + "k_raw");
        const auto& raw_v = tensor(prefix + "v");
        const auto& adjusted = tensor(prefix + "q_rope");
        const auto query = prepare(raw_q, slice(raw_q, head * n, n), "Q", false);
        const auto key = prepare(raw_k, slice(raw_k, head * d, d), "K", false, 1);
        submit(false, {query, key, {Op::rope, {q, q, p, group, d, d}, 1},
                                  {Op::rope, {k, k, p, 1, d, d}, 1}});
        const auto range = slice(adjusted, head * n, n);
        const auto value = prepare(raw_v, slice(raw_v, head * d, d), "V", false);
        const auto publish_q = prepare(adjusted, range, "Q", true, 1);
        submit(false, {value, publish_q}, adjusted.name);
        flush(adjusted, range, publish_q);

        const auto key_row = layout_.cache(true, layer, head, p_.position, 1);
        const auto val_row = layout_.cache(false, layer, head, p_.position, 1);
        const auto& keys = tensor("Kcache");
        const auto& values = tensor("Vcache");
        const auto publish_k = prepare(keys, key_row, "K", true);
        const auto publish_v = prepare(values, val_row, "V", true, 1);
        submit(false, {publish_k, publish_v});
        flush(keys, key_row, publish_k);
        flush(values, val_row, publish_v);
    }

    void attention(Size layer, const std::string& prefix) {
        const auto& m = model_;
        const Size d = m.dim, group = m.group(), n = group * d;
        const auto q = address("Q"), k = address("K"), v = address("V"), p = address("P");
        const auto alpha = bits(1.0f / std::sqrt(static_cast<float>(d)));
        const Size participants = std::min(m.kv_heads, layout_.options.nodes);
        const bool paired = layout_.options.paired();
        phase("rotate_kv", participants, [&] {
            // The dedicated P allocation is never overwritten by a projection.
            // Every participant reloads it when a new position starts.
            if (!paired || !layer) read_position_table();
            for (Size head = node_; head < m.kv_heads; head += participants) {
                mark_.head = head;
                block_.reset();
                if (paired) {
                    paired_rotate(prefix, layer, head, n);
                    continue;
                }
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
                // If this node has one KV head, Q still owns exactly the
                // slice rotated above. Multi-head nodes have overwritten Q.
                if (!paired || node_ + participants < m.kv_heads)
                    transfer(rotated, slice(rotated, head * n, n), "Q", false);
                auto state = [&](Size i) { return address("state") + i * (d + 2) * 4; };
                const Size length = p_.position + 1, block = layout_.options.block;
                for (Size first = 0; first < length; first += block) {
                    const auto count = std::min(block, length - first);
                    block_ = first / block;
                    mark_.first_row = first;
                    mark_.rows = count;
                    Records queries;
                    const auto keys = layout_.cache(true, layer, head, first, count);
                    const auto vals = layout_.cache(false, layer, head, first, count);
                    if (paired) {
                        queries.push_back(prepare(tensor("Kcache"), keys, "K", false));
                        queries.push_back(prepare(tensor("Vcache"), vals, "V", false, 1));
                    } else {
                        transfer(tensor("Kcache"), keys, "K", false);
                        transfer(tensor("Vcache"), vals, "V", false);
                    }
                    for (Size i = 0; i < group; ++i)
                        queries.push_back({Op::att_step, {state(i), q + i * d * 4, k, v, count, d, alpha},
                                           1, static_cast<std::uint8_t>(first ? 0 : 8)});
                    if (paired && first + count == length)
                        for (Size i = 0; i < group; ++i)
                            queries.push_back({Op::att_end, {address("heads") + i * d * 4, state(i), d}, 1});
                    compute(std::move(queries));
                }
                block_.reset();
                mark_.first_row.reset();
                mark_.rows = 0;
                if (!paired) {
                    Records queries;
                    for (Size i = 0; i < group; ++i)
                        queries.push_back({Op::att_end, {address("heads") + i * d * 4, state(i), d}, 1});
                    compute(std::move(queries));
                }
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
    if (generations.size() != layout.options.windows() || !hw.records || hw.records > max_records)
        throw std::invalid_argument("invalid plan counters");
    Program program;
    program.input_id = input_id;
    program.position = position;
    program.generations.assign(generations.begin(), generations.end());
    Builder(layout, hw, program).emit();
    return program;
}
} // namespace siant::llama
