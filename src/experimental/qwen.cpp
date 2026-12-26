#include "siant/experimental/qwen.hpp"
#include "qwen_kernels.hpp"

#include <algorithm>
#include <cmath>
#include <functional>
#include <limits>

namespace siant::qwen {
using namespace kernel;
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
bool overlaps(Input a, Input b) {
    const std::less<const float*> less;
    return less(a.data(), b.data() + b.size()) && less(b.data(), a.data() + a.size());
}
} // namespace

Activation::Activation(Input x) {
    const auto n = length(x.size());
    codes.resize(n);
    checked(siant_qwen_quantize(codes.data(), n, {&scale, 1}, in(x)));
}

void l2(Output x, bool query) {
    checked(siant_qwen_l2(out(x), query));
}

void rotate(Output x, Index position) {
    // Text streams have equal multimodal coordinates. Rotate only the
    // first 64 features, with half pairing and the Qwen frequency base.
    checked(siant_qwen_rotate(out(x), position));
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
        checked(siant_qwen_delta(out(scratch.first(width * count)), out(output.subspan(first, count)),
                                 in(query), in(key), in(value.subspan(first, count)), beta, decay));
        for (Index k = 0; k < width; ++k)
            std::copy_n(scratch.begin() + k * count, count, candidate.begin() + k * width + first);
        traffic.state_written_bytes += width * count * sizeof(float);
        ++traffic.tiles;
        if (++tile == fail_after_tile) throw Injected("after recurrent tile write");
    }
}

Candidate::Attempt::Attempt(Candidate& owner, Ticket ticket) : owner_(owner) {
    require(!owner.occupied(), "a Qwen candidate is already outstanding");
    if (ticket) {
        require(ticket > owner.last_, "stale Qwen ticket");
        owner.last_ = ticket;
    }
    owner.active_ = true;
}

void Candidate::release(Ticket ticket) {
    require(pending(ticket), "unmatched Qwen ticket");
    pending_ = 0;
}

void LinearBlock::publish(Ticket ticket) {
    candidate_.release(ticket);
    ++past_;
    ++traffic_.commits;
}

void LinearBlock::discard(Ticket ticket) {
    candidate_.release(ticket);
    // The candidate bank is invisible, and the next attempt overwrites
    // every history entry and tile before it can be published.
    ++traffic_.aborted;
}

void FullBlock::publish(Ticket ticket) {
    candidate_.release(ticket);
    ++past_;
}

void FullBlock::discard(Ticket ticket) {
    candidate_.release(ticket);
    std::fill_n(keys_.begin() + past_ * kv_width, kv_width, 0.0f);
    std::fill_n(values_.begin() + past_ * kv_width, kv_width, 0.0f);
    traffic_.kv_cleared_bytes += 2 * kv_width * sizeof(float);
}

LinearBlock::LinearBlock(Index columns) : columns_(columns) {
    require(columns && columns <= linear_width, "tile columns outside [1,128]");
    scratch_.resize(linear_width * columns);
}

