#include "check.hpp"
#include "siant/session.hpp"

#include <algorithm>
#include <cmath>
#include <iostream>

namespace test {
using namespace siant;
using namespace siant::llama;

namespace {
struct Trial {
    Inference run;
    std::vector<Step> steps;
    Trial(const Layout& layout, const Prompt& prompt, bool numeric, Hardware hw = {}) {
        run = infer(layout, hw, {}, numeric, prompt,
                    [&](Step&& s) { steps.emplace_back(std::move(s)); });
        if (run.status != Status::ok && !steps.empty()) {
            const auto& step = steps.back();
            auto id = step.schedule.failed_batch;
            std::cerr << "position " << step.program.position << " failed batch " << id;
            if (id) {
                const auto& m = step.program.marks[id - 1];
                std::cerr << " in " << m.stage << " " << m.tensor;
                auto& tx = step.schedule.transactions[id - 1];
                if (tx.reply) std::cerr << " record " << tx.reply->failed << " detail " << tx.reply->detail;
            }
            std::cerr << '\n';
        }
        EQ(run.status, Status::ok);
        EQ(run.past, steps.size());
        CHECK(!steps.empty());
        for (Size i = 0; i < steps.size(); ++i) {
            const auto& step = steps[i];
            EQ(step.past_after, i + 1);
            EQ(step.start_ns, i ? steps[i - 1].end_ns : 0);
            EQ(step.host_read->end, step.end_ns);
            EQ(step.host_read->start, step.start_ns + step.schedule.elapsed);
            EQ(step.host_read->end - step.host_read->start, 1100u);
            EQ(step.logits.size(), numeric ? 64u : 0u);
            EQ(step.checkpoints.size(), numeric ? 2u : 0u);
        }
        EQ(run.elapsed, steps.back().end_ns);
    }
};

void same_trace(const Trial& full, const Trial& replay) {
    EQ(full.run.elapsed, replay.run.elapsed);
    CHECK(full.run.input_ids == replay.run.input_ids);
    for (Size i = 0; i < full.steps.size(); ++i) {
        const auto& a = full.steps[i].schedule.transactions;
        const auto& b = replay.steps[i].schedule.transactions;
        EQ(a.size(), b.size());
        for (Size j = 0; j < a.size(); ++j) {
            CHECK(a[j].request == b[j].request);
            CHECK(a[j].response == b[j].response);
            EQ(a[j].start_ns, b[j].start_ns);
            EQ(a[j].end_ns, b[j].end_ns);
            CHECK(a[j].events == b[j].events);
        }
    }
}
} // namespace

void tiny_zero() {
    Prompt prompt{{2, 5, 7}, {}, {7, 7}, 2, {}};
    for (auto nodes : {1u, 4u}) {
        const auto layout = make_layout(tiny("tiny-zero"), {nodes, 2, 16}, {});
        Trial full(layout, prompt, true);
        CHECK(full.run.generated_ids == std::vector<Size>({7, 7}));
        CHECK(full.run.input_ids == std::vector<Size>({2, 5, 7, 7}));
        EQ(full.run.past, 4u);
        EQ(full.run.stop_reason, "max_new_tokens");
        EQ(full.run.token_times.front(), full.steps[2].end_ns);
        const auto& final = full.steps.back();
        const auto logit = 1.0f / std::sqrt(1.0f / 32 + .00001f);
        EQ(final.logits[7], logit);
        EQ(final.logits[39], -logit);
        for (const auto& step : full.steps) {
            for (const auto& layer : step.checkpoints) {
                for (auto tensor : {&layer.k, &layer.v, &layer.q, &layer.heads})
                    CHECK(std::all_of(tensor->begin(), tensor->end(), [](float x) { return x == 0; }));
                CHECK(layer.x == layer.h);
                EQ(layer.x[step.program.input_id], 1.0f);
            }
        }
        Trial replay(layout, prompt, false);
        CHECK(replay.run.generated_ids.empty());
        CHECK(replay.run.replayed_ids == prompt.replay_ids);
        same_trace(full, replay);
        std::cout << nodes << " nodes, zero " << full.run.elapsed << " ns\n";
    }
}

void tiny_dense() {
    Prompt prompt{{2, 5, 7}, {1, 9}, {}, 0, {}};
    for (auto precision : {Precision::f32, Precision::w8a8, Precision::w4a8}) {
        const auto shape = tiny("tiny-dense", precision);
        const auto layout = make_layout(shape, {4, 2, 16}, {});
        const Trial full(layout, prompt, true);
        EQ(full.run.past, 5u);
        EQ(full.run.stop_reason, "prefix_complete");
        CHECK(full.run.generated_ids.empty());
        const Trial serial(make_layout(shape, {1, 1, 5}, {}), prompt, true);
        for (Size i = 0; i < 5; ++i) {
            const auto& a = full.steps[i];
            const auto& b = serial.steps[i];
            CHECK(a.logits == b.logits);
            for (Size l = 0; l < 2; ++l) {
                const auto& x = a.checkpoints[l];
                const auto& y = b.checkpoints[l];
                CHECK(x.q == y.q && x.q_rope == y.q_rope && x.k == y.k && x.v == y.v);
                CHECK(x.heads == y.heads && x.h == y.h && x.x == y.x);
            }
        }
        // Independent full-prefix reference vector, used only for validation.
        const std::array<Size, 5> expected{27, 5, 7, 1, 9};
        for (Size i = 0; i < 5; ++i) EQ(greedy(full.steps[i].logits), expected[i]);
        const auto& logits = full.steps.back().logits;
        if (precision == Precision::f32) {
            CHECK(std::abs(logits[0] - .18422578743f) < 1e-5f);
            CHECK(std::abs(logits[1] - .19695918329f) < 1e-5f);
            CHECK(std::abs(logits[2] + .50855715731f) < 1e-5f);
        }
        same_trace(full, Trial(layout, prompt, false));
        std::cout << name(precision) << " 4 nodes " << full.run.elapsed << " ns, logits "
                  << logits[0] << ' ' << logits[1] << ' ' << logits[2] << '\n';
    }
}

void session() {
    const auto layout = make_layout(tiny("tiny-dense"), {4, 2, 16}, {});
    Session session(layout, {}, {}, true);
    EQ(session.start().status, Status::ok);
    EQ(session.submit(2, "prefill").schedule.status, Status::ok);
    for (bool key : {true, false}) {
        CHECK(session.valid_cache(key, 1, 1, 0));
        CHECK(!session.valid_cache(key, 1, 1, 1));
    }
    // Drop the reply to the first output FLUSH after both layers committed
    // their tentative KV rows. Replaying that exact frame must not rewrite DDR.
    const auto logits = layout.tensor("logits").region.address;
    auto failure = session.submit(5, "prefill", [&](Size, const LogicalBatch& batch) -> ReplyFilter {
        const auto& inst = batch.records.front();
        if (inst.op == Op::flush && inst.a[2] == logits)
            return [](std::uint64_t, Bytes&) { return false; };
        return {};
    });
    EQ(failure.schedule.status, Status::timeout);
    const auto& failed = failure.schedule.transactions.at(failure.schedule.failed_batch - 1);
    EQ(failed.request_frames, 3u);
    EQ(failed.instructions, 1u);
    EQ(failed.ddr_write_bytes, 64u);
    EQ(session.past(), 1u);
    CHECK(!session.ready());
    CHECK(failure.logits.empty());
    for (bool key : {true, false}) {
        for (Size l = 0; l < 2; ++l) {
            for (Size h = 0; h < 2; ++h) {
                CHECK(session.valid_cache(key, l, h, 0));
                CHECK(!session.valid_cache(key, l, h, 1));
            }
        }
    }
    bool refused = false;
    try { session.submit(5, "prefill"); }
    catch (const std::logic_error&) { refused = true; }
    CHECK(refused);
    Session fresh(layout, {}, {}, false);
    EQ(fresh.start().status, Status::ok);
    CHECK(!fresh.valid_cache(true, 1, 1, 0));
    EQ(fresh.submit(2, "prefill").schedule.status, Status::ok);
    EQ(fresh.submit(5, "prefill").schedule.status, Status::ok);
    EQ(fresh.past(), 2u);
    std::array<float, 10> tied{};
    tied[9] = tied[2] = 5;
    EQ(greedy(tied), 2u);
    Trial eos(make_layout(tiny("tiny-zero"), {}, {}), {{7}, {}, {}, 4, 7}, true);
    EQ(eos.run.stop_reason, "eos");
    EQ(eos.run.past, 1u);
    CHECK(eos.run.generated_ids == std::vector<Size>{7});
    auto small = make_layout(tiny("tiny-zero"), {}, {});
    Trial replay(small, {{7}, {}, {7}, 4, 7}, false);
    EQ(replay.run.stop_reason, "eos");
    same_trace(eos, replay);
    for (auto ids : std::vector<std::vector<Size>>{{}, {1}, {7, 2}, {1, 2, 3, 4, 7}}) {
        bool invalid = false;
        try { (void)infer(small, {}, {}, false, {{7}, {}, ids, 4, 7}, {}); }
        catch (const std::invalid_argument&) { invalid = true; }
        CHECK(invalid);
    }
}
} // namespace test
