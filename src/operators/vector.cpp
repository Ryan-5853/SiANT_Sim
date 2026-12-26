#include "siant/kernel.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <bit>
#include <cmath>
#include <stdexcept>

namespace siant {
namespace {
using U = std::uint32_t;

// Dispatch owns all input and output ranges for the synchronous instruction.
// A numeric fault invalidates every output, including a partially updated
// in-place input. These helpers operate on checked local views only.
class Scalar {
public:
    Scalar(const Kernel& k, Memory& memory)
        : k_(k), mem_(memory), a_(k.inst.a), dest_(a_[0]) {}

    Check pointwise() {
        const auto op = k_.inst.op;
        const auto x = input(1), y = k_.reads_arg(2) ? input(2) : View{};
        for (U i = 0; i < k_.operands[0].size / 4; ++i) {
            if (k_.inst.fmt == 3) {
                const auto v = std::int64_t{read_i32(x, i)} + read_i32(y, i);
                if (v < INT32_MIN || v > INT32_MAX) return bad(i);
                store(dest_ + 4 * i, i32_bytes(static_cast<std::int32_t>(v)));
                continue;
            }
            const float u = read_f32(x, i);
            if (!std::isfinite(u)) return bad(i);
            float value;
            if (op == Op::silu) {
                const float e = std::exp(-std::abs(u));
                const float sigmoid = (u >= 0 ? 1.0f : e) / (1.0f + e);
                value = u * sigmoid;
            } else if (op == Op::scale) {
                value = u * std::bit_cast<float>(a_[3]);
            } else {
                const float v = read_f32(y, i);
                if (!std::isfinite(v)) return bad(i);
                value = op == Op::add ? u + v : u * v;
            }
            if (!std::isfinite(value)) return bad(i);
            put(i, value);
        }
        return {};
    }

    Check norm() {
        const auto x = input(1), g = input(2);
        const auto rows = a_[3], cols = a_[4];
        const float eps = std::bit_cast<float>(a_[5]);
        for (U row = 0; row < rows; ++row) {
            const auto base = row * cols;
            float sum = 0;
            for (U j = 0; j < cols; ++j) {
                const float u = read_f32(x, base + j);
                sum += u * u;
                if (!std::isfinite(sum)) return bad(base + j);
            }
            const float variance = sum / static_cast<float>(cols) + eps;
            if (!std::isfinite(variance)) return bad(base);
            const float inv = 1.0f / std::sqrt(variance);
            for (U j = 0; j < cols; ++j) {
                const auto i = base + j;
                const float gain = read_f32(g, j);
                if (!std::isfinite(gain)) return bad(j);
                const float v = (read_f32(x, i) * inv) * gain;
                if (!std::isfinite(v)) return bad(i);
                put(i, v);
            }
        }
        return {};
    }

    Check softmax() {
        const auto rows = a_[2], cols = a_[3], valid = a_[4];
        if (!valid) return mem_.fill(k_.operands[0], 0);
        for (U row = 0; row < rows; ++row) {
            const auto base = row * cols;
            const auto x = mem_.observe({a_[1] + 4 * base, 4 * valid});
            float largest = read_f32(x, 0);
            for (U j = 0; j < valid; ++j) {
                const auto v = read_f32(x, j);
                if (!std::isfinite(v)) return bad(base + j);
                largest = std::max(largest, v);
            }
            float sum = 0;
            for (U j = 0; j < valid; ++j) {
                const float e = std::exp(read_f32(x, j) - largest);
                put(base + j, e);
                sum += e;
            }
            if (!(sum > 0) || !std::isfinite(sum)) return bad(base);
            const auto exponent = mem_.observe({dest_ + 4 * base, 4 * valid});
            for (U j = 0; j < valid; ++j) put(base + j, read_f32(exponent, j) / sum);
            for (U j = valid; j < cols; ++j) put(base + j, 0);
        }
        return {};
    }

