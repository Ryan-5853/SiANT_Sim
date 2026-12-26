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
    Trial eos_in_prompt(small, {{7, 0, 7}, {}, {}, 4, 7}, true);
    EQ(eos_in_prompt.run.past, 3u);
    EQ(eos_in_prompt.run.generated_ids.size(), 1u);
    Prompt last;
    last.prompt_ids.resize(small.model.capacity, 0);
    last.max_new_tokens = 1;
    Trial end(small, last, true);
    EQ(end.run.past, small.model.capacity);
    EQ(end.run.generated_ids.size(), 1u);
    last.max_new_tokens = 2;
    bool exceeded = false;
    try { (void)infer(small, {}, {}, true, last, {}); }
    catch (const std::invalid_argument&) { exceeded = true; }
    CHECK(exceeded);
    for (auto ids : std::vector<std::vector<Size>>{{}, {1}, {7, 2}, {1, 2, 3, 4, 7}}) {
        bool invalid = false;
        try { (void)infer(small, {}, {}, false, {{7}, {}, ids, 4, 7}, {}); }
        catch (const std::invalid_argument&) { invalid = true; }
        CHECK(invalid);
    }
}

void decoder_schedule() {
    const Prompt prefix{{2, 5, 7}, {1, 9}, {}, 0, {}};
    for (auto precision : {Precision::f32, Precision::w8a8, Precision::w4a8}) {
        const auto model = tiny("tiny-dense", precision);
        Trial baseline(make_layout(model, {4, 2, 5}, {}), prefix, true);
        auto compare = [&](const Trial& trial) {
            EQ(trial.steps.size(), baseline.steps.size());
            for (Size i = 0; i < trial.steps.size(); ++i) {
                const auto& a = baseline.steps[i];
                const auto& b = trial.steps[i];
                CHECK(a.logits == b.logits);
                for (Size l = 0; l < model.layers; ++l) {
                    const auto& x = a.checkpoints[l];
                    const auto& y = b.checkpoints[l];
                    CHECK(x.q == y.q && x.q_rope == y.q_rope && x.k == y.k && x.v == y.v);
                    CHECK(x.heads == y.heads && x.h == y.h && x.x == y.x);
                }
            }
        };
        Trial serial(make_layout(model, {4, 2, 5, Strategy::serial}, {}), prefix, true);
        compare(serial);
        CHECK(serial.run.elapsed > baseline.run.elapsed);
        for (auto windows : {1u, 2u}) {
            auto sync = make_layout(model, {4, 2, 5, Strategy::batched, windows}, {});
            auto async = make_layout(model, {4, 2, 5, Strategy::pipeline, windows}, {});
            Trial batched(sync, prefix, true), piped(async, prefix, true);
            compare(batched);
            compare(piped);
            same_trace(piped, Trial(async, prefix, false));
            CHECK(piped.steps.front().program.batches.size() < baseline.steps.front().program.batches.size());
            Size started = 0, waited = 0, second = 0;
            for (const auto& step : piped.steps) {
                for (const auto& batch : step.program.batches) {
                    bool busy = false;
                    for (const auto& inst : batch.records) {
                        if (inst.op == Op::prefetch && inst.a[0] >= 4) ++second;
                        if (inst.op == Op::load_async) {
                            EQ(inst.a[4], 1u);
                            CHECK(!busy);
                            busy = true;
                            ++started;
                        } else if (inst.op == Op::wait) {
                            EQ(inst.a[0], 1u);
                            CHECK(busy);
                            busy = false;
                            ++waited;
                        }
                    }
                    CHECK(!busy);
                }
            }
            CHECK(started > 0);
            EQ(waited, started);
            EQ(second != 0, windows == 2);
        }
    }
    auto rejects = [](Options options, Hardware hw) {
        try { (void)make_layout(smollm2(Precision::w4a8), options, hw); }
        catch (const std::invalid_argument&) { return true; }
        return false;
    };
    CHECK(rejects({8, 128, 128, Strategy::pipeline, 2}, {}));
    CHECK(rejects({4, 128, 128, Strategy::serial, 2}, {}));
    Hardware hw;
    hw.records = 4;
    CHECK(rejects({4, 128, 128, Strategy::pipeline, 2}, hw));
    hw.records = 5;
    CHECK(!rejects({4, 128, 128, Strategy::pipeline, 2}, hw));
    hw.pools.axi_bytes = 196608;
    CHECK(rejects({4, 128, 128, Strategy::pipeline, 2}, hw));
}

