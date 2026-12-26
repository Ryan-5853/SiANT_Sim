#include "siant/session.hpp"
#include "siant/dot.hpp"
#include "exchange.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <stdexcept>

namespace siant::llama {
Session::Session(const Layout& layout, Hardware hardware, Policy policy, bool numeric,
                 const std::filesystem::path& image)
    : layout_(layout), hw_(hardware), policy_(policy), numeric_(numeric),
      fabric_(hardware.storage, numeric), generations_(layout.options.windows()) {
    initialize(layout_, fabric_.ddr(), numeric, image);
    for (Size i = 0; i < layout.options.nodes; ++i) {
        const auto id = static_cast<std::uint8_t>(i);
        auto mcu = std::make_unique<Endpoint>(fabric_.windows(), id, hw_.pools, numeric, hw_.records);
        for (const auto& obj : layout.locals)
            if (!mcu->memory().allocate(obj.region, 32))
                throw std::invalid_argument("failed local allocation " + obj.name);
        owned_.push_back(std::move(mcu));
        owned_.push_back(std::make_unique<Endpoint>(fabric_, id));
    }
    for (const auto& endpoint : owned_) endpoints_.push_back(endpoint.get());
}

Startup Session::start(const std::function<void(const Transaction&)>& observe) {
    if (started_) throw std::logic_error("cannot restart a live or failed session");
    started_ = true;
    for (bool reset : {false, true}) {
        for (auto* ep : endpoints_) {
            Runtime link(*ep, hw_, policy_);
            auto tx = reset ? link.reset(1) : link.probe();
            if (observe) observe(tx);
            if (tx.status != Status::ok)
                return {tx.status, reset ? "reset" : "probe", std::move(tx)};
        }
    }
    ready_ = true;
    return {Status::ok, "workload", {}};
}

View Session::committed(SharedRegion region) const {
    return ready_ ? fabric_.ddr().observe(region) : View{};
}

bool Session::valid_cache(bool key, Size layer, Size head, Size position) const {
    return bool(fabric_.ddr().check(layout_.cache(key, layer, head, position, 1), false));
}

void Session::rollback() {
    ready_ = false;
    for (Size layer = 0; layer < layout_.model.layers; ++layer)
        for (Size head = 0; head < layout_.model.kv_heads; ++head)
            for (bool key : {false, true})
                if (!fabric_.ddr().discard(layout_.cache(key, layer, head, past_, 1)))
                    throw std::logic_error("invalid KV rollback address");
    for (const auto& t : layout_.tensors)
        if (t.role == Role::scratch && !fabric_.ddr().discard(t.region))
            throw std::logic_error("invalid activation rollback address");
}

void Session::capture(Step& step) const {
    // Verification snapshots never drive the device. All of these bytes
    // already reached DDR through their real STORE + FLUSH instructions.
    auto snapshot = [&](std::vector<float>& output, SharedRegion r) {
        auto bytes = fabric_.ddr().observe(r);
        if (bytes.size() != r.size) throw std::logic_error("uncommitted checkpoint");
        for (Size i = 0; i < r.size / 4; ++i) output.push_back(read_f32(bytes, i));
    };
    step.checkpoints.resize(layout_.model.layers);
    for (Size l = 0; l < layout_.model.layers; ++l) {
        auto& layer = step.checkpoints[l];
        auto field = [&](std::vector<float>& out, std::string_view id) {
            snapshot(out, layout_.tensor(layer_name(l, id)).region);
        };
        field(layer.q, "q");
        field(layer.q_rope, "q_rope");
        field(layer.heads, "heads");
        field(layer.h, "h");
        field(layer.x, "x");
        for (Size h = 0; h < layout_.model.kv_heads; ++h) {
            snapshot(layer.k, layout_.cache(true, l, h, past_, 1));
            snapshot(layer.v, layout_.cache(false, l, h, past_, 1));
        }
    }
}

Step Session::submit(Size token, std::string_view phase, const ReplyInjection& inject) {
    if (!ready_) throw std::logic_error("session is not ready");
    Step step;
    step.phase = phase;
    step.start_ns = time_;
    step.program = plan_step(layout_, hw_, past_, token, generations_);
    for (const auto& t : layout_.tensors)
        if (t.role == Role::scratch && !fabric_.ddr().discard(t.region))
            throw std::logic_error("cannot invalidate activation");
    auto& run = step.schedule;
    run = run_cluster(endpoints_, step.program.batches, hw_, policy_, &history_, inject);
    time_ = plus_ns(time_, run.elapsed);
    if (run.status == Status::ok) {
        if (!fabric_.windows().idle() ||
            std::any_of(endpoints_.begin(), endpoints_.end(), [](const auto* ep) {
                return ep->busy() || ep->state() != State::ready || !ep->events_empty() ||
                       !ep->attention_empty();
            })) run.status = Status::plan;
        for (const auto& t : layout_.tensors)
            if (t.role == Role::scratch && !fabric_.ddr().check(t.region, false))
                run.status = Status::plan;
        for (Size l = 0; l < layout_.model.layers; ++l)
            for (Size h = 0; h < layout_.model.kv_heads; ++h)
                if (!valid_cache(true, l, h, past_) || !valid_cache(false, l, h, past_))
                    run.status = Status::plan;
    }
    if (run.status == Status::ok) {
        // At this barrier all physical queues are drained. The Host reads
        // the complete contiguous logits once from the same DDR server,
        // retaining its direction into the next token.
        const auto logits = layout_.tensor("logits").region;
        auto& last = history_.shared.data_write;
        const auto duration = detail::service(hw_.ddr, logits.size, false, last);
        step.host_read = Slot{time_, time_, plus_ns(time_, duration)};
        time_ = step.host_read->end;
        last = false;
        if (numeric_) {
            const auto bytes = fabric_.ddr().observe(logits);
            step.logits.reserve(logits.size / 4);
            for (Size i = 0; i < logits.size / 4; ++i) {
                const auto score = read_f32(bytes, i);
                if (!std::isfinite(score)) {
                    run.status = Status::numeric;
                    break;
                }
                step.logits.push_back(score);
            }
            if (run.status == Status::ok) capture(step);
        }
    }
    if (run.status == Status::ok) {
        ++past_;
        generations_ = step.program.generations;
    } else {
        rollback();
        step.logits.clear();
    }
    step.end_ns = time_;
    step.past_after = past_;
    return step;
}

Size greedy(std::span<const float> logits) {
    if (logits.empty() || logits.size() > UINT32_MAX)
        throw std::invalid_argument("invalid vocabulary");
    Size best = 0;
    for (Size i = 0; i < logits.size(); ++i) {
        if (!std::isfinite(logits[i])) throw std::invalid_argument("nonfinite logit");
        if (logits[i] > logits[best]) best = i;
    }
    return best;
}

Inference infer(const Layout& layout, Hardware hw, Policy policy, bool numeric,
                const Prompt& prompt, const Observer& observe, const std::filesystem::path& image) {
    const auto& model = layout.model;
    const auto generated = prompt.max_new_tokens;
    if (prompt.prompt_ids.empty() || prompt.prompt_ids.size() > model.capacity ||
        prompt.forced_ids.size() > model.capacity - prompt.prompt_ids.size())
        throw std::invalid_argument("empty prompt or context limit exceeded");
    const auto prefix = prompt.prompt_ids.size() + prompt.forced_ids.size();
    if (generated > model.capacity - prefix + 1)
        throw std::invalid_argument("generation exceeds context");
    if (prompt.eos && *prompt.eos >= model.vocabulary)
        throw std::invalid_argument("EOS out of vocabulary");
    if (!numeric || !prompt.replay_ids.empty()) {
        const auto& replay = prompt.replay_ids;
        const bool ended = !replay.empty() && prompt.eos == replay.back();
        if (replay.size() > generated || (replay.size() < generated && !ended) ||
            (prompt.eos && std::find(replay.begin(), replay.end(), *prompt.eos) !=
                           replay.end() - (ended ? 1 : 0)))
            throw std::invalid_argument("replay must end at EOS or max_new_tokens");
    }
    for (const auto* ids : {&prompt.prompt_ids, &prompt.forced_ids, &prompt.replay_ids})
        for (auto token : *ids)
            if (token >= model.vocabulary) throw std::invalid_argument("token out of vocabulary");

    Inference result;
    Session session(layout, hw, policy, numeric, image);
    result.startup = session.start();
    result.status = result.startup.status;
    if (result.status != Status::ok) {
        result.stop_reason = result.startup.stage;
        result.elapsed = result.startup.failed->elapsed;
        return result;
    }
    const auto start = std::chrono::steady_clock::now();
    Size token = 0, sampled = 0;
    for (Size p = 0; ; ++p) {
        std::string_view phase = "decode";
        if (p < prompt.prompt_ids.size()) {
            token = prompt.prompt_ids[p];
            phase = "prefill";
        } else if (p < prefix) {
            token = prompt.forced_ids[p - prompt.prompt_ids.size()];
            phase = "forced";
        }
        auto step = session.submit(token, phase);
        result.input_ids.push_back(token);
        result.past = session.past();
        result.status = step.schedule.status;
        result.elapsed = step.end_ns;
        if (result.status != Status::ok) result.stop_reason = "error";
        else if (p + 1 >= prefix) {
            if (!generated) {
                result.stop_reason = "prefix_complete";
            } else {
                // The last prompt position already contains the first
                // prediction. The last sampled token has no committed KV.
                token = numeric ? greedy(step.logits) : prompt.replay_ids.at(sampled);
                (numeric ? result.generated_ids : result.replayed_ids).push_back(token);
                result.token_times.push_back(step.end_ns);
                ++sampled;
                if (prompt.eos == token) result.stop_reason = "eos";
                else if (sampled == generated) result.stop_reason = "max_new_tokens";
            }
        }
        if (observe) observe(std::move(step));
        if (!result.stop_reason.empty()) break;
    }
    const auto dt = std::chrono::steady_clock::now() - start;
    result.wall_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(dt).count();
    return result;
}
} // namespace siant::llama
