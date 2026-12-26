#pragma once

#include "siant/memory.hpp"

namespace siant {
enum class Action { drop, reply, dispatch, merged };
struct Reception {
    Action action;
    Bytes reply{};
};

// A transport-independent MCU. Only complete() can publish an instruction's
// writes. A frame arriving while busy cannot restart the current job.
class Endpoint {
public:
    explicit Endpoint(std::uint8_t id = 0, Pools pools = {}, bool numeric = true,
                      std::uint16_t limit = max_records);

    Reception receive(View raw);
    bool busy() const { return index_ < batch_.size(); }
    const Instruction& current() const { return batch_.at(index_); }
    std::uint16_t index() const { return index_; }
    // Empty until the final instruction or an execution failure.
    Bytes complete(Check execution = {});

    Memory& memory() { return memory_; }
    const Memory& memory() const { return memory_; }
    State state() const { return state_; }
    std::uint32_t epoch() const { return epoch_; }
    std::uint32_t next_seq() const { return next_seq_; }
    std::uint8_t id() const { return id_; }
    std::uint64_t completed() const { return completed_; }
    std::uint64_t link_errors() const { return link_errors_; }

private:
    Result report() const;
    Result preflight(const FrameView& frame) const;
    Bytes finish(Result result);

    std::uint8_t id_;
    std::uint16_t limit_;
    Memory memory_;
    State state_ = State::idle;
    std::uint32_t epoch_ = 0, next_seq_ = 0;
    std::uint64_t completed_ = 0, link_errors_ = 0;
    std::array<bool, 8> slots_{};
    Route route_{};
    Bytes accepted_, cached_;
    std::vector<Instruction> batch_;
    std::uint16_t index_ = 0;
};
} // namespace siant
