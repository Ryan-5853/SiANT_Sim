#pragma once

#include <array>
#include <cstdint>
#include <functional>
#include <span>
#include <stdexcept>
#include <vector>

// Isolated attention-block experiments. No ISA opcodes, MCU commands
// or modeled execution times are associated with this API.
namespace siant::qwen {
using Index = std::uint32_t;
using Input = std::span<const float>;
using Output = std::span<float>;
constexpr Index hidden = 1024, projected = 2048;
constexpr Index linear_heads = 16, linear_width = 128, channels = 3 * projected;
constexpr Index full_heads = 8, kv_heads = 2, full_width = 256, rotary = 64;
constexpr Index kv_width = kv_heads * full_width;
constexpr Index max_positions = 512; // bounded experiment, text only
constexpr float epsilon = 1e-6f;

using Bytes = std::span<const std::uint8_t>;
// Matrix views borrow storage throughout one call. A coded matrix has
// one positive F32 scale per output row and no dequantized duplicate.
struct Matrix {
    Input floats;
    Bytes codes;
    Input scales;
    const Index bits = 32;
    Matrix(Input data) : floats(data) {}
    Matrix(const std::vector<float>& data) : Matrix(Input(data)) {}
    Matrix(Index width, Bytes data, Input factors) : codes(data), scales(factors), bits(width) {
        if (bits != 4 && bits != 8) throw std::invalid_argument("quantized weight width");
    }
    std::size_t size() const { return bits == 32 ? floats.size() : codes.size() * (8 / bits); }
};
struct Activation {
    std::vector<std::uint8_t> codes;
    float scale = 0;
    explicit Activation(Input x);
};

struct LinearWeights {
    Matrix qkv, z, a, b;
    Input conv, dt_bias, a_log, gain;
    Matrix output;
};
struct FullWeights {
    Matrix q_gate, key, value;
    Input q_gain, k_gain;
    Matrix output;
};
struct Result {
    std::array<float, projected> heads{}; // after the output gate
    std::array<float, hidden> output{};   // before the block residual
    std::array<float, 5> scales{};         // quantized projections in evaluation order
};

// Projection counters include actual rounded-down tail tiles. These
// exclude state transfers, KV reads, and any reference-only data.
struct Projections {
    std::uint64_t tiles = 0, macs = 0, maximum_bytes = 0, operand_peak_bytes = 0;
    std::uint64_t weight_bytes = 0, scale_bytes = 0;
    void record(std::size_t rows, std::size_t columns, Index bits = 32) {
        const auto elements = rows * columns;
        const auto weights = elements * bits / 8;
        const auto factors = bits == 32 ? 0 : rows * 4;
        const auto activation = bits == 32 ? columns * 4 : columns + 4;
        const auto bytes = weights + factors + activation + rows * 4;
        if (bytes > operand_peak_bytes) operand_peak_bytes = bytes;
        ++tiles;
        macs += elements;
        weight_bytes += weights;
        scale_bytes += factors;
        if (weights > maximum_bytes) maximum_bytes = weights;
    }
};
using BeforeCommit = std::function<void(const Result&)>;
struct Traffic {
    std::uint64_t tiles = 0, state_read_bytes = 0, state_written_bytes = 0;
    std::uint64_t history_read_bytes = 0, history_written_bytes = 0;
    std::uint64_t kv_read_bytes = 0, kv_written_bytes = 0, kv_cleared_bytes = 0;
    std::uint64_t commits = 0, aborted = 0;
};
struct Fault {
    enum class Site { none, history, tile, commit };
    Site site = Site::none;
    Index tile = 0; // one-based global tile number within the position
};
class Injected : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

// Scalar primitives exposed so tests can compare individual updates before
// the full projections. Input and output buffers must be separate.
void l2(Output x, bool query);
void rotate(Output x, Index position);
void delta_head(Input query, Input key, Input value, float beta, float decay,
                Input state, Output candidate, Output output, Output scratch,
                Traffic& traffic, Index fail_after_tile = 0);

// A nonzero ticket defers publication to the owner of a whole position.
// Tickets strictly increase per block, including retries after a failed
// candidate. The host validates the entire cohort before publishing any.
using Ticket = std::uint64_t;
class Candidate {
public:
    // Keep the callback from starting another step on this block before
    // its current one has finished, even when publication is immediate.
    class Attempt {
    public:
        Attempt(Candidate& owner, Ticket ticket);
        Attempt(const Attempt&) = delete;
        Attempt& operator=(const Attempt&) = delete;
        ~Attempt() { owner_.active_ = false; }
    private:
        Candidate& owner_;
    };
    bool pending(Ticket ticket) const { return ticket && pending_ == ticket; }
    bool occupied() const { return active_ || pending_ != 0; }
    void stage(Ticket ticket) { pending_ = ticket; }
    void release(Ticket ticket);
private:
    bool active_ = false;
    Ticket last_ = 0, pending_ = 0;
};

class LinearBlock {
public:
    explicit LinearBlock(Index columns);
    Result step(Input x, const LinearWeights& weights, Fault fault = {},
                const BeforeCommit& finish = {}, Ticket ticket = 0);
    bool pending(Ticket ticket) const { return candidate_.pending(ticket); }
    void publish(Ticket ticket);
    void discard(Ticket ticket);
    Projections projections() const { return projections_; }
    Index past() const { return past_; }
    Index columns() const { return columns_; }
    Input state() const { return banks_[past_ % 2].state; }
    Input history() const { return banks_[past_ % 2].history; }
    Traffic traffic() const { return traffic_; }
private:
    struct Bank {
        std::vector<float> state = std::vector<float>(projected * linear_width);
        std::vector<float> history = std::vector<float>(3 * channels);
    };
    std::array<Bank, 2> banks_;
    Index columns_ = 0, past_ = 0;
    Traffic traffic_;
    Projections projections_;
    Candidate candidate_;
    std::vector<float> scratch_;
};

class FullBlock {
public:
    explicit FullBlock(Index capacity);
    Result step(Input x, const FullWeights& weights, bool fail_before_commit = false,
                const BeforeCommit& finish = {}, Ticket ticket = 0);
    bool pending(Ticket ticket) const { return candidate_.pending(ticket); }
    void publish(Ticket ticket);
    void discard(Ticket ticket);
    Projections projections() const { return projections_; }
    Index past() const { return past_; }
    Input keys() const { return Input(keys_).first(past_ * kv_width); }
    Input values() const { return Input(values_).first(past_ * kv_width); }
    Traffic traffic() const { return traffic_; }
private:
    Index capacity_ = 0, past_ = 0;
    Projections projections_;
    Candidate candidate_;
    std::vector<float> keys_, values_;
    Traffic traffic_;
};
} // namespace siant::qwen