Result LinearBlock::step(Input x, const LinearWeights& w, Fault fault, const BeforeCommit& finish, Ticket ticket) {
    require(past_ < max_positions && x.size() == hidden, "linear input or position");
    require(w.conv.size() == 4 * channels && w.dt_bias.size() == linear_heads &&
            w.a_log.size() == linear_heads && w.gain.size() == linear_width, "linear weight shape");
    const Index per_head = (linear_width + columns_ - 1) / columns_;
    if (fault.site == Fault::Site::tile)
        require(fault.tile && fault.tile <= per_head * linear_heads, "fault tile out of range");
    else
        require(!fault.tile, "unexpected fault tile");

    Candidate::Attempt attempt(candidate_, ticket);
    const auto& prev = banks_[past_ % 2];
    auto& next = banks_[(past_ + 1) % 2];
    Result result;
    try {
        std::array<float, channels> mixed;
        std::array<float, projected> gate;
        std::array<float, linear_heads> a, b;
        result.scales[0] = project(w.qkv, x, mixed, projections_);
        result.scales[1] = project(w.z, x, gate, projections_);
        result.scales[2] = project(w.a, x, a, projections_);
        result.scales[3] = project(w.b, x, b, projections_);

        // The committed bank is time-major. Gather a bounded channel
        // stripe so that history and weights each fit into a local tile.
        constexpr Index stripe = 256;
        static_assert(channels % stripe == 0);
        std::array<float, 3 * stripe> history, updated;
        std::array<float, 4 * stripe> taps;
        for (Index first = 0; first < channels; first += stripe) {
            std::copy_n(w.conv.begin() + 4 * first, 4 * stripe, taps.begin());
            for (Index t = 0; t < 3; ++t)
                std::copy_n(prev.history.begin() + t * channels + first, stripe,
                            history.begin() + t * stripe);
            checked(siant_qwen_conv4(out(Output(mixed).subspan(first, stripe)), in(taps),
                                     in(history), out(updated)));
            for (Index t = 0; t < 3; ++t)
                std::copy_n(updated.begin() + t * stripe, stripe,
                            next.history.begin() + t * channels + first);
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
            std::array<float, 2> coeff{};
            checked(siant_qwen_coefficients(out(coeff), a[h], b[h], w.dt_bias[h], w.a_log[h]));
            constexpr auto matrix = linear_width * linear_width;
            auto y = Output(result.heads).subspan(at, linear_width);
            const auto fail = fault.tile && (fault.tile - 1) / per_head == h
                ? (fault.tile - 1) % per_head + 1 : 0;
            delta_head(query, key, value, coeff[0], coeff[1],
                       Input(prev.state).subspan(h * matrix, matrix),
                       Output(next.state).subspan(h * matrix, matrix), y, scratch_, traffic_, fail);
            rms(y, w.gain, false);
            kernel::gate(y, Input(gate).subspan(at, linear_width), false);
        }
        result.scales[4] = project(w.output, result.heads, result.output, projections_);
        if (finish) finish(result);
        if (fault.site == Fault::Site::commit) throw Injected("before position commit");
    } catch (...) {
        ++traffic_.aborted;
        throw;
    }
    if (ticket) candidate_.stage(ticket);
    else {
        ++past_;
        ++traffic_.commits;
    }
    return result;
}

FullBlock::FullBlock(Index capacity) : capacity_(capacity) {
    require(capacity && capacity <= max_positions, "full KV capacity outside experiment limit");
    keys_.resize(capacity * kv_width);
    values_.resize(capacity * kv_width);
}

Result FullBlock::step(Input x, const FullWeights& w, bool fail_before_commit,
                       const BeforeCommit& finish, Ticket ticket) {
    require(x.size() == hidden && past_ < capacity_, "full input or KV capacity");
    require(w.q_gain.size() == full_width && w.k_gain.size() == full_width, "Q/K gain shape");
    Candidate::Attempt attempt(candidate_, ticket);
    std::array<float, 2 * projected> q_gate;
    std::array<float, kv_width> key, value;
    Result result;
    result.scales[0] = project(w.q_gate, x, q_gate, projections_);
    result.scales[1] = project(w.key, x, key, projections_);
    result.scales[2] = project(w.value, x, value, projections_);
    for (Index h = 0; h < kv_heads; ++h) {
        auto k = Output(key).subspan(h * full_width, full_width);
        rms(k, w.k_gain, true);
        rotate(k, past_);
    }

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
            if (p != past_) traffic_.kv_read_bytes += full_width * sizeof(float);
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
        kernel::gate(output, gate, true);
    }
    result.scales[3] = project(w.output, result.heads, result.output, projections_);
    if (finish) finish(result);
    if (fail_before_commit) throw Injected("before full attention commit");
    std::copy(key.begin(), key.end(), keys_.begin() + past_ * kv_width);
    std::copy(value.begin(), value.end(), values_.begin() + past_ * kv_width);
    traffic_.kv_written_bytes += 2 * kv_width * sizeof(float);
    if (ticket) candidate_.stage(ticket);
    else ++past_;
    return result;
}

} // namespace siant::qwen
