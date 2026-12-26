#include "check.hpp"
#include "siant/experimental/qwen_layer.hpp"

#include <algorithm>
#include <cmath>
#include <iostream>

namespace {
using namespace siant::qwen;
using Vec = std::vector<float>;

template<class Error, class F>
void rejects(F call) {
    bool threw = false;
    try { call(); }
    catch (const Error&) { threw = true; }
    CHECK(threw);
}
void close(float actual, double expected) {
    CHECK(std::abs(actual - expected) <= 1e-5 + 1e-4 * std::abs(expected));
}
void equal_view(Input a, Input b) {
    CHECK(std::equal(a.begin(), a.end(), b.begin(), b.end()));
}

void recurrence() {
    constexpr Index d = linear_width;
    Vec q(d), k(d), v(d), prior(d*d), a(d*d), b(d*d), y(d);
    for (Index i = 0; i < d; ++i) v[i] = float(i + 1);
    for (Index width : {1u, 3u, 17u, 32u, 128u}) {
        Vec scratch(width * d);
        Traffic stats;
        q[0] = 2;
        k[0] = 1;
        delta_head(q, k, v, .5f, .5f, prior, a, y, scratch, stats);
        equal_view(v, y);
        for (Index j = 0; j < d; ++j) EQ(a[j], .5f * v[j]);
        q[0] = 1;
        Vec negative = v;
        for (auto& f : negative) f = -f;
        delta_head(q, k, negative, .25f, .5f, a, b, y, scratch, stats);
        for (Index j = 0; j < d; ++j) {
            EQ(y[j], -.0625f * v[j]);
            EQ(b[j], y[j]);
        }
        EQ(stats.tiles, 2 * ((d + width - 1) / width));
        EQ(stats.state_read_bytes, 2u * d * d * 4);
        EQ(stats.state_written_bytes, stats.state_read_bytes);
        rejects<std::invalid_argument>([&] { delta_head(q,k,v,1,1,a,a,y,scratch,stats); });
        rejects<std::invalid_argument>([&] { delta_head(q,k,v,1,1,a,b,y,{},stats); });
        rejects<std::invalid_argument>([&] { delta_head(q,k,v,2,1,a,b,y,scratch,stats); });
    }
    Vec zero(d);
    l2(zero, true);
    EQ(zero[0], 0.0f);
    zero[0] = 3;
    zero[1] = 4;
    l2(zero, true);
    close(zero[0], 3 / std::sqrt(25.000001 * 128));
    close(zero[1], 4 / std::sqrt(25.000001 * 128));
    Vec x(full_width);
    x[0] = 1; x[32] = 2; x[64] = 7; x[255] = -3;
    rotate(x, 1);
    close(x[0], std::cos(1.) - 2 * std::sin(1.));
    close(x[32], std::sin(1.) + 2 * std::cos(1.));
    EQ(x[64], 7.0f);
    EQ(x[255], -3.0f);
    rejects<std::invalid_argument>([&] { rotate(zero, 1); });
}

void linear() {
    rejects<std::invalid_argument>([] { LinearBlock bad(0); });
    rejects<std::invalid_argument>([] { LinearBlock bad(129); });
    Vec qkv(channels * hidden), z(projected * hidden), a(linear_heads * hidden);
    Vec b(a.size()), conv(4 * channels), bias(linear_heads), log_a(linear_heads);
    Vec gain(linear_width, 1), out(hidden * projected), x(hidden);
    for (Index r = 0; r < channels; ++r) {
        qkv[r * hidden] = float(1 + r % 5) / 16;
        for (Index i = 0; i < 4; ++i) conv[4 * r + i] = float(i + 1) / 8;
    }
    for (Index r = 0; r < projected; ++r) z[r * hidden] = float(1 + r % 7) / 16;
    for (Index r = 0; r < hidden; ++r) out[r * projected + 2*r] = 1;
    LinearWeights w{qkv, z, a, b, conv, bias, log_a, gain, out};
    LinearBlock tiled(17), whole(128);
    x[0] = 1;
    const auto first = tiled.step(x, w);
    equal_view(first.output, whole.step(x, w).output);
    CHECK(first.output[0] > 0);
    EQ(tiled.past(), 1u);
    EQ(tiled.traffic().tiles, 16u * 8);
    EQ(tiled.traffic().history_written_bytes, 3u * channels * 4);
    EQ(tiled.traffic().state_written_bytes, 1u << 20);
    Vec state(tiled.state().begin(), tiled.state().end());
    Vec history(tiled.history().begin(), tiled.history().end());
    x[0] = -8;
    for (auto fault : {Fault{Fault::Site::history}, Fault{Fault::Site::tile, 1},
                       Fault{Fault::Site::tile, 73}, Fault{Fault::Site::tile, 128},
                       Fault{Fault::Site::commit}}) {
        rejects<Injected>([&] { tiled.step(x, w, fault); });
        EQ(tiled.past(), 1u);
        equal_view(state, tiled.state());
        equal_view(history, tiled.history());
    }
    EQ(tiled.traffic().aborted, 5u);
    x[0] = std::numeric_limits<float>::infinity();
    rejects<std::domain_error>([&] { tiled.step(x, w); });
    equal_view(state, tiled.state());
    rejects<std::invalid_argument>([&] { tiled.step(x, w, {Fault::Site::tile, 129}); });
    for (float u : {2.0f, 3.0f, 4.0f}) {
        x[0] = u;
        auto expected = whole.step(x, w), actual = tiled.step(x, w);
        equal_view(actual.output, expected.output);
        equal_view(actual.heads, expected.heads);
        equal_view(tiled.history(), whole.history());
        equal_view(tiled.state(), whole.state());
    }
    EQ(tiled.past(), 4u);
    for (Index t = 0; t < 3; ++t)
        for (Index i = 0; i < channels; ++i)
            EQ(tiled.history()[t * channels + i], float(t + 2) * qkv[i * hidden]);
}

void layer() {
    Vec x(hidden), gain(hidden), gate(intermediate * hidden), up(intermediate * hidden);
    Vec down(hidden * intermediate);
    x[0] = 1;
    gate[0] = up[0] = 1.0f / 32;
    down[0] = 2;
    const LayerWeights mlp{gain, gain, gate, up, down};
    Projections stats;
    auto pending = [&](auto& block, const auto& w, auto verify) {
        auto run = [&](Ticket ticket) { return layer_step(block, x, w, mlp, stats, {}, ticket); };
        auto check = [&](Ticket id) {
            EQ(block.past(), 1u);
            CHECK(block.pending(id));
            CHECK(!block.pending(id - 1));
            CHECK(!block.pending(0));
            rejects<std::invalid_argument>([&] { block.publish(id - 1); });
            rejects<std::invalid_argument>([&] { block.discard(id + 1); });
            rejects<std::invalid_argument>([&] { (void)run(0); });
            rejects<std::invalid_argument>([&] { (void)run(id + 1); });
            verify();
        };
        rejects<Injected>([&] {
            (void)layer_step(block, x, w, mlp, stats, {Fault::Site::commit}, 2);
        });
        CHECK(!block.pending(2));
        rejects<std::invalid_argument>([&] { (void)run(2); });
        auto staged = run(3);
        check(3);
        block.discard(3);
        verify();
        rejects<std::invalid_argument>([&] { block.publish(3); });
        rejects<std::invalid_argument>([&] { (void)run(3); });
        auto retry = run(4);
        check(4);
        equal_view(staged.output, retry.output);
        block.publish(4);
        EQ(block.past(), 2u);
        rejects<std::invalid_argument>([&] { block.discard(4); });
        rejects<std::invalid_argument>([&] { block.publish(0); });
        return retry;
    };
    auto check_mlp = [&](const LayerResult& r) {
        const double a = 1.0 / std::sqrt(1.0 / 1024 + 1e-6);
        close(r.hidden_states[0], a);
        close(r.post_norm[0], a);
        EQ(r.residual[0], 1.0f);
        const auto product = (a / 32) * (a / 32) / (1 + std::exp(-a / 32));
        close(r.product[0], product);
        close(r.output[0], 1 + 2 * product);
        for (Index i = 1; i < hidden; ++i) EQ(r.output[i], 0.0f);
    };
    {
        Vec qkv(channels * hidden), z(projected * hidden), a(linear_heads * hidden);
        Vec conv(4 * channels), bias(linear_heads), norm(linear_width, 1), proj(hidden * projected);
        for (Index i = 0; i < channels; ++i) {
            qkv[i * hidden] = 1.0f / 32;
            conv[4 * i + 3] = 1;
        }
        LinearWeights w{qkv, z, a, a, conv, bias, bias, norm, proj};
        LinearBlock block(17), fresh(32);
        check_mlp(layer_step(block, x, w, mlp, stats));
        (void)layer_step(fresh, x, w, mlp, stats);
        const Vec state(block.state().begin(), block.state().end());
        const Vec history(block.history().begin(), block.history().end());
        // Fail in the last tile of the MLP, after every recurrent tile was
        // written to the inactive bank. The old version must remain intact.
        down.back() = std::numeric_limits<float>::infinity();
        rejects<std::domain_error>([&] { (void)layer_step(block, x, w, mlp, stats); });
        EQ(block.past(), 1u);
        EQ(block.traffic().aborted, 1u);
        equal_view(block.state(), state);
        equal_view(block.history(), history);
        down.back() = 0;
        auto retry = pending(block, w, [&] {
            equal_view(block.state(), state);
            equal_view(block.history(), history);
        });
        auto target = layer_step(fresh, x, w, mlp, stats);
        equal_view(retry.output, target.output);
        equal_view(block.state(), fresh.state());
        equal_view(block.history(), fresh.history());
    }
    {
        Vec qg(2 * projected * hidden), k(kv_width * hidden), g(full_width), o(hidden * projected);
        k[0] = 1;
        FullWeights w{qg, k, k, g, g, o};
        FullBlock block(2);
        check_mlp(layer_step(block, x, w, mlp, stats));
        const Vec prior(block.values().begin(), block.values().end());
        gate[0] = std::numeric_limits<float>::max();
        rejects<std::domain_error>([&] { (void)layer_step(block, x, w, mlp, stats); });
        EQ(block.past(), 1u);
        equal_view(block.values(), prior);
        gate[0] = 1.0f / 32;
        check_mlp(pending(block, w, [&] {
            equal_view(block.values(), prior);
            EQ(block.keys().size(), kv_width);
        }));
        EQ(block.traffic().kv_cleared_bytes, 2 * kv_width * sizeof(float));
        EQ(block.past(), 2u);
    }
    EQ(stats.maximum_bytes, 65536u);
    Vec rows(hidden * 16), scores(16);
    rows[0] = 3;
    final_norm(x, gain);
    logits(scores, rows, x, stats);
    EQ(scores[0], x[0] * 3);
    rejects<std::invalid_argument>([&] { logits(scores, rows, Input(x).first(8), stats); });
}

void full() {
    Vec qg(2 * projected * hidden), k(kv_width * hidden), v(k.size());
    Vec gain(full_width), out(hidden * projected), x(hidden);
    for (Index h = 0; h < full_heads; ++h)
        for (Index j = 0; j < full_width; ++j)
            qg[((2*h + 1)*full_width + j)*hidden] = float(h) - 4;
    for (Index i = 0; i < kv_width; ++i) v[i * hidden] = float(i / full_width + 1);
    for (Index i = 0; i < hidden; ++i) out[i * projected + 2*i] = 1;
    FullWeights w{qg, k, v, gain, gain, out};
    FullBlock block(2);
    x[0] = 1;
    block.step(x, w, false, [&](const Result&) {
        rejects<std::invalid_argument>([&] { block.step(x, w); });
    });
    x[0] = -7;
    rejects<Injected>([&] { block.step(x, w, true); });
    EQ(block.past(), 1u);
    EQ(block.keys().size(), kv_width);
    x[0] = 3;
    auto second = block.step(x, w);
    for (Index i = 0; i < projected; ++i) {
        const auto h = i / full_width;
        const double expected = 2. * (h / 4 + 1) / (1 + std::exp(-3. * (double(h)-4.)));
        close(second.heads[i], expected);
        if (!(i % 2)) EQ(second.output[i / 2], second.heads[i]);
    }
    EQ(block.past(), 2u);
    rejects<std::invalid_argument>([&] { block.step(x, w); });
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 2) return 2;
        const std::string_view name = argv[1];
        if (name == "recurrence") recurrence();
        else if (name == "transaction") linear();
        else if (name == "full") full();
        else if (name == "layer") layer();
        else return 2;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
