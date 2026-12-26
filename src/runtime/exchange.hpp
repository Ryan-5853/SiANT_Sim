#pragma once

#include "siant/runtime.hpp"
#include "siant/dot.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant::detail {
inline Time service(Lane lane, std::uint64_t bytes, bool write, std::optional<bool> previous) {
    auto duration = plus_ns(lane.setup_ns, duration_ns(bytes, lane.bytes_per_second));
    if (previous && *previous != write) duration = plus_ns(duration, lane.turnaround_ns);
    return duration;
}

// One stop-and-wait transaction. The MCU owns the replay cache, the Host owns
// the timeout. In particular a dropped reply is still a physical UART frame.
class Exchange {
public:
    Exchange(Endpoint& endpoint, Hardware hw, Policy policy, Route route,
             std::span<const Instruction> batch, ReplyFilter filter, Directions& directions,
             Clock& clock, Resource& command, Resource& data, std::uint64_t batch_id = 0)
        : endpoint_(endpoint), hw_(hw), policy_(policy), directions_(directions),
          batch_(batch), filter_(std::move(filter)),
          key_{route.endpoint, batch_id ? batch_id : route.seq, 0},
          clock_(clock), outbound_(command), data_(data) {
        tx_.route = route;
        tx_.request = encode_request(route, batch);
    }

    void start(std::function<void(Status)> done = {}, Resource* host = nullptr) {
        done_ = std::move(done);
        tx_.ready_ns = clock_.now();
        if (!host || !hw_.host_dispatch_ns) {
            send(clock_.now());
            return;
        }
        // Host owns one non-preemptive dispatcher. Its queue precedes the
        // command port, so neither wait consumes a first-bit timeout budget.
        const auto t = tx_.ready_ns;
        record("host_dispatch_ready", "host_dispatch", {t, t, t}, 0);
        host->request(clock_, key_, hw_.host_dispatch_ns,
            [this](Slot s) { record("host_dispatch_start", "host_dispatch", s, 0); },
            [this](Slot s) {
                record("host_dispatch_end", "host_dispatch", s, 0);
                send(s.end);
            });
    }

    Transaction take() { return std::move(tx_); }

    Transaction run() {
        start();
        // Failure isolates the link. Success cancels only unsent work: a
        // retry already on the wire must drain before the next submission.
        while (clock_.step()) {
            if (tx_.status == Status::timeout && !tx_.reply) break;
        }
        return take();
    }

private:
    void notify() {
        tx_.end_ns = clock_.now();
        tx_.elapsed = tx_.end_ns - tx_.ready_ns;
        if (done_) done_(tx_.status);
    }

    void settle() {
        if (--pending_ == 0 && tx_.reply) notify();
    }

    Time frame_cost(std::size_t bytes, bool response) {
        if (endpoint_.is_fabric()) {
            const auto cost = service(hw_.control, bytes, response, directions_.control_response);
            directions_.control_response = response;
            return cost;
        }
        return duration_ns(bytes * std::uint64_t{hw_.bits_per_byte}, hw_.baud);
    }

    void record(std::string_view type, std::string_view resource, Slot slot,
                std::uint64_t attempt, std::uint16_t instruction = no_index, std::uint64_t cost = 0) {
        if (policy_.trace)
            tx_.events.push_back({clock_.now(), type, resource, slot, instruction,
                                  endpoint_.memory().valid_bytes(), attempt, cost, clock_.step_number()});
    }

