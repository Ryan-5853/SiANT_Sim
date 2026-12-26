#include "kernel_fixture.hpp"
#include "siant/cluster.hpp"
#include "siant/llama.hpp"

namespace test {
namespace {
// OPERATORS §8.1. A contiguous group of three query heads shares one
// KV head. Zero keys give equal probabilities even for distinct queries.
void grouped_queries(bool numeric) {
    KernelFixture f(numeric);
    llama::Model model;
    model.heads = 6;
    model.kv_heads = 2;
    model.dim = 2;
    model.hidden = model.dim * model.heads;
    const auto group = model.group();
    EQ(group, 3u);
    constexpr auto queries = axi, keys = axi + 128, values = axi + 256;
    constexpr auto state = dtcm, first = dtcm + 256, second = dtcm + 384;
    for (unsigned h = 0; h < model.heads; ++h)
        f.floats(queries + h * 8, {float(h + 1), -float(h + 1)});
    f.floats(keys, {0, 0, 0, 0, 0, 0, 0, 0});
    f.floats(values, {1, 1});
    f.floats(values + 16, {2, 2});
    for (unsigned p = 0; p < 2; ++p) {
        if (p) {
            f.floats(values + 8, {3, 3});
            f.floats(values + 24, {8, 8});
        }
        for (unsigned h = 0; h < model.heads; ++h) {
            const auto slot = state + 16 * h, cache = 16 * (h / group);
            const auto result = (p ? second : first) + 8 * h;
            auto tx = f.send({{Op::att_step, {slot, queries + 8 * h, keys + cache, values + cache,
                                              p + 1, model.dim, bits(1)}, 1, 8},
                              {Op::att_end, {result, slot, model.dim}, 1}});
            EQ(tx.macs, 4u * (p + 1));
            CHECK(f.mem.readable({result, 8}));
            CHECK(f.mcu.attention_empty());
        }
        if (numeric) {
            f.expect(first, {1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2});
            if (p) f.expect(second, {2, 2, 2, 2, 2, 2, 5, 5, 5, 5, 5, 5});
        }
    }
    for (auto invalid : {0u, 4u, 7u}) {
        model.kv_heads = invalid;
        bool rejected = false;
        try { (void)model.group(); } catch (const std::invalid_argument&) { rejected = true; }
        CHECK(rejected);
    }
}
} // namespace

void attention() {
    grouped_queries(true);
    grouped_queries(false);
    constexpr auto q = axi, k = axi + 64, v = axi + 128, a = dtcm, d = dtcm + 128;
    const Instruction whole{Op::att_step, {a, q, k, v, 2, 2, bits(1)}, 1, 8};
    const Instruction first{Op::att_step, {a, q, k, v, 1, 2, bits(1)}, 1, 8};
    const Instruction last{Op::att_step, {a, q, k+8, v+8, 1, 2, bits(1)}, 1};
    const Instruction end{Op::att_end, {d, a, 2}, 1};
    EQ(cycles(whole, {}), 244u);
    for (bool numeric : {true, false}) {
        KernelFixture f(numeric);
        f.floats(q, {1, 0});
        f.floats(k, {0, 0, std::log(3.f), 0});
        f.floats(v, {2, 4, 6, 0});
        std::array<Endpoint*, 1> nodes{&f.mcu};
        std::vector<LogicalBatch> plan{{0, {first}, {}}, {0, {last}, {}}, {0, {{Op::nop}}, {}}};
        auto partial = run_cluster(nodes, plan, {}, {});
        EQ(partial.status, Status::ok);
        finish_cluster(partial, nodes, f.fabric.windows());
        EQ(partial.status, Status::plan);
        EQ(partial.issues.size(), 1u);
        const auto& issue = partial.issues[0];
        EQ(issue.reason, "unfinished_attention");
        EQ(issue.last_holder, 2u);
        CHECK(issue.holder == partial.transactions[1].route);
        EQ(issue.attention_state.value(), a);
        plan = {{0, {end}, {}}};
        auto closed = run_cluster(nodes, plan, {}, {});
        finish_cluster(closed, nodes, f.fabric.windows());
        EQ(closed.status, Status::ok);
        CHECK(f.mcu.attention_empty());
    }
    for (bool numeric : {true, false}) {
        KernelFixture f(numeric);
        f.floats(q, {1, 0});
        f.floats(k, {0, 0, std::log(3.f), 0});
        f.floats(v, {2, 4, 6, 0});
        auto together = f.send({whole, end});
        EQ(together.macs, 8u);
        CHECK(f.mcu.attention_empty());
        CHECK(f.mem.readable({d, 8}));
        Bytes result;
        if (numeric) {
            f.expect(d, {5, 1});
            auto r = f.mem.observe({d, 8});
            result.assign(r.begin(), r.end());
        }
        // Ended state, even with initialized bytes, is not a live query.
        f.send({last}, Status::hazard);
        f.send({end}, Status::hazard);
        f.send({first, first}, Status::hazard);
        CHECK(f.mcu.attention_empty());
        f.send({first});
        CHECK(!f.mcu.attention_empty());
        if (numeric) f.expect(a, {0, 1, 2, 4});
        f.send({first}, Status::hazard);
        f.send({{Op::fill, {q, 1, 0}}}, Status::hazard);
        f.send({{Op::copy, {d, a, 4}}}, Status::hazard);
        f.send({{Op::att_step, {a, q, k, v, 1, 1, bits(1)}, 1}}, Status::hazard);
        f.send({{Op::att_step, {a, v, k, v, 1, 2, bits(1)}, 1}}, Status::hazard);
        f.send({{Op::att_step, {a, q, k, v, 1, 2, bits(.5f)}, 1}}, Status::hazard);
        f.send({{Op::att_end, {a+4, a, 2}, 1}}, Status::hazard);
        f.send({{Op::att_end, {d, a, 1}, 1}}, Status::hazard);
        f.send({last, end});
        CHECK(f.mcu.attention_empty());
        if (numeric) {
            auto r = f.mem.observe({d, 8});
            CHECK(std::equal(r.begin(), r.end(), result.begin(), result.end()));
        }
        f.send({{Op::att_step, {a, q, k, v, 0, 2, bits(1)}, 1, 8}}, Status::shape);
        f.send({{Op::att_step, {a, q, k, v, 1, 2, bits(1)}, 1, 1}}, Status::format);
        f.send({{Op::att_step, {a, q, k, v, 1, UINT32_MAX, bits(1)}, 1, 8}}, Status::range);
        f.send({first});
        EQ(f.link.reset(2).status, Status::ok);
        CHECK(f.mcu.attention_empty());
        f.send({last}, Status::hazard);
    }
    KernelFixture f;
    f.floats(q, {1, 0});
    f.floats(k, {0, 0});
    f.floats(v, {1, std::numeric_limits<float>::quiet_NaN()});
    auto tx = f.send({first}, Status::numeric);
    EQ(tx.reply->detail, 1u);
    CHECK(!f.mem.readable({a, 4}));
}
} // namespace test
