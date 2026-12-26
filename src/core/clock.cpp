#include "siant/clock.hpp"

#include <algorithm>
#include <stdexcept>

namespace siant {
Time plus_ns(Time time, Time delta) {
    if (delta > UINT64_MAX - time) throw std::overflow_error("virtual time overflow");
    return time + delta;
}

Time duration_ns(std::uint64_t units, std::uint32_t rate) {
    if (!rate) throw std::invalid_argument("zero service rate");
    constexpr Time second = 1'000'000'000;
    auto whole = units / rate;
    if (whole > UINT64_MAX / second) throw std::overflow_error("duration overflow");
    // The remainder is less than the 32-bit rate, so this product fits.
    auto partial = (units % rate) * second;
    return plus_ns(whole * second, partial / rate + (partial % rate != 0));
}

Clock::Ticket Clock::post(Time time, Phase phase, Key key, std::function<void()> callback) {
    if (time < now_) throw std::invalid_argument("event before current time");
    if (serial_ == UINT64_MAX) throw std::overflow_error("event sequence exhausted");
    Ticket ticket{std::make_shared<bool>(false)};
    pending_.push({{time, phase, key, serial_++}, ticket, std::move(callback)});
    return ticket;
}

bool Clock::step() {
    while (!pending_.empty()) {
        auto event = pending_.top();
        pending_.pop();
        if (*event.ticket.cancelled) continue;
        now_ = event.order.time;
        ++processed_;
        event.callback();
        return true;
    }
    return false;
}

void Resource::request(Clock& clock, Key key, Time duration, Callback begin, Callback end) {
    if (!duration) throw std::invalid_argument("resource service must have a duration");
    request(clock, key, [duration] { return duration; }, std::move(begin), std::move(end));
}

void Resource::request(Clock& clock, Key key, std::function<Time()> duration,
                       Callback begin, Callback end, std::function<void(Time)> busy) {
    auto ready = clock.now();
    clock.post(ready, Phase::arbitrate, key, [=, this, &clock] {
        auto start = std::max(free_at_, ready);
        if (start > ready && busy) {
            busy(start);
            return;
        }
        const auto cost = duration();
        if (!cost) throw std::invalid_argument("resource service must have a duration");
        free_at_ = plus_ns(start, cost);
        Slot slot{ready, start, free_at_};
        if (start == ready) begin(slot);
        else clock.post(start, Phase::arbitrate, key, [=] { begin(slot); });
        clock.post(slot.end, Phase::complete, key, [=] { end(slot); });
    });
}
} // namespace siant