void paired_schedule() {
    const Prompt prefix{{2, 5, 7}, {1, 9}, {}, 0, {}};
    for (auto precision : {Precision::f32, Precision::w8a8, Precision::w4a8}) {
        const auto model = tiny("tiny-dense", precision);
        Trial baseline(make_layout(model, {4, 2, 3, Strategy::pipeline, 2}, {}), prefix, true);
        for (auto nodes : {2u, 4u}) {
            Hardware hw;
            hw.records = precision == Precision::f32 ? 6 : precision == Precision::w8a8 ? 8 : 10;
            const Options opts{nodes, 2, 3, Strategy::paired, 2, NormPolicy::resident};
            const auto layout = make_layout(model, opts, hw);
            Trial trial(layout, prefix, true, hw);
            same_trace(trial, Trial(layout, prefix, false, hw));
            Size double_load = 0, max_seen = 0;
            for (Size p = 0; p < trial.steps.size(); ++p) {
                const auto& ref = baseline.steps.at(p);
                const auto& step = trial.steps[p];
                CHECK(ref.logits == step.logits);
                for (Size l = 0; l < model.layers; ++l) {
                    const auto& x = ref.checkpoints[l];
                    const auto& y = step.checkpoints[l];
                    CHECK(x.q == y.q && x.k == y.k && x.v == y.v && x.q_rope == y.q_rope);
                    CHECK(x.heads == y.heads && x.h == y.h && x.x == y.x);
                }
                const auto& plan = step.program;
                Size p_loads = 0;
                for (Size j = 0; j < plan.batches.size(); ++j) {
                    const auto& b = plan.batches[j];
                    const auto& mark = plan.marks[j];
                    if (b.endpoint >= 128) continue;
                    const bool kv = mark.stage == "k_proj" || mark.stage == "v_proj";
                    if (kv || mark.stage == "gate_proj" || mark.stage == "up_proj")
                        EQ(b.endpoint < nodes / 2, mark.stage == "k_proj" || mark.stage == "gate_proj");
                    CHECK(b.records.size() <= hw.records);
                    max_seen = std::max(max_seen, static_cast<Size>(b.records.size()));
                    Size used = 0, starts = 0;
                    bool live = false;
                    for (const auto& inst : b.records) {
                        if (is_dma(inst.op)) {
                            const auto window = inst.a[1];
                            CHECK(window < 2 * nodes && window % nodes == b.endpoint);
                            CHECK(!(used & (1u << window)));
                            used |= 1u << window;
                            if (is_load(inst.op) && inst.a[0] == layout.local("P").address) ++p_loads;
                        }
                        if (kv) {
                            CHECK(inst.op != Op::quantize);
                            CHECK(!is_load(inst.op) || inst.a[0] != layout.local("X").address);
                        }
                        if (inst.op == Op::load_async) {
                            CHECK(!live);
                            live = true;
                            ++starts;
                            EQ(inst.a[4], 1u);
                        } else if (inst.op == Op::wait) {
                            CHECK(live);
                            live = false;
                            EQ(inst.a[0], 1u);
                        }
                    }
                    CHECK(!live);
                    if (starts == 2) ++double_load;
                }
                EQ(p_loads, 2u);
            }
            EQ(max_seen, hw.records);
            CHECK(double_load > 0);
            --hw.records;
            bool refused = false;
            try { (void)make_layout(model, opts, hw); }
            catch (const std::invalid_argument&) { refused = true; }
            CHECK(refused);
        }
    }
    const auto shape = tiny("tiny-dense", Precision::w8a8);
    for (auto options : {Options{1, 2, 3, Strategy::paired, 2},
                         Options{3, 2, 3, Strategy::paired, 2},
                         Options{4, 2, 3, Strategy::paired, 1},
                         Options{8, 2, 3, Strategy::paired, 2}}) {
        Hardware hw;
        hw.storage.windows = 16;
        bool refused = false;
        try { (void)make_layout(shape, options, hw); }
        catch (const std::invalid_argument&) { refused = true; }
        CHECK(refused);
    }
    const auto layout = make_layout(shape, {4, 2, 3, Strategy::paired, 2}, {});
    Session session(layout, {}, {}, true);
    CHECK(session.committed(layout.tensor("rope").region).empty());
    EQ(session.start().status, Status::ok);
    CHECK(!session.committed(layout.tensor("rope").region).empty());
    const auto is_double = [](const LogicalBatch& b) {
        return std::count_if(b.records.begin(), b.records.end(), [](const auto& i) {
            return i.op == Op::load_async;
        }) == 2;
    };
    auto recovered = session.submit(2, "prefill", [&](Size, const LogicalBatch& b) -> ReplyFilter {
        if (is_double(b)) return [](std::uint64_t attempt, Bytes&) { return attempt > 1; };
        return {};
    });
    EQ(recovered.schedule.status, Status::ok);
    EQ(greedy(recovered.logits), 27u);
    Size retries = 0;
    for (Size i = 0; i < recovered.program.batches.size(); ++i) {
        const auto& batch = recovered.program.batches[i];
        if (!is_double(batch)) continue;
        const auto& tx = recovered.schedule.transactions.at(i);
        EQ(tx.request_frames, 2u);
        EQ(tx.instructions, batch.records.size());
        Size expected = 0;
        for (const auto& op : batch.records) if (is_load(op.op)) expected += op.a[3];
        EQ(tx.data_read_bytes, expected);
        ++retries;
    }
    CHECK(retries > 0);
    auto failed = session.submit(5, "prefill", [&](Size, const LogicalBatch& b) -> ReplyFilter {
        if (is_double(b)) return [](std::uint64_t, Bytes&) { return false; };
        return {};
    });
    EQ(failed.schedule.status, Status::timeout);
    EQ(session.past(), 1u);
    CHECK(!session.ready());
    CHECK(session.committed(layout.tensor("logits").region).empty());
    CHECK(session.valid_cache(true, 0, 0, 0));
    CHECK(!session.valid_cache(true, 0, 0, 1));
}