    void send(Time ready) {
        if (tx_.reply) return;
        const auto attempt = tx_.request_frames + 1;
        // A response may win the same arbitration round as a retry wakeup.
        // Recheck at the actual grant, not before posting the request. An
        // unsent retry stays cancellable and never reserves the shared wire.
        std::function<void(Time)> busy;
        if (attempt > 1) {
            busy = [this, ready](Time at) {
                retry_ = clock_.post(at, Phase::arbitrate, key_, [this, ready] { send(ready); });
            };
        }
        outbound_.request(clock_, key_, [this] { return frame_cost(tx_.request.size(), false); },
            [this, attempt, ready](Slot s) {
                // Preserve the original queue arrival for metrics. The timer
                // starts at the physical first bit even on delayed retries.
                s.ready = ready;
                if (attempt == 1) tx_.start_ns = s.start;
                ++pending_;
                ++tx_.request_frames;
                tx_.request_bytes += tx_.request.size();
                record("request_start", endpoint_.is_fabric() ? "control" : "uart_tx", s, attempt);
                auto deadline = plus_ns(s.start, policy_.timeout_ns);
                timer_ = clock_.post(deadline, Phase::timeout, key_, [this, s, deadline, attempt] {
                    record("timeout", "host", {s.start, s.start, deadline}, attempt);
                    if (attempt <= policy_.max_retries) {
                        send(deadline);
                    } else {
                        tx_.status = Status::timeout;
                        notify();
                    }
                });
            },
            [this, attempt, ready](Slot s) {
                s.ready = ready;
                clock_.post(s.end, Phase::arrive, key_, [this, s, attempt] {
                    record("request_end", endpoint_.is_fabric() ? "control" : "uart_tx", s, attempt);
                    auto reception = endpoint_.receive(tx_.request);
                    switch (reception.action) {
                    case Action::dispatch:
                        dispatch(attempt);
                        break;
                    case Action::reply:
                        if (!endpoint_.is_fabric() && !tx_.route.epoch && !tx_.route.seq &&
                            batch_.front().op == Op::report) {
                            // Side-effect-free probe also pays a dispatch fee.
                            probe(std::move(reception.reply), attempt);
                        } else {
                            respond(std::move(reception.reply), attempt);
                        }
                        break;
                    case Action::merged: record("merged", "mcu", s, attempt); settle(); break;
                    case Action::drop: record("discarded", "mcu", s, attempt); settle(); break;
                    }
                });
            }, std::move(busy));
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

    void advance(Bytes reply, std::uint64_t attempt) {
        if (endpoint_.busy()) dispatch(attempt);
        else respond(std::move(reply), attempt);
    }

    // A single service interval owns channel, port and window. Issuing the
    // next instruction only depends on the grant for an asynchronous op.
    void transfer(Key key, std::uint64_t attempt) {
        const auto inst = endpoint_.current();
        const bool ddr = endpoint_.is_fabric();
        const bool write = ddr ? inst.op == Op::flush : !is_load(inst.op);
        const auto bytes = inst.a[ddr ? 4 : 3];
        const auto lane = ddr ? hw_.ddr : hw_.data;
        const auto duration = [=, this] {
            const auto cost = service(lane, bytes, write, directions_.data_write);
            directions_.data_write = write;
            return cost;
        };
        const std::string_view resource = ddr ? "ddr" : "data";
        data_.request(clock_, key, duration,
            [=, this](Slot s) {
                if (!endpoint_.busy()) return;
                if (auto c = endpoint_.begin_transfer(); !c) {
                    respond(endpoint_.complete(c), attempt);
                    return;
                }
                if (ddr) (write ? tx_.ddr_write_bytes : tx_.ddr_read_bytes) += bytes;
                else (write ? tx_.data_write_bytes : tx_.data_read_bytes) += bytes;
                record("transfer_start", resource, s, attempt, key.instruction);
                if (is_async(inst.op)) dispatch(attempt);
            },
            [=, this](Slot s) {
                if (!endpoint_.busy()) return;
                auto reply = endpoint_.end_transfer();
                record("transfer_end", resource, s, attempt, key.instruction);
                if (!is_async(inst.op) || !endpoint_.busy()) {
                    advance(std::move(reply), attempt);
                } else if (waiting_ && !endpoint_.waiting()) {
                    record("wait_end", "cpu", {*waiting_, *waiting_, s.end}, attempt, endpoint_.index());
                    waiting_.reset();
                    advance(endpoint_.complete(), attempt);
                }
            });
    }

    void dispatch(std::uint64_t attempt) {
        auto key = key_;
        key.instruction = endpoint_.index();
        const auto inst = endpoint_.current();
        if (endpoint_.is_fabric()) {
            ++tx_.instructions;
            if (inst.op == Op::prefetch || inst.op == Op::flush) transfer(key, attempt);
            else {
                auto reply = endpoint_.complete();
                const auto now = clock_.now();
                record("instruction_end", "fabric", {now, now, now}, attempt, key.instruction);
                respond(std::move(reply), attempt);
            }
            return;
        }
        const auto cost = cycles(inst, hw_);
        cpu_.request(clock_, key, duration_ns(cost, hw_.clock_hz),
            [this, key, cost, attempt](Slot s) {
                record("instruction_start", "cpu", s, attempt, key.instruction, cost);
            },
            [=, this](Slot s) {
                if (!endpoint_.busy()) return;
                ++tx_.instructions;
                if (is_dma(inst.op)) {
                    record("dispatch_end", "cpu", s, attempt, key.instruction, cost);
                    transfer(key, attempt);
                } else if (endpoint_.waiting()) {
                    record("wait_start", "cpu", s, attempt, key.instruction, cost);
                    waiting_ = s.end;
                } else {
                    if (is_dot(inst.op)) {
                        DotLayout layout;
                        dot_layout(inst, layout);
                        tx_.macs += layout.macs();
                    } else if (inst.op == Op::att_step) {
                        // Equivalent dense QK and weighted-value products.
                        tx_.macs += 2ull * inst.a[4] * inst.a[5];
                    }
                    auto reply = endpoint_.complete();
                    record("instruction_end", "cpu", s, attempt, key.instruction, cost);
                    advance(std::move(reply), attempt);
                }
            });
    }

    void respond(Bytes reply, std::uint64_t attempt) {
        const auto bytes = reply.size();
        auto duration = [this, bytes] { return frame_cost(bytes, true); };
        auto& link = endpoint_.is_fabric() ? outbound_ : inbound_;
        link.request(clock_, key_, duration,
            [this, bytes, attempt](Slot s) {
                ++tx_.response_frames;
                tx_.response_bytes += bytes;
                record("response_start", endpoint_.is_fabric() ? "control" : "uart_rx", s, attempt);
            },
            [this, attempt, reply = std::move(reply)](Slot s) {
                clock_.post(s.end, Phase::arrive, key_, [this, s, attempt, raw = reply]() mutable {
                    if (filter_ && !filter_(tx_.response_frames, raw)) {
                        record("response_lost", endpoint_.is_fabric() ? "control" : "uart_rx", s, attempt);
                        settle();
                        return;
                    }
                    auto result = verify_reply(raw, tx_.route, batch_, hw_.pools, hw_.storage);
                    if (!result) {
                        record("response_invalid", endpoint_.is_fabric() ? "control" : "uart_rx", s, attempt);
                        settle();
                        return;
                    }
                    if (tx_.reply) {
                        record("response_duplicate", endpoint_.is_fabric() ? "control" : "uart_rx", s, attempt);
                        settle();
                        return;
                    }
                    record("response_end", endpoint_.is_fabric() ? "control" : "uart_rx", s, attempt);
                    timer_.cancel();
                    retry_.cancel();
                    tx_.response = std::move(raw);
                    tx_.reply = result;
                    tx_.status = result->status;
                    tx_.reply_ns = s.end;
                    settle();
                });
            });
    }

    Endpoint& endpoint_;
    Hardware hw_;
    Policy policy_;
    Directions& directions_;
    std::optional<Time> waiting_;
    std::span<const Instruction> batch_;
    ReplyFilter filter_;
    Key key_;
    Transaction tx_{};
    Clock& clock_;
    Clock::Ticket timer_, retry_;
    Resource& outbound_;
    Resource& data_;
    Resource inbound_, cpu_;
    std::function<void(Status)> done_;
    std::uint64_t pending_ = 0;
};
} // namespace siant::detail
