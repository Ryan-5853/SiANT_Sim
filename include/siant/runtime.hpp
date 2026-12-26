#pragma once

#include "siant/clock.hpp"
#include "siant/cost.hpp"
#include "siant/endpoint.hpp"

#include <memory>

namespace siant {
struct Lane {
    std::uint32_t bytes_per_second;
    Time setup_ns, turnaround_ns;
};
struct Directions {
    std::optional<bool> data_write, control_response;
};
struct Hardware {
    Pools pools{};
    std::uint32_t clock_hz = 520'000'000, baud = 3'000'000, bits_per_byte = 10;
    std::uint32_t dispatch_cycles = 52;
    std::uint16_t records = max_records;
    Storage storage{};
    Lane data{64'000'000, 2000, 500};
    Lane control{100'000'000, 1000, 0};
    Lane ddr{320'000'000, 200, 100};
    std::shared_ptr<const CpuCostProfile> cpu_cost;
    // Optional shared Host cost per ready logical batch. Link bring-up,
    // direct Runtime transactions and transport retries bypass the planner.
    Time host_dispatch_ns = 0;
};
struct Policy {
    Time timeout_ns = 1'000'000'000;
    std::uint32_t max_retries = 2;
    bool trace = true;
};

struct Observation {
    Time time_ns;
    std::string_view type, resource;
    Slot slot;
    std::uint16_t instruction;
    std::uint64_t valid_bytes, attempt, cycles;
    std::uint64_t step = 0;
    bool operator==(const Observation&) const = default;
};

struct Transaction {
    Route route;
    Bytes request, response;
    std::optional<Result> reply;
    Status status = Status::plan;
    Time elapsed = 0;
    Time ready_ns = 0, start_ns = 0, end_ns = 0;
    std::optional<Time> reply_ns;
    std::uint64_t request_frames = 0, response_frames = 0, instructions = 0;
    std::uint64_t request_bytes = 0, response_bytes = 0;
    std::uint64_t data_read_bytes = 0, data_write_bytes = 0;
    std::uint64_t ddr_read_bytes = 0, ddr_write_bytes = 0, macs = 0;
    std::vector<Observation> events;
    // A different batch stopped the shared clock before this one retired.
    // This is Host state and has no corresponding ISA response status.
    bool cancelled = false;
};

// The command transport can inject loss or corruption after serialization.
// Returning false discards a reply before it reaches the Host.
using ReplyFilter = std::function<bool(std::uint64_t, Bytes&)>;
std::optional<Result> verify_reply(View raw, Route route, std::span<const Instruction> batch,
                                   Pools expected, Storage storage = {});

// Each exchange starts and ends at a quiescent link. Time is relative to the
// first request bit, excluding discovery and RESET from the workload interval.
class Runtime {
public:
    Runtime(Endpoint& endpoint, Hardware hardware, Policy policy);
    Transaction probe();
    Transaction reset(std::uint32_t epoch);
    Transaction submit(std::span<const Instruction> batch, ReplyFilter filter = {});
private:
    Transaction transfer(Route route, std::span<const Instruction> batch, ReplyFilter filter);
    Endpoint& endpoint_;
    Hardware hardware_;
    Policy policy_;
    Directions directions_{};
    std::uint32_t epoch_ = 0, seq_ = 0;
    bool disconnected_ = false;
};
} // namespace siant