    Check rope() {
        const auto x = input(1), table = input(2);
        const auto heads = a_[3], dim = a_[4], r = a_[5];
        for (U h = 0; h < heads; ++h) {
            auto base = h * dim;
            for (U j = 0; j < r / 2; ++j) {
                const auto i0 = base + (k_.inst.flags ? 2 * j : j);
                const auto i1 = i0 + (k_.inst.flags ? 1 : r / 2);
                const float u = read_f32(x, i0), v = read_f32(x, i1);
                const float c = read_f32(table, 2 * j), s = read_f32(table, 2 * j + 1);
                if (!std::isfinite(u)) return bad(i0);
                if (!std::isfinite(v)) return bad(i1);
                if (!std::isfinite(c)) return bad(2 * j);
                if (!std::isfinite(s)) return bad(2 * j + 1);
                const float p = u * c - v * s, q = u * s + v * c;
                if (!std::isfinite(p)) return bad(i0);
                if (!std::isfinite(q)) return bad(i1);
                put(i0, p);
                put(i1, q);
            }
            for (U j = r; j < dim; ++j) {
                auto u = read_f32(x, base + j);
                if (!std::isfinite(u)) return bad(base + j);
                put(base + j, u);
            }
        }
        return {};
    }

    Check quantize() {
        const auto x = input(1);
        const bool fixed = k_.inst.flags != 0;
        const auto scales = fixed ? input(2) : View{};
        for (U row = 0; row < a_[3]; ++row) {
            const U base = row * a_[4];
            float scale;
            if (fixed) {
                scale = read_f32(scales, row);
                if (!(scale > 0) || !std::isfinite(scale)) return bad(row);
            } else {
                float largest = 0;
                for (U j = 0; j < a_[4]; ++j) {
                    const float v = read_f32(x, base + j);
                    if (!std::isfinite(v)) return bad(base + j);
                    largest = std::max(largest, std::abs(v));
                }
                scale = largest == 0 ? 1.0f : largest / 127.0f;
                if (!scale) return bad(row);
                store(a_[2] + 4 * row, f32_bytes(scale));
            }
            for (U j = 0; j < a_[4]; ++j) {
                const float value = read_f32(x, base + j);
                if (!std::isfinite(value)) return bad(base + j);
                // A wider comparison avoids overflowing the fixed-scale
                // quotient. Only the interior uses binary32 division.
                const float code = std::abs(double(value)) >= 127.0 * scale ?
                    std::copysign(127.0f, value) : std::nearbyint(value / scale);
                byte(base + j, static_cast<int>(code));
            }
        }
        return {};
    }

    Check unpack4() {
        const auto packed = input(1);
        const U cols = a_[3], stride = cols / 2 + cols % 2;
        // Coalesce writes to the same checked local allocation. A bounded
        // scratch block in the host interpreter avoids a map lookup per
        // nibble without adding a tensor to the simulated device.
        constexpr U block = 64;
        std::array<std::uint8_t, block> decoded{};
        auto expand = [](int n) { return static_cast<std::uint8_t>(n < 8 ? n : n - 16); };
        for (U row = 0; row < a_[2]; ++row) {
            for (U col = 0; col < cols; col += block) {
                const U n = std::min(block, cols - col), first = row * cols + col;
                for (U j = 0; j < n; j += 2) {
                    const auto raw = packed[row * stride + (col + j) / 2];
                    const int lo = raw & 15, hi = raw >> 4;
                    if (lo == 8 || (j + 1 == n && hi)) return bad(first + j);
                    decoded[j] = expand(lo);
                    if (j + 1 < n) {
                        if (hi == 8) return bad(first + j + 1);
                        decoded[j + 1] = expand(hi);
                    }
                }
                store(dest_ + first, View(decoded).first(n));
            }
        }
        return {};
    }

