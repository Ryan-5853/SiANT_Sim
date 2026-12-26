#pragma once

#include "siant/llama.hpp"

namespace siant::llama {
struct LayerSnapshot {
    std::vector<float> q, q_rope, k, v, heads, h, x;
};

struct Step {
    Program program;
    Schedule schedule;
    Time start_ns = 0, end_ns = 0;
    Size past_after = 0;
    std::string_view phase;
    std::optional<Slot> host_read;
    std::vector<LayerSnapshot> checkpoints;
    std::vector<float> logits;
};

struct Startup {
    Status status = Status::ok;
    std::string_view stage;
    std::optional<Transaction> failed;
};

// One session owns its endpoints, buffers, replay caches and committed prefix.
// Reusing these objects after a transport error requires rebuilding the prefix
// on a new session, never continuing from uncommitted rows.
class Session {
public:
    Session(const Layout& layout, Hardware hardware, Policy policy, bool numeric,
            const std::filesystem::path& image = {});
    Session(const Session&) = delete;
    Session& operator=(const Session&) = delete;
    // Optional verification taps for the host-side protocol replay harness.
    // They expose committed bytes only and never bypass MCU memory checks.
    Startup start(const std::function<void(const Transaction&)>& observe = {});
    View committed(SharedRegion region) const;
    Step submit(Size token, std::string_view phase, const ReplyInjection& inject = {});
    Size past() const { return past_; }
    bool valid_cache(bool key, Size layer, Size head, Size position) const;
    bool ready() const { return ready_; }

private:
    void rollback();
    void capture(Step& step) const;

    const Layout& layout_;
    Hardware hw_;
    Policy policy_;
    bool numeric_;
    Fabric fabric_;
    std::vector<std::unique_ptr<Endpoint>> owned_;
    std::vector<Endpoint*> endpoints_;
    std::vector<Size> generations_;
    LinkHistory history_{};
    Size past_ = 0;
    Time time_ = 0;
    bool started_ = false, ready_ = false;
};

struct Prompt {
    std::vector<Size> prompt_ids, forced_ids, replay_ids;
    Size max_new_tokens = 0;
    std::optional<Size> eos;
};

struct Inference {
    Status status = Status::ok;
    Startup startup;
    std::vector<Size> input_ids, generated_ids, replayed_ids;
    std::vector<Time> token_times;
    Time elapsed = 0, wall_ns = 0;
    Size past = 0;
    std::string_view stop_reason;
};
Size greedy(std::span<const float> logits);
using Observer = std::function<void(Step&&)>;
Inference infer(const Layout& layout, Hardware hw, Policy policy, bool numeric,
                const Prompt& prompt, const Observer& observe,
                const std::filesystem::path& image = {});
} // namespace siant::llama
