#include "siant/runtime.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
std::uint64_t cycles(const Instruction& inst, const Hardware& hw) {
    std::uint64_t axi_bytes = 0, dtcm_bytes = 0;
    auto charge = [&](std::uint32_t address, std::uint32_t n) {
        if ((address >> 24) == 1) axi_bytes += n;
        else if ((address >> 24) == 2) dtcm_bytes += n;
        else throw std::invalid_argument("unrecognized memory region");
    };
    std::uint64_t n = 0;
    switch (inst.op) {
    case Op::fill:
        n = inst.a[1];
        charge(inst.a[0], inst.a[1]);
        break;
    case Op::copy:
        n = inst.a[2];
        charge(inst.a[0], inst.a[2]);
        charge(inst.a[1], inst.a[2]);
        break;
    case Op::nop: case Op::halt: case Op::reset: case Op::report:
        break;
    default: throw std::invalid_argument("no cost model for instruction");
    }
    return hw.dispatch_cycles + std::max(n, axi_bytes + (dtcm_bytes + 3) / 4);
}

std::optional<Result> verify_reply(View raw, Route route, std::span<const Instruction> batch,
                                   Pools expected) {
    auto reply = decode_response(raw, route);
    if (!reply || batch.empty() || batch.size() > max_records) return std::nullopt;
    const bool ok = reply->status == Status::ok;
    if (ok && reply->completed != batch.size()) return std::nullopt;
    if (reply->failed != no_index) {
        if (reply->failed >= batch.size() || reply->completed > reply->failed)
            return std::nullopt;
    } else if (!ok && reply->completed) return std::nullopt;

    auto [state, epoch, next, axi_bytes, dtcm_bytes] = reply->report;
    if (ok && batch.size() == 1 && batch[0].op == Op::report) {
        if (axi_bytes != expected.axi_bytes || dtcm_bytes != expected.dtcm_bytes ||
            state > static_cast<std::uint32_t>(State::fault)) return std::nullopt;
        if (state == 0 ? (epoch || next) : (!epoch || !next)) return std::nullopt;
        if (route.epoch && (epoch != route.epoch || next != route.seq + 1 ||
                            state == static_cast<std::uint32_t>(State::running)))
            return std::nullopt;
    } else if (reply->report != std::array<std::uint32_t, 5>{}) {
        return std::nullopt;
    }
    return reply;
}

namespace {
// One stop-and-wait transaction. The MCU owns the replay cache, the Host owns
// the timeout. In particular a dropped reply is still a physical UART frame.
class Exchange {
public:
    Exchange(Endpoint& endpoint, Hardware hw, Policy policy, Route route,
             std::span<const Instruction> batch, ReplyFilter filter)
        : mcu_(endpoint), hw_(hw), policy_(policy), batch_(batch), filter_(std::move(filter)),
          key_{route.endpoint, route.seq, 0} {
        tx_.route = route;
        tx_.request = encode_request(route, batch);
    }

    Transaction run() {
        send();
        // Failure isolates the link. Success cancels only unsent work: a
        // retry already on the wire must drain before the next submission.
        while (clock_.step()) {
            if (tx_.status == Status::timeout && !tx_.reply) break;
        }
        tx_.elapsed = clock_.now();
        return std::move(tx_);
    }

private:
    Time uart(std::size_t bytes) const {
        return duration_ns(bytes * std::uint64_t{hw_.bits_per_byte}, hw_.baud);
    }

    void record(std::string_view type, std::string_view resource, Slot slot,
                std::uint64_t attempt, std::uint16_t instruction = no_index, std::uint64_t cost = 0) {
        if (policy_.trace)
            tx_.events.push_back({clock_.now(), type, resource, slot, instruction,
                                  mcu_.memory().valid_bytes(), attempt, cost});
    }

    void send() {
        const auto attempt = tx_.request_frames + 1;
        outbound_.request(clock_, key_, uart(tx_.request.size()),
            [this, attempt](Slot s) {
                ++tx_.request_frames;
                tx_.request_bytes += tx_.request.size();
                record("request_start", "uart_tx", s, attempt);
                auto deadline = plus_ns(s.start, policy_.timeout_ns);
                timer_ = clock_.post(deadline, Phase::timeout, key_, [this, s, deadline, attempt] {
                    record("timeout", "host", {s.start, s.start, deadline}, attempt);
                    if (attempt <= policy_.max_retries) {
                        retry_ = clock_.post(std::max(s.end, deadline), Phase::arbitrate, key_,
                                             [this] { send(); });
                    } else tx_.status = Status::timeout;
                });
            },
            [this, attempt](Slot s) {
                clock_.post(s.end, Phase::arrive, key_, [this, s, attempt] {
                    record("request_end", "uart_tx", s, attempt);
                    auto reception = mcu_.receive(tx_.request);
                    switch (reception.action) {
                    case Action::dispatch:
                        dispatch(attempt);
                        break;
                    case Action::reply:
                        if (!tx_.route.epoch && !tx_.route.seq &&
                            batch_.front().op == Op::report) {
                            // Side-effect-free probe also pays a dispatch fee.
                            probe(std::move(reception.reply), attempt);
                        } else {
                            respond(std::move(reception.reply), attempt);
                        }
                        break;
                    case Action::merged: record("merged", "mcu", s, attempt); break;
                    case Action::drop: record("discarded", "mcu", s, attempt); break;
                    }
                });
            });
    }

