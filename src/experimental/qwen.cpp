#include "siant/experimental/qwen.hpp"

#include <algorithm>
#include <cmath>
#include <functional>
#include <limits>

namespace siant::qwen {
namespace {
static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);
void require(bool valid, const char* why) {
    if (!valid) throw std::invalid_argument(why);
}
float finite(float value) {
    if (!std::isfinite(value)) throw std::domain_error("nonfinite attention value");
    return value;
}
float dot(Input x, Input y) {
    require(x.size() == y.size(), "dot width");
    float sum = 0;
    for (std::size_t i = 0; i < x.size(); ++i) sum += x[i] * y[i];
    return finite(sum);
}
float sigmoid(float x) {
    const float e = std::exp(-std::abs(finite(x)));
    return (x < 0 ? e : 1.0f) / (1 + e);
}
float silu(float x) { return x * sigmoid(x); }
float softplus(float x) {
    finite(x);
    return x > 20.0f ? x : std::log1p(std::exp(x));
}
void project(Input matrix, Input x, Output y) {
    require(matrix.size() == x.size() * y.size(), "projection shape");
    for (std::size_t row = 0; row < y.size(); ++row)
        y[row] = dot(matrix.subspan(row * x.size(), x.size()), x);
}
void rms(Output x, Input gain, bool centered) {
    require(gain.size() == x.size(), "RMS gain width");
    const float inv = 1.0f / std::sqrt(dot(x, x) / static_cast<float>(x.size()) + epsilon);
    for (std::size_t i = 0; i < x.size(); ++i)
        x[i] = finite((x[i] * inv) * (centered ? 1 + gain[i] : gain[i]));
}
bool overlaps(Input a, Input b) {
    const std::less<const float*> less;
    return less(a.data(), b.data() + b.size()) && less(b.data(), a.data() + a.size());
}
} // namespace

void l2(Output x, bool query) {
    require(x.size() == linear_width, "linear q/k width");
    const float inverse = 1.0f / std::sqrt(dot(x, x) + epsilon);
    const float scale = query ? 1.0f / std::sqrt(float(linear_width)) : 1.0f;
    for (float& v : x) v = (v * inverse) * scale;
}

void rotate(Output x, Index position) {
    require(x.size() == full_width && position < max_positions, "full attention rotation range");
    // In a text-only stream all three multimodal coordinates are equal.
    // Only the first 64 features participate in the half-paired rotation.
    for (Index i = 0; i < rotary / 2; ++i) {
        const auto freq = 1.0f / std::pow(10'000'000.0f, float(2 * i) / float(rotary));
        const float angle = float(position) * freq;
        const float c = std::cos(angle), s = std::sin(angle);
        const auto j = i + rotary / 2;
        const float a = x[i], b = x[j];
        x[i] = finite(a * c - b * s);
        x[j] = finite(b * c + a * s);
    }
}

void delta_head(Input query, Input key, Input value, float beta, float decay,
                Input state, Output candidate, Output output, Output scratch,
                Traffic& traffic, Index fail_after_tile) {
    constexpr auto width = linear_width;
    require(query.size() == width && key.size() == width && value.size() == width &&
            output.size() == width && state.size() == width * width &&
            candidate.size() == state.size(), "Gated DeltaNet head shape");
    require(!scratch.empty() && scratch.size() <= state.size() && scratch.size() % width == 0,
            "Gated DeltaNet tile capacity");
    require(beta >= 0 && beta <= 1 && decay >= 0 && decay <= 1, "Gated DeltaNet gate range");
    for (Input read : {query, key, value, state})
        for (Output write : {candidate, output, scratch})
            require(!overlaps(read, write), "Gated DeltaNet input/output alias");
    require(!overlaps(candidate, output) && !overlaps(candidate, scratch) &&
            !overlaps(output, scratch), "Gated DeltaNet output alias");
    const auto columns = static_cast<Index>(scratch.size() / width);
    require(fail_after_tile <= (width + columns - 1) / columns, "injected tile out of range");
    Index tile = 0;
    for (Index first = 0; first < width; first += columns) {
        const auto count = std::min(width - first, columns);
        // Copy complete key columns from the committed version. The next
        // version is write-only until the entire position has succeeded.
        for (Index k = 0; k < width; ++k)
            std::copy_n(state.begin() + k * width + first, count, scratch.begin() + k * count);
        traffic.state_read_bytes += width * count * sizeof(float);
        for (Index j = 0; j < count; ++j) {
            float prediction = 0;
            for (Index k = 0; k < width; ++k) {
                float& b = scratch[k * count + j];
                b *= decay;
                prediction += key[k] * b;
            }
            const float residual = finite((value[first + j] - prediction) * beta);
            float result = 0;
            for (Index k = 0; k < width; ++k) {
                float& s = scratch[k * count + j];
                s = finite(s + key[k] * residual);
                result += query[k] * s;
            }
            output[first + j] = finite(result);
        }
        for (Index k = 0; k < width; ++k)
            std::copy_n(scratch.begin() + k * count, count, candidate.begin() + k * width + first);
        traffic.state_written_bytes += width * count * sizeof(float);
        ++traffic.tiles;
        if (++tile == fail_after_tile) throw Injected("after recurrent tile write");
    }
}

LinearBlock::LinearBlock(Index columns) : columns_(columns) {
    require(columns && columns <= linear_width, "tile columns outside [1,128]");
    scratch_.resize(linear_width * columns);
}

