#include "siant/experimental/qwen_execute.hpp"
#include "siant/dot.hpp"
#include "qwen_kernels.hpp"

#include <algorithm>
#include <bit>
#include <cmath>

namespace siant::qwen::bounded {
namespace {
constexpr auto read = Access::read, write = Access::write, update = Access::update;
constexpr Index stripe = 256;
constexpr auto eps = std::bit_cast<Index>(epsilon);
void require(bool valid, const char* why) {
    if (!valid) throw std::invalid_argument(why);
}
void verify(bool valid, const char* why) {
    if (!valid) throw std::logic_error(why);
}
Region first(Region r, Index size) { return part(r, 0, size); }

} // namespace

void Execution::capture(SharedRegion src, Output values) const {
    if (!diagnostics_) return;
    verify(values.size_bytes() == src.size, "verification layout");
    const auto raw = d_.observe(src);
    for (Index j = 0; j < values.size(); ++j) values[j] = read_f32(raw, j);
}

Execution::Execution(Device& d, const Model& m, const Local& local, bool diagnostics,
                     ProjectionPolicy policy)
    : d_(d), m_(m), w_(m.work), s_(local), diagnostics_(diagnostics), policy_(policy) {}

Region Execution::fetch(Region slot, SharedRegion src) {
    const auto target = first(slot, src.size);
    d_.load(target, src);
    return target;
}

void Execution::embed(Index token) {
    const auto& weight = m_.tied;
    const auto row = fetch(s_.weight, part(weight.rows, token * hidden, hidden));
    const auto scale = fetch(s_.scale, part(weight.factors, token * 4, 4));
    const auto output = first(s_.y, hidden * 4);
    d_.compute({Op::dequantize, {output.address, row.address, scale.address, 1, hidden}, 2});
    d_.store(w_.residual, output);
    embedding_bytes_ += hidden + 4;
}

float Execution::project(const Projection& weight, SharedRegion src, SharedRegion dst,
                         Projections& traffic) {
    const auto width = weight.width, height = weight.height;
    verify(width * 4 == src.size && height * 4 == dst.size, "projection boundary");
    const auto input = fetch(s_.x, src);
    d_.compute({Op::quantize, {s_.codes.address, input.address, s_.factor.address, 1, width}, 2});
    const auto step = width * weight.bits / 8;
    const auto height_limit = std::min(d_.limits().window_bytes / step, s_.scale.size / 4);
    verify(height_limit > 0, "projection row does not fit the transfer window");
    // The complete F32 activation is dead after QUANTIZE. In group mode
    // its AXI slot can hold row gains while DTCM keeps the codes and scale.
    // Use an integer number of the original weight tiles per group so
    // GEMV order, per-tile shapes, and arithmetic are unchanged.
    const bool grouped = policy_ == ProjectionPolicy::group;
    const auto gains_slot = grouped ? s_.x : s_.scale;
    const auto row_capacity = std::min(gains_slot.size, s_.y.size) / 4;
    const auto group_limit = grouped ? (row_capacity / height_limit) * height_limit : height_limit;
    verify(group_limit > 0, "output group exceeds AXI slots");
    for (Index start = 0; start < height; start += group_limit) {
        const auto rows = std::min(height - start, group_limit);
        const auto source_gains = part(weight.factors, 4 * start, 4 * rows);
        const auto gains = first(gains_slot, source_gains.size);
        if (grouped) d_.load(gains, source_gains);
        const auto output = first(s_.y, 4 * rows);
        for (Index offset = 0; offset < rows; offset += height_limit) {
            const auto n = std::min(rows - offset, height_limit);
            const auto codes = fetch(s_.weight, part(weight.rows, (start + offset) * step, n * step));
            if (!grouped) d_.load(gains, source_gains);
            auto matrix = codes;
            if (weight.bits == 4) {
                matrix = first(s_.expansion, n * width);
                d_.compute({Op::unpack4, {matrix.address, codes.address, n, width}, 4});
            }
            const auto y = part(output, 4 * offset, 4 * n);
            const auto scales = part(gains, 4 * offset, 4 * n);
            d_.compute({Op::gemv, {y.address, matrix.address, s_.codes.address, n, width}, 2});
            d_.compute({Op::dequantize, {y.address, y.address, scales.address, 1, n, s_.factor.address}, 3});
            traffic.record(n, width, weight.bits);
        }
        d_.store(part(dst, start * 4, rows * 4), output);
        ++groups_;
        max_rows_ = std::max(max_rows_, rows);
    }
    // Only the diagnostic record consumes this readback. Both scale
    // operands above live in device memory throughout the projection.
    return diagnostics_ ? read_f32(d_.observe(s_.factor), 0) : 0;
}

void Execution::center(Region gain) {
    d_.extension("unit_offset", {{gain, update}}, [](auto args) {
        for (auto& g : args[0]) g = 1 + g;
    });
}

void Execution::normalize(SharedRegion src, SharedRegion gain, SharedRegion dst) {
    const auto x = fetch(s_.x, src);
    const auto g = fetch(s_.weight, gain);
    center(g);
    const auto y = first(s_.y, dst.size);
    d_.compute({Op::rmsnorm, {y.address, x.address, g.address, 1, hidden, eps}, 1});
    d_.store(dst, y);
}

void Execution::add(SharedRegion a, SharedRegion b, SharedRegion dst) {
    const auto x = fetch(s_.x, a), y = fetch(s_.weight, b);
    const auto z = first(s_.y, dst.size);
    d_.compute({Op::add, {z.address, x.address, y.address, hidden}, 1});
    d_.store(dst, z);
}

void Execution::ffn(Index layer, LayerResult& result) {
    const auto& b = m_.blocks[layer];
    auto& mlp = account_[layer].mlp;
    add(w_.normalized, w_.residual, w_.skip);
    capture(w_.skip, result.residual);
    normalize(w_.skip, b.post_gain, w_.normalized);
    capture(w_.normalized, result.post_norm);
    result.scales[0] = project(b.gate, w_.normalized, w_.gate, mlp);
    result.scales[1] = project(b.up, w_.normalized, w_.up, mlp);
    const auto gate = fetch(s_.x, w_.gate), up = fetch(s_.weight, w_.up);
    d_.compute({Op::silu, {gate.address, gate.address, intermediate}, 1});
    d_.compute({Op::mul, {up.address, gate.address, up.address, intermediate}, 1});
    d_.store(w_.product, up);
    capture(w_.product, result.product);
    result.scales[2] = project(b.down, w_.product, w_.normalized, mlp);
    add(w_.normalized, w_.skip, w_.residual);
    capture(w_.residual, result.output);
}

void Execution::convolution(Index layer) {
    const auto& b = m_.blocks[layer];
    auto& traffic = account_[layer].state;
    const Index t = past_ % 2;
    // The DDR history is striped [channel_block, time, lane], so a
    // three-sample history stripe is always one contiguous transfer.
    for (Index i = 0; i < channels; i += stripe) {
        const auto x = fetch(s_.x, part(w_.mixed, i * 4, stripe * 4));
        const auto taps = fetch(s_.weight, part(b.taps, 4 * i * 4, 4 * stripe * 4));
        const auto prev = fetch(s_.expansion, part(b.history[t], 3 * i * 4, 3 * stripe * 4));
        const auto next = first(s_.y, prev.size);
        d_.extension("causal_conv4_silu", {{x, update}, {taps, read}, {prev, read}, {next, write}},
                     [](auto a) {
            using namespace kernel;
            checked(siant_qwen_conv4(out(a[0]), in(a[1]), in(a[2]), out(a[3])));
        });
        d_.store(part(b.history[1-t], 3 * i * 4, next.size), next);
        d_.store(part(w_.convolution, i * 4, x.size), x);
        traffic.history_read_bytes += prev.size;
        traffic.history_written_bytes += next.size;
    }
}

void Execution::linear(Index layer, LayerResult& result, Fault fault) {
    const auto& b = m_.blocks[layer];
    auto& r = result.attention;
    auto& usage = account_[layer];
    auto& traffic = usage.state;
    r.scales[0] = project(b.q, w_.normalized, w_.mixed, usage.attention);
    r.scales[1] = project(b.z, w_.normalized, w_.z, usage.attention);
    r.scales[2] = project(b.a, w_.normalized, w_.a, usage.attention);
    r.scales[3] = project(b.b, w_.normalized, w_.b, usage.attention);
    convolution(layer);
    if (fault.site == Fault::Site::history) throw Injected("after striped history writes");

    const auto a = fetch(s_.x, w_.a), beta = fetch(s_.y, w_.b);
    const auto bias = fetch(s_.weight, b.bias), log = fetch(s_.expansion, b.log_a);
    d_.extension("delta_coefficients", {{a, read}, {beta, read}, {bias, read}, {log, read},
                                        {s_.coefficients, write}}, [](auto args) {
        for (Index i = 0; i < linear_heads; ++i)
            kernel::checked(siant_qwen_coefficients(kernel::out(args[4].subspan(i * 2, 2)),
                        args[0][i], args[1][i], args[2][i], args[3][i]));
    });
    constexpr auto head_bytes = linear_width * 4;
    const auto gain = fetch(s_.aux, b.gain);
    const auto q = first(s_.vector, head_bytes);
    const auto k = part(s_.vector, head_bytes, head_bytes);
    const auto v = part(s_.vector, 2 * head_bytes, head_bytes);
    const auto y = part(s_.vector, 3 * head_bytes, head_bytes);
    const Index bank = past_ % 2, slab = m_.columns * head_bytes;
    Index number = 0;
    for (Index h = 0; h < linear_heads; ++h) {
        auto vector = [&](Region dest, Index group) {
            const auto offset = (group * linear_heads + h) * head_bytes;
            const auto stripe_input = fetch(s_.x, part(w_.convolution, offset, head_bytes));
            d_.compute({Op::copy, {dest.address, stripe_input.address, head_bytes}});
        };
        vector(q, 0);
        vector(k, 1);
        vector(v, 2);
        d_.extension("delta_unit", {{q, update}, {k, update}}, [](auto args) {
            l2(args[0], true);
            l2(args[1], false);
        });
        for (Index col = 0; col < linear_width; col += m_.columns) {
            // [head, column stripe, key, lane]. Only the inactive version
            // is writable. The two AXI buffers remain separate throughout.
            const auto offset = (h * linear_width + col) * head_bytes;
            const auto prior = fetch(s_.weight, part(b.states[bank], offset, slab));
            const auto next = first(s_.expansion, slab);
            d_.compute({Op::copy, {next.address, prior.address, slab}});
            const auto coeff = part(s_.coefficients, h * 8, 8);
            const auto vy = part(y, col * 4, m_.columns * 4);
            const auto vv = part(v, col * 4, m_.columns * 4);
            d_.extension("delta_tile", {{next, update}, {vy, write}, {q, read}, {k, read},
                                       {vv, read}, {coeff, read}}, [](auto args) {
                using namespace kernel;
                checked(siant_qwen_delta(out(args[0]), out(args[1]), in(args[2]), in(args[3]),
                                         in(args[4]), args[5][0], args[5][1]));
            });
            d_.store(part(b.states[1-bank], offset, slab), next);
            traffic.state_read_bytes += slab;
            traffic.state_written_bytes += slab;
            ++traffic.tiles;
            if (++number == fault.tile) throw Injected("after pending state FLUSH");
        }
        const auto z = fetch(s_.x, part(w_.z, h * head_bytes, head_bytes));
        d_.compute({Op::rmsnorm, {y.address, y.address, gain.address, 1, linear_width, eps}, 1});
        d_.compute({Op::silu, {z.address, z.address, linear_width}, 1});
        d_.compute({Op::mul, {z.address, z.address, y.address, linear_width}, 1});
        d_.store(part(w_.heads, h * head_bytes, head_bytes), z);
    }
    capture(w_.heads, r.heads);
    r.scales[4] = project(b.output, w_.heads, w_.normalized, usage.attention);
}

SharedRegion Execution::kv(SharedRegion bank, Index group, Index pos, Index length) const {
    verify(group < kv_heads && pos < m_.limits.context && length <= m_.limits.context - pos,
           "invalid KV span");
    return part(bank, (group * m_.limits.context + pos) * full_width * 4, length * full_width * 4);
}

void Execution::full(Index layer, LayerResult& result) {
    const auto& b = m_.blocks[layer];
    auto& r = result.attention;
    auto& usage = account_[layer];
    auto& traffic = usage.state;
    r.scales[0] = project(b.q, w_.normalized, w_.query_gate, usage.attention);
    r.scales[1] = project(b.k, w_.normalized, part(w_.kv, 0, 4 * kv_width), usage.attention);
    r.scales[2] = project(b.v, w_.normalized, part(w_.kv, 4 * kv_width, 4 * kv_width), usage.attention);
    constexpr auto bytes = full_width * 4;
    const auto table = fetch(s_.aux, part(m_.rotary, past_ * 64 * 4, 64 * 4));
    const auto pair = fetch(s_.x, w_.kv);
    const auto key_gain = fetch(s_.weight, b.key_gain);
    center(key_gain);
    d_.compute({Op::rmsnorm, {pair.address, pair.address, key_gain.address, kv_heads, full_width, eps}, 1});
    d_.compute({Op::rope, {pair.address, pair.address, table.address, kv_heads, full_width, 64}, 1});
    for (Index g = 0; g < kv_heads; ++g) {
        d_.store(kv(b.keys, g, past_, 1), part(pair, g * bytes, bytes));
        d_.store(kv(b.values, g, past_, 1), part(pair, (kv_heads + g) * bytes, bytes));
        traffic.kv_written_bytes += 2 * bytes;
    }
    const auto query_gain = fetch(s_.expansion, b.query_gain);
    center(query_gain);
    const auto n = past_ + 1;
    const auto block_size = d_.limits().window_bytes / bytes;
    const auto y = first(s_.y, bytes);
    for (Index h = 0; h < full_heads; ++h) {
        const auto qg = fetch(s_.x, part(w_.query_gate, h * 2 * bytes, 2 * bytes));
        const auto q = first(qg, bytes), gate = part(qg, bytes, bytes);
        const Index group = h / (full_heads / kv_heads);
        d_.compute({Op::rmsnorm, {q.address, q.address, query_gain.address, 1, full_width, eps}, 1});
        d_.compute({Op::rope, {q.address, q.address, table.address, 1, full_width, 64}, 1});
        const auto scores = first(s_.scores, 4 * n);
        for (Index start = 0; start < n; start += block_size) {
            const auto count = std::min(n - start, block_size);
            const auto keys = fetch(s_.weight, kv(b.keys, group, start, count));
            traffic.kv_read_bytes += keys.size;
            d_.compute({Op::gemv, {scores.address + 4 * start, keys.address,
                                   q.address, count, full_width}, 1});
        }
        const auto scale = std::bit_cast<Index>(1.0f / std::sqrt(static_cast<float>(full_width)));
        d_.compute({Op::scale, {scores.address, scores.address, n, scale}, 1});
        d_.compute({Op::softmax, {scores.address, scores.address, 1, n, n}, 1});
        for (Index start = 0; start < n; start += block_size) {
            const auto count = std::min(n - start, block_size);
            const auto values = fetch(s_.weight, kv(b.values, group, start, count));
            traffic.kv_read_bytes += values.size;
            // Each one-column GEMV multiplies a V vector by its local
            // probability and accumulates in strict historical order.
            for (Index j = 0; j < count; ++j) {
                const auto p = start + j;
                d_.compute({Op::gemv, {y.address, values.address + j * bytes,
                                       scores.address + 4 * p, full_width, 1},
                            1, static_cast<std::uint8_t>(p != 0)});
            }
        }
        d_.extension("sigmoid_gate", {{y, update}, {gate, read}}, [](auto args) {
            kernel::gate(args[0], args[1], true);
        });
        d_.store(part(w_.heads, h * bytes, bytes), y);
    }
    capture(w_.heads, r.heads);
    r.scales[3] = project(b.output, w_.heads, w_.normalized, usage.attention);
}

siant::Bytes Execution::snapshot() const {
    siant::Bytes saved;
    auto append = [&](SharedRegion object) {
        const auto bytes = d_.observe(object);
        saved.insert(saved.end(), bytes.begin(), bytes.end());
    };
    for (const auto& b : m_.blocks) {
        if (b.linear) {
            append(b.states[past_ % 2]);
            append(b.history[past_ % 2]);
        } else if (past_) {
            for (Index group = 0; group < kv_heads; ++group) {
                append(kv(b.keys, group, 0, past_));
                append(kv(b.values, group, 0, past_));
            }
        }
    }
    return saved;
}

void Execution::rollback() {
    // Physical FLUSH already made the candidate visible to this command
    // stream. The published selector and logical KV length still point
    // to the previous state. Revoke every tentative range before reuse.
    for (const auto& b : m_.blocks) {
        if (b.linear) {
            d_.discard(b.states[1 - past_ % 2]);
            d_.discard(b.history[1 - past_ % 2]);
        } else {
            for (Index group = 0; group < kv_heads; ++group) {
                d_.discard(kv(b.keys, group, past_, 1));
                d_.discard(kv(b.values, group, past_, 1));
            }
        }
    }
    for (const auto& object : m_.layout.entries())
        if (object.writable && object.range.address >= w_.residual.address)
            d_.discard(object.range);
}

void Execution::check_ready() const {
    verify(d_.drained() && d_.visible(w_.logits), "unpublished logits or pending transfer");
    for (const auto& b : m_.blocks) {
        if (b.linear) {
            verify(d_.visible(b.states[1 - past_ % 2]) && d_.visible(b.history[1 - past_ % 2]),
                   "partial recurrent candidate");
        } else {
            for (Index g = 0; g < kv_heads; ++g)
                verify(d_.visible(kv(b.keys, g, past_, 1)) && d_.visible(kv(b.values, g, past_, 1)),
                       "partial KV candidate");
        }
    }
}

Capture Execution::step(Index token, Index interrupt_layer, Fault fault) {
    require(token < vocabulary && past_ < m_.limits.context, "input or context overflow");
    require(interrupt_layer <= layers, "invalid layer interruption");
    if (fault.site == Fault::Site::history || fault.site == Fault::Site::tile)
        require(interrupt_layer < layers && m_.blocks[interrupt_layer].linear,
                "state interruptions require a linear layer");
    if (fault.site == Fault::Site::tile)
        require(fault.tile && fault.tile <= projected / m_.columns, "tile interruption out of range");
    else require(!fault.tile, "unexpected tile index");
    Index started = 0;
    Capture result;
    result.blocks.resize(layers);
    if (diagnostics_) {
        result.embedding.resize(hidden);
        result.normalized.resize(hidden);
        result.logits.resize(vocabulary);
    }
    d_.position(Phase::begin, past_, ++attempts_);
    try {
        // Invalidate the previous contents of the inactive bank and scratch.
        // Stale values from two positions ago cannot satisfy a new read.
        rollback();
        embed(token);
        capture(w_.residual, result.embedding);
        for (Index l = 0; l < layers; ++l) {
            ++started;
            const auto& b = m_.blocks[l];
            auto& block = result.blocks[l];
            normalize(w_.residual, b.input_gain, w_.normalized);
            capture(w_.normalized, block.hidden_states);
            if (b.linear) linear(l, block, l == interrupt_layer ? fault : Fault{});
            else full(l, block);
            capture(w_.normalized, block.attention.output);
            ffn(l, block);
            if (l == interrupt_layer && fault.site == Fault::Site::commit)
                throw Injected("after a pending layer");
        }
        ++started;
        normalize(w_.residual, m_.final_gain, w_.normalized);
        capture(w_.normalized, result.normalized);
        result.head_scale = project(m_.tied, w_.normalized, w_.logits, account_[layers].attention);
        capture(w_.logits, result.logits);
        check_ready();
        if (interrupt_layer == layers && fault.site == Fault::Site::commit)
            throw Injected("after final output FLUSH");
        d_.position(Phase::commit, past_, attempts_);
    } catch (...) {
        for (Index l = 0; l < started; ++l) ++account_[l].aborts;
        if (d_.drained()) {
            rollback();
            d_.position(Phase::discard, past_, attempts_);
        }
        throw;
    }
    // One pointer-sized counter controls both versions in every layer
    // and the logical end of the KV prefix. No throwing work follows.
    ++past_;
    return result;
}
} // namespace siant::qwen::bounded
