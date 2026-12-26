#pragma once
#include "siant/experimental/qwen_bounded.hpp"

namespace siant::qwen::bounded {
// Host-visible snapshots for post-run verification only. No subsequent
// command or extension may use these snapshots as operands.
struct Capture {
    std::vector<float> embedding, normalized, logits;
    std::vector<LayerResult> blocks;
    float head_scale = 0;
};
struct Accounting {
    Projections attention, mlp;
    Traffic state;
    Index aborts = 0;
};

enum class ProjectionPolicy { tile, group };

class Execution {
public:
    Execution(Device& device, const Model& model, const Local& local, bool diagnostics = true,
              ProjectionPolicy policy = ProjectionPolicy::tile);
    Capture step(Index token, Index interrupt_layer = layers, Fault fault = {});
    std::uint64_t projection_groups() const { return groups_; }
    Index max_group_rows() const { return max_rows_; }
    Index past() const { return past_; }
    Ticket attempts() const { return attempts_; }
    siant::Bytes snapshot() const;
    const Accounting& usage(Index l) const { return account_.at(l); }
    std::uint64_t embedding_bytes() const { return embedding_bytes_; }

private:
    void capture(SharedRegion src, Output values) const;
    void rollback();
    void check_ready() const;
    void embed(Index token);
    float project(const Projection& weight, SharedRegion src, SharedRegion dst, Projections& traffic);
    void normalize(SharedRegion x, SharedRegion gain, SharedRegion dst);
    void add(SharedRegion x, SharedRegion y, SharedRegion dst);
    void linear(Index layer, LayerResult& result, Fault fault);
    void full(Index layer, LayerResult& result);
    void ffn(Index layer, LayerResult& result);
    Region fetch(Region slot, SharedRegion src);
    void center(Region weights);
    void convolution(Index layer);
    SharedRegion kv(SharedRegion bank, Index group, Index first, Index length) const;

    Device& d_;
    const Model& m_;
    const Workspace& w_;
    const Local& s_;
    const bool diagnostics_;
    const ProjectionPolicy policy_;
    std::uint64_t groups_ = 0;
    Index max_rows_ = 0;
    Index past_ = 0;
    Ticket attempts_ = 0;
    std::uint64_t embedding_bytes_ = 0;
    std::array<Accounting, layers + 1> account_{};
};
} // namespace siant::qwen::bounded