Result LinearBlock::step(Input x, const LinearWeights& w, Fault fault) {
    require(past_ < max_positions && x.size() == hidden, "linear input or position");
    require(w.conv.size() == 4 * channels && w.dt_bias.size() == linear_heads &&
            w.a_log.size() == linear_heads && w.gain.size() == linear_width, "linear weight shape");
    const Index per_head = (linear_width + columns_ - 1) / columns_;
    if (fault.site == Fault::Site::tile)
        require(fault.tile && fault.tile <= per_head * linear_heads, "fault tile out of range");
    else
        require(!fault.tile, "unexpected fault tile");

    const auto& prev = banks_[past_ % 2];
    auto& next = banks_[(past_ + 1) % 2];
    Result result;
    try {
        std::array<float, channels> mixed;
        std::array<float, projected> gate;
        std::array<float, linear_heads> a, b;
        project(w.qkv, x, mixed);
        project(w.z, x, gate);
        project(w.a, x, a);
        project(w.b, x, b);

        // Keep the three preceding *unconvolved* inputs in chronological
        // order. The fourth tap multiplies the input at this position.
        for (Index i = 0; i < channels; ++i) {
            float convolution = 0;
            for (Index t = 0; t < 3; ++t) {
                const float previous = prev.history[t * channels + i];
                if (t) next.history[(t - 1) * channels + i] = previous;
                convolution += previous * w.conv[4 * i + t];
            }
            next.history[2 * channels + i] = mixed[i];
            mixed[i] = silu(convolution + mixed[i] * w.conv[4 * i + 3]);
        }
        traffic_.history_read_bytes += prev.history.size() * sizeof(float);
        traffic_.history_written_bytes += next.history.size() * sizeof(float);
        if (fault.site == Fault::Site::history) throw Injected("after convolution history write");

        for (Index h = 0; h < linear_heads; ++h) {
            const auto at = h * linear_width;
            auto query = Output(mixed).subspan(at, linear_width);
            auto key = Output(mixed).subspan(projected + at, linear_width);
            auto value = Input(mixed).subspan(2 * projected + at, linear_width);
            l2(query, true);
            l2(key, false);
            const float beta = sigmoid(b[h]);
            const float g = finite(-std::exp(w.a_log[h]) * softplus(a[h] + w.dt_bias[h]));
            constexpr auto matrix = linear_width * linear_width;
            auto y = Output(result.heads).subspan(at, linear_width);
            const auto fail = fault.tile && (fault.tile - 1) / per_head == h
                ? (fault.tile - 1) % per_head + 1 : 0;
            delta_head(query, key, value, beta, std::exp(g),
                       Input(prev.state).subspan(h * matrix, matrix),
                       Output(next.state).subspan(h * matrix, matrix), y, scratch_, traffic_, fail);
            rms(y, w.gain, false);
            for (Index j = 0; j < linear_width; ++j) y[j] = finite(y[j] * silu(gate[at + j]));
        }
        project(w.output, result.heads, result.output);
        if (fault.site == Fault::Site::commit) throw Injected("before position commit");
    } catch (...) {
        ++traffic_.aborted;
        throw;
    }
    ++past_;
    ++traffic_.commits;
    return result;
}

FullBlock::FullBlock(Index capacity) : capacity_(capacity) {
    require(capacity && capacity <= max_positions, "full KV capacity outside experiment limit");
    keys_.resize(capacity * kv_width);
    values_.resize(capacity * kv_width);
}

Result FullBlock::step(Input x, const FullWeights& w, bool fail_before_commit) {
    require(x.size() == hidden && past_ < capacity_, "full input or KV capacity");
    require(w.q_gain.size() == full_width && w.k_gain.size() == full_width, "Q/K gain shape");
    std::array<float, 2 * projected> q_gate;
    std::array<float, kv_width> key, value;
    project(w.q_gate, x, q_gate);
    project(w.key, x, key);
    project(w.value, x, value);
    for (Index h = 0; h < kv_heads; ++h) {
        auto k = Output(key).subspan(h * full_width, full_width);
        rms(k, w.k_gain, true);
        rotate(k, past_);
    }

    Result result;
    std::array<float, max_positions> scores;
    for (Index h = 0; h < full_heads; ++h) {
        // Each query head is followed by its own 256 gate components.
        const auto pair = 2 * h * full_width;
        auto q = Output(q_gate).subspan(pair, full_width);
        const auto gate = Input(q_gate).subspan(pair + full_width, full_width);
        rms(q, w.q_gain, true);
        rotate(q, past_);
        const auto offset = h / (full_heads / kv_heads) * full_width;
        auto history = [&](Index p, Input committed, Input current) {
            return p == past_ ? current.subspan(offset, full_width)
                              : committed.subspan(p * kv_width + offset, full_width);
        };
        float maximum = -std::numeric_limits<float>::infinity();
        const float scale = 1.0f / std::sqrt(float(full_width));
        for (Index p = 0; p <= past_; ++p) {
            scores[p] = dot(q, history(p, keys(), key)) * scale;
            maximum = std::max(maximum, scores[p]);
        }
        float denominator = 0;
        for (Index p = 0; p <= past_; ++p) {
            scores[p] = std::exp(scores[p] - maximum);
            denominator += scores[p];
        }
        auto output = Output(result.heads).subspan(h * full_width, full_width);
        for (Index p = 0; p <= past_; ++p) {
            const auto v = history(p, values(), value);
            const float probability = scores[p] / denominator;
            for (Index j = 0; j < full_width; ++j) output[j] += probability * v[j];
        }
        for (Index j = 0; j < full_width; ++j)
            output[j] = finite(output[j] * sigmoid(gate[j]));
    }
    project(w.output, result.heads, result.output);
    if (fail_before_commit) throw Injected("before full attention commit");
    std::copy(key.begin(), key.end(), keys_.begin() + past_ * kv_width);
    std::copy(value.begin(), value.end(), values_.begin() + past_ * kv_width);
    ++past_;
    return result;
}

} // namespace siant::qwen