    void probe(Bytes reply, std::uint64_t attempt) {
        auto cost = cycles(batch_.front(), hw_);
        cpu_.request(clock_, key_, duration_ns(cost, hw_.clock_hz),
            [this, cost, attempt](Slot s) { record("instruction_start", "cpu", s, attempt, 0, cost); },
            [this, cost, attempt, reply = std::move(reply)](Slot s) {
                ++tx_.instructions;
                record("instruction_end", "cpu", s, attempt, 0, cost);
                respond(reply, attempt);
            });
    }

    void dispatch(std::uint64_t attempt) {
        auto key = key_;
        key.instruction = mcu_.index();
        const auto cost = cycles(mcu_.current(), hw_);
        cpu_.request(clock_, key, duration_ns(cost, hw_.clock_hz),
            [this, key, cost, attempt](Slot s) {
                record("instruction_start", "cpu", s, attempt, key.instruction, cost);
            },
            [this, key, cost, attempt](Slot s) {
                auto reply = mcu_.complete();
                ++tx_.instructions;
                record("instruction_end", "cpu", s, attempt, key.instruction, cost);
                if (mcu_.busy()) dispatch(attempt);
                else respond(std::move(reply), attempt);
            });
    }

    void respond(Bytes reply, std::uint64_t attempt) {
        const auto bytes = reply.size();
        auto duration = uart(bytes);
        inbound_.request(clock_, key_, duration,
            [this, bytes, attempt](Slot s) {
                ++tx_.response_frames;
                tx_.response_bytes += bytes;
                record("response_start", "uart_rx", s, attempt);
            },
            [this, attempt, reply = std::move(reply)](Slot s) {
                clock_.post(s.end, Phase::arrive, key_, [this, s, attempt, raw = reply]() mutable {
                    if (filter_ && !filter_(tx_.response_frames, raw)) {
                        record("response_lost", "uart_rx", s, attempt);
                        return;
                    }
                    auto result = verify_reply(raw, tx_.route, batch_, hw_.pools);
                    if (!result) {
                        record("response_invalid", "uart_rx", s, attempt);
                        return;
                    }
                    if (tx_.reply) {
                        record("response_duplicate", "uart_rx", s, attempt);
                        return;
                    }
                    record("response_end", "uart_rx", s, attempt);
                    timer_.cancel();
                    retry_.cancel();
                    tx_.response = std::move(raw);
                    tx_.reply = result;
                    tx_.status = result->status;
                    tx_.reply_ns = s.end;
                });
            });
    }

    Endpoint& mcu_;
    Hardware hw_;
    Policy policy_;
    std::span<const Instruction> batch_;
    ReplyFilter filter_;
    Key key_;
    Transaction tx_{};
    Clock clock_;
    Clock::Ticket timer_, retry_;
    Resource outbound_, inbound_, cpu_;
};
} // namespace

Runtime::Runtime(Endpoint& endpoint, Hardware hardware, Policy policy)
    : endpoint_(endpoint), hardware_(hardware), policy_(policy) {
    if (!hardware.baud || !hardware.clock_hz || !hardware.bits_per_byte ||
        !hardware.dispatch_cycles || !hardware.records || hardware.records > max_records ||
        !policy.timeout_ns)
        throw std::invalid_argument("invalid transport, timing or batch configuration");
}

Transaction Runtime::transfer(Route route, std::span<const Instruction> batch, ReplyFilter filter) {
    if (disconnected_) throw std::logic_error("link not quiescent after transport failure");
    if (batch.empty() || batch.size() > hardware_.records)
        throw std::invalid_argument("batch outside configured limit");
    auto tx = Exchange(endpoint_, hardware_, policy_, route, batch, std::move(filter)).run();
    if (!tx.reply) disconnected_ = true;
    return tx;
}

Transaction Runtime::probe() {
    return transfer({endpoint_.id(), 0, 0}, std::array{Instruction{Op::report}}, {});
}

Transaction Runtime::reset(std::uint32_t epoch) {
    if (!epoch || epoch <= epoch_) throw std::invalid_argument("RESET needs a fresh epoch");
    auto tx = transfer({endpoint_.id(), epoch, 0}, std::array{Instruction{Op::reset}}, {});
    if (tx.status == Status::ok) {
        epoch_ = epoch;
        seq_ = 1;
    }
    return tx;
}

Transaction Runtime::submit(std::span<const Instruction> batch, ReplyFilter filter) {
    if (!epoch_ || seq_ == UINT32_MAX) throw std::logic_error("new epoch required");
    auto tx = transfer({endpoint_.id(), epoch_, seq_}, batch, std::move(filter));
    if (tx.reply && tx.status != Status::version && tx.status != Status::frame &&
        tx.status != Status::sequence) ++seq_;
    return tx;
}
} // namespace siant
