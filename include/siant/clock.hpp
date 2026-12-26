#pragma once

#include <compare>
#include <cstdint>
#include <functional>
#include <memory>
#include <queue>
#include <vector>

namespace siant {
using Time = std::uint64_t;
Time plus_ns(Time time, Time delta);
Time duration_ns(std::uint64_t units, std::uint32_t rate);

enum class Phase { complete, arrive, arbitrate, timeout };
struct Key {
    std::uint8_t endpoint = 0;
    std::uint64_t batch = 0;
    std::uint16_t instruction = 0;
    auto operator<=>(const Key&) const = default;
};

class Clock {
public:
    struct Ticket {
        std::shared_ptr<bool> cancelled;
        void cancel() const { if (cancelled) *cancelled = true; }
    };
    Time now() const { return now_; }
    std::uint64_t step_number() const { return processed_; }
    Ticket post(Time time, Phase phase, Key key, std::function<void()> callback);
    bool step();
    void run() { while (step()) {} }

private:
    struct Order {
        Time time;
        Phase phase;
        Key key;
        std::uint64_t serial;
        auto operator<=>(const Order&) const = default;
    };
    struct Event {
        Order order;
        Ticket ticket;
        std::function<void()> callback;
        bool operator>(const Event& other) const { return order > other.order; }
    };
    Time now_ = 0;
    std::uint64_t serial_ = 0;
    std::uint64_t processed_ = 0;
    std::priority_queue<Event, std::vector<Event>, std::greater<>> pending_;
};

struct Slot {
    Time ready, start, end;
    bool operator==(const Slot&) const = default;
};

// Single non-preemptive server. Requests arbitrate only after all arrivals at
// this timestamp, so call order never chooses between simultaneous endpoints.
class Resource {
public:
    using Callback = std::function<void(Slot)>;
    Time available() const { return free_at_; }
    void request(Clock& clock, Key key, Time duration, Callback begin, Callback end);
    // Compute direction-dependent cost only after deterministic arbitration.
    // Optional busy callback declines a future reservation and receives the
    // earliest time to try again. No direction change or service is charged.
    void request(Clock& clock, Key key, std::function<Time()> duration,
                 Callback begin, Callback end, std::function<void(Time)> busy = {});
private:
    Time free_at_ = 0;
};
} // namespace siant