    Check attention() {
        if (k_.inst.op == Op::att_end) {
            const auto state = input(1);
            const float denominator = read_f32(state, 1);
            if (!std::isfinite(read_f32(state, 0))) return bad(0);
            if (!(denominator > 0) || !std::isfinite(denominator)) return bad(1);
            for (U j = 0; j < a_[2]; ++j) {
                const auto result = read_f32(state, 2 + j) / denominator;
                if (!std::isfinite(result)) return bad(2 + j);
                put(j, result);
            }
            return {};
        }
        const auto query = input(1), keys = input(2), values = input(3);
        const auto length = a_[4], dim = a_[5];
        const float alpha = std::bit_cast<float>(a_[6]);
        for (U row = 0; row < length; ++row) {
            const auto base = row * dim;
            float sum = 0;
            for (U j = 0; j < dim; ++j) {
                const float q = read_f32(query, j);
                if (!std::isfinite(q)) return bad(j);
                sum += q * read_f32(keys, base + j);
                if (!std::isfinite(sum)) return bad(base + j);
            }
            const float score = alpha * sum;
            if (!std::isfinite(score)) return bad(row);
            const bool first = row == 0 && k_.inst.flags;
            const auto prior = first ? View{} : input(0);
            const float m = first ? score : read_f32(prior, 0);
            const float s = first ? 0 : read_f32(prior, 1);
            if (!std::isfinite(m)) return bad(0);
            if (!first && (!(s > 0) || !std::isfinite(s))) return bad(1);
            const float maximum = std::max(m, score);
            const float u = first ? 0 : std::exp(m - maximum);
            const float v = first ? 1 : std::exp(score - maximum);
            const float denominator = first ? 1 : u * s + v;
            if (!std::isfinite(denominator)) return bad(1);
            // A is updated in place. Each old component is read exactly
            // once before it is overwritten. No score matrix is allocated.
            put(0, maximum);
            put(1, denominator);
            for (U j = 0; j < dim; ++j) {
                const auto value = read_f32(values, base + j);
                const float z = first ? value : u * read_f32(prior, 2 + j) + v * value;
                if (!std::isfinite(z)) return bad(base + j);
                put(2 + j, z);
            }
        }
        return {};
    }

private:
    static Check bad(U index) { return {Status::numeric, index}; }
    View input(unsigned i) const { return mem_.observe(k_.operands[i]); }
    void store(U addr, View data) {
        if (!mem_.write({addr, static_cast<U>(data.size())}, data))
            throw std::logic_error("output escaped preflight");
    }
    void put(U i, float v) { store(dest_ + 4 * i, f32_bytes(v)); }
    void byte(U i, int v) { store(dest_ + i, std::array{static_cast<std::uint8_t>(v)}); }
    const Kernel& k_;
    Memory& mem_;
    const std::array<U, 7>& a_;
    U dest_;
};
} // namespace

Check execute_kernel(const Kernel& k, Memory& memory) {
    if (auto c = check_kernel(k, memory); !c) return c;
    if (!memory.numeric()) {
        for (unsigned i = 0; i < k.operands.size(); ++i)
            if (k.writes_arg(i)) {
                if (auto c = memory.write(k.operands[i], {}); !c) return c;
            }
        return {};
    }
    Scalar eval(k, memory);
    Check result;
    switch (k.inst.op) {
    case Op::add: case Op::mul: case Op::scale: case Op::silu: result = eval.pointwise(); break;
    case Op::rmsnorm: result = eval.norm(); break;
    case Op::softmax: result = eval.softmax(); break;
    case Op::rope: result = eval.rope(); break;
    case Op::quantize: result = eval.quantize(); break;
    case Op::unpack4: result = eval.unpack4(); break;
    case Op::att_step: case Op::att_end: result = eval.attention(); break;
    default: throw std::logic_error("unregistered operator");
    }
    if (!result) invalidate_outputs(k, memory);
    return result;
}
} // namespace siant