void norm_placement() {
    const Prompt prefix{{2, 5, 7}, {1, 9}, {}, 0, {}};
    for (auto precision : {Precision::f32, Precision::w8a8, Precision::w4a8}) {
        const auto model = tiny("tiny-dense", precision);
        Options o{4, 2, 5, Strategy::pipeline, 2, NormPolicy::distributed};
        auto streamed = make_layout(model, o, {});
        o.norms = NormPolicy::resident;
        const auto kept = make_layout(model, o, {});
        EQ(kept.norm_reserved_bytes, 2u * 128u);
        EQ(kept.peak_axi - streamed.peak_axi, kept.norm_reserved_bytes);
        EQ(kept.peak_dtcm, streamed.peak_dtcm);
        Trial baseline(streamed, prefix, true), cached(kept, prefix, true);
        same_trace(cached, Trial(kept, prefix, false));
        EQ(baseline.steps[0].end_ns, cached.steps[0].end_ns);
        for (Size i = 0; i < cached.steps.size(); ++i) {
            const auto& a = baseline.steps[i];
            const auto& b = cached.steps[i];
            CHECK(a.logits == b.logits);
            for (Size l = 0; l < model.layers; ++l)
                CHECK(a.checkpoints[l].x == b.checkpoints[l].x);
            Size loads = 0;
            for (Size j = 0; j < b.program.batches.size(); ++j) {
                const auto& batch = b.program.batches[j];
                const auto& tag = b.program.marks[j].tensor;
                if (tag.empty()) continue;
                const auto& t = kept.tensor(tag);
                if (t.role != Role::norm || batch.records[0].op != Op::load) continue;
                EQ(batch.endpoint, kept.norm_owner(t));
                EQ(batch.records[0].a[0], kept.local(kept.norm_slot(t)).address);
                ++loads;
            }
            EQ(loads, i == 0 ? 5u : 0u);
        }
        // Losing the first gain's response poisons the session. A new
        // session pays the initial transfer cost, regardless of old bytes.
        Session broken(kept, {}, {}, true);
        EQ(broken.start().status, Status::ok);
        const auto gain = kept.local("resident_norm.0").address;
        auto failure = broken.submit(2, "prefill", [=](Size, const LogicalBatch& b) -> ReplyFilter {
            const auto& op = b.records[0];
            if (op.op == Op::load && op.a[0] == gain)
                return [](std::uint64_t, Bytes&) { return false; };
            return {};
        });
        EQ(failure.schedule.status, Status::timeout);
        CHECK(!broken.ready());
        EQ(broken.past(), 0u);
        const auto& dropped = failure.schedule.transactions.at(failure.schedule.failed_batch - 1);
        EQ(dropped.request_frames, 3u);
        EQ(dropped.instructions, 1u);
        EQ(dropped.data_read_bytes, 128u);
        Session recovered(kept, {}, {}, true);
        EQ(recovered.start().status, Status::ok);
        auto once = recovered.submit(2, "prefill", [=](Size, const LogicalBatch& b) -> ReplyFilter {
            const auto& op = b.records[0];
            if (op.op == Op::load && op.a[0] == gain && b.endpoint == 0)
                return [](std::uint64_t attempt, Bytes&) { return attempt > 1; };
            return {};
        });
        EQ(once.schedule.status, Status::ok);
        EQ(recovered.past(), 1u);
        CHECK(once.logits == cached.steps.front().logits);
        Size retries = 0;
        for (const auto& tx : once.schedule.transactions) if (tx.request_frames > 1) {
            EQ(tx.request_frames, 2u);
            EQ(tx.instructions, 1u);
            EQ(tx.data_read_bytes, 128u);
            ++retries;
        }
        EQ(retries, 1u);
        CHECK(recovered.submit(5, "prefill").logits == cached.steps[1].logits);
        Session fresh(kept, {}, {}, true);
        EQ(fresh.start().status, Status::ok);
        auto first = fresh.submit(2, "prefill");
        EQ(first.end_ns, cached.steps[0].end_ns);
        CHECK(first.logits == cached.steps[0].logits);
    }
}
} // namespace test
