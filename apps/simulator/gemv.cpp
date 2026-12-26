#include "experiment.hpp"
#include "siant/dot.hpp"

#include <chrono>
#include <iostream>
#include <stdexcept>

namespace simulation {
using namespace siant;
namespace {
constexpr std::array<float, 6> weights{1, 2, 3, -1, 0, 4};
constexpr std::array<float, 3> vector{2, -1, 3};

struct Tensor {
    std::string_view id;
    std::uint32_t local, ddr, bytes;
    std::span<const float> initial;
    SharedRegion shared() const { return {ddr, bytes}; }
};
constexpr Tensor w{"W", axi, 0x1000, 24, weights};
constexpr Tensor x{"X", axi + 0x20000, 0x1100, 12, vector};
constexpr Tensor d{"D", axi + 0x28000, 0x1200, 8, {}};

struct Batch {
    std::uint8_t endpoint;
    std::vector<Instruction> records;
    std::vector<std::string_view> reads, writes;
};

// Static Host plan from ISA 7.2. Each submission depends on the prior
// successful reply. Only a Fabric command can carry a DDR offset.
const std::array<Batch, 6> program{{
    {0x80, {{Op::prefetch, {0, 1, w.ddr, 0, w.bytes}}}, {"DDR.W"}, {"window.0.1"}},
    {0x80, {{Op::prefetch, {1, 1, x.ddr, 0, x.bytes}}}, {"DDR.X"}, {"window.1.1"}},
    {0, {{Op::load_async, {w.local, 0, 1, w.bytes, 1}},
         {Op::load, {x.local, 1, 1, x.bytes}},
         {Op::wait, {1}},
         {Op::gemv, {d.local, w.local, x.local, 2, 3}, 1}},
         {"window.0.1", "window.1.1"}, {"AXI.W", "AXI.X", "AXI.D"}},
    {0x80, {{Op::reserve, {0, 2, d.bytes}}}, {}, {"window.0.2"}},
    {0, {{Op::store_async, {d.local, 0, 2, d.bytes, 2}}, {Op::wait, {2}}},
         {"AXI.D"}, {"window.0.2"}},
    {0x80, {{Op::flush, {0, 2, d.ddr, 0, d.bytes}}}, {"window.0.2"}, {"DDR.D"}}
}};

void allocate(const Hardware& hw, Fabric& fabric, Memory& memory) {
    if (hw.storage.windows < 2 || hw.storage.window_bytes < w.bytes || hw.records < 4)
        throw std::invalid_argument("gemv-2x3 needs two windows, 24-byte capacity and four MCU records");
    for (const auto& t : {w, x, d}) {
        Bytes data;
        if (memory.numeric()) {
            for (auto value : t.initial) {
                auto raw = f32_bytes(value);
                data.insert(data.end(), raw.begin(), raw.end());
            }
        }
        if (!memory.allocate({t.local, t.bytes}, 32) ||
            !fabric.ddr().allocate(t.shared(), t.initial.empty(), data))
            throw std::invalid_argument("gemv-2x3 AXI or DDR object exceeds configured capacity");
    }
}

bool matches(View output) {
    if (output.size() != d.bytes) return false;
    // Independent FP64 reference. Only committed DDR bytes are observed.
    for (std::size_t row = 0; row < d.bytes / 4; ++row) {
        double sum = 0;
        for (std::size_t k = 0; k < vector.size(); ++k)
            sum += double(weights[row * vector.size() + k]) * vector[k];
        if (read_f32(output, row) != sum) return false;
    }
    return true;
}

void write_names(const std::vector<std::string_view>& names) {
    std::cout << '[';
    for (std::size_t i = 0; i < names.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << '"' << names[i] << '"';
    }
    std::cout << ']';
}

void write_plan() {
    std::cout << "{\"schema_version\":\"0.1\",\"workload\":\"gemv-2x3\",\"allocations\":[";
    bool first = true;
    for (const auto& t : {w, x, d}) {
        for (const bool local : {false, true}) {
            if (!first) std::cout << ',';
            first = false;
            std::cout << "{\"id\":\"" << (local ? "AXI." : "DDR.") << t.id
                      << "\",\"space\":\"" << (local ? "AXI" : "DDR")
                      << "\",\"node\":" << (local ? "0" : "null")
                      << ",\"address\":" << (local ? t.local : t.ddr)
                      << ",\"valid_bytes\":" << t.bytes
                      << ",\"allocated_bytes\":" << (local ? cache_lines({t.local, t.bytes}).size : t.bytes)
                      << ",\"alignment\":" << (local ? 32 : 4)
                      << ",\"access\":\"" << (local || t.initial.empty() ? "rw" : "r")
                      << "\",\"lifetime\":\"run\",\"initial\":\""
                      << (!local && !t.initial.empty() ? "synthetic-f32" : "invalid") << '"'
                      << ",\"dtype\":\"F32\",\"shape\":"
                      << (t.id == "W" ? "[2,3]" : t.id == "X" ? "[3]" : "[2]");
            if (!local && !t.initial.empty()) {
                std::cout << ",\"initial_f32\":[";
                for (std::size_t index = 0; index < t.initial.size(); ++index) {
                    if (index) std::cout << ',';
                    std::cout << t.initial[index];
                }
                std::cout << ']';
            }
            std::cout << '}';
        }
    }
    std::cout << "],\"batches\":[";
    for (std::size_t i = 0; i < program.size(); ++i) {
        if (i) std::cout << ',';
        const auto& batch = program[i];
        std::cout << "{\"batch\":" << (i + 1) << ",\"endpoint\":" << +batch.endpoint
                  << ",\"predecessors\":[";
        if (i) std::cout << i;
        std::cout << "],\"reads\":";
        write_names(batch.reads);
        std::cout << ",\"writes\":";
        write_names(batch.writes);
        std::cout << ",\"records\":[";
        write_records(batch.records);
        std::cout << "]}";
    }
    std::cout << "]}";
}

} // namespace

void write_records(std::span<const Instruction> records) {
    bool first_record = true;
    for (const auto& inst : records) {
        if (!first_record) std::cout << ',';
        first_record = false;
        std::cout << "{\"op\":" << static_cast<unsigned>(inst.op) << ",\"fmt\":" << +inst.fmt
                  << ",\"flags\":" << +inst.flags << ",\"args\":[";
        for (unsigned j = 0; j < inst.a.size(); ++j) {
            if (j) std::cout << ',';
            std::cout << inst.a[j];
        }
        std::cout << "]}";
    }
}

void write_batch(const Transaction& tx, Time start, std::size_t id) {
    std::cout << "{\"batch\":" << id << ",\"epoch\":" << tx.route.epoch
              << ",\"seq\":" << tx.route.seq << ",\"endpoint\":" << +tx.route.endpoint
              << ",\"ready_ns\":" << plus_ns(start, tx.ready_ns)
              << ",\"start_ns\":" << plus_ns(start, tx.start_ns)
              << ",\"end_ns\":" << plus_ns(start, tx.end_ns)
              << ",\"status\":\"" << (tx.cancelled ? "CANCELLED" : name(tx.status))
              << "\",\"instructions\":" << tx.instructions
              << ",\"request_frames\":" << tx.request_frames << ",\"response_frames\":" << tx.response_frames
              << ",\"request_bytes\":" << tx.request_bytes << ",\"response_bytes\":" << tx.response_bytes
              << ",\"data_read_bytes\":" << tx.data_read_bytes << ",\"data_write_bytes\":" << tx.data_write_bytes
              << ",\"ddr_read_bytes\":" << tx.ddr_read_bytes << ",\"ddr_write_bytes\":" << tx.ddr_write_bytes
              << ",\"macs\":" << tx.macs << ",\"request_hex\":\"" << hex(tx.request)
              << "\",\"response_hex\":";
    if (tx.reply) std::cout << '"' << hex(tx.response) << '"';
    else std::cout << "null";
    std::cout << ",\"failed_index\":";
    if (tx.reply && tx.reply->failed != no_index) std::cout << tx.reply->failed;
    else std::cout << "null";
    std::cout << ",\"detail\":" << (tx.reply ? tx.reply->detail : tx.route.seq) << '}';
}

int run_gemv(const Hardware& hardware, Policy policy, bool numeric) {
    Fabric fabric(hardware.storage, numeric);
    Endpoint control(fabric), mcu(fabric.windows(), 0, hardware.pools, numeric, hardware.records);
    Runtime remote(control, hardware, policy), local(mcu, hardware, policy);
    allocate(hardware, fabric, mcu.memory());

    std::vector<Transaction> trace;
    auto start = std::chrono::steady_clock::now();
    std::string_view stage = "probe";
    for (auto* target : {&remote, &local}) {
        auto probe = target->probe();
        if (probe.status != Status::ok) {
            trace.push_back(std::move(probe));
            break;
        }
    }
    if (trace.empty()) {
        stage = "reset";
        for (auto* target : {&remote, &local}) {
            auto reset = target->reset(1);
            if (reset.status != Status::ok) {
                trace.push_back(std::move(reset));
                break;
            }
        }
    }
    if (trace.empty()) {
        stage = "workload";
        start = std::chrono::steady_clock::now();
        for (const auto& batch : program) {
            auto& link = batch.endpoint == 0 ? local : remote;
            trace.push_back(link.submit(batch.records));
            if (trace.back().status != Status::ok) break;
        }
    }
    const auto wall = std::chrono::steady_clock::now() - start;
    const auto wall_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(wall).count();
    const auto status = trace.back().status;
    const bool ok = status == Status::ok;
    const auto output = ok && numeric ? fabric.ddr().observe(d.shared()) : View{};
    const bool valid = ok && !mcu.busy() && !control.busy() && mcu.events_empty() &&
                       fabric.windows().idle() && fabric.ddr().check(d.shared(), false) &&
                       (!numeric || matches(output));
    std::cout << std::boolalpha
              << "{\"stage\":\"" << stage << "\",\"status\":\""
              << (ok && !valid ? "MISMATCH" : name(status))
              << "\",\"wall_time_ns\":" << wall_ns << ",\"next_seq\":" << mcu.next_seq()
              << ",\"control_next_seq\":" << control.next_seq()
              << ",\"numeric_checked\":" << (ok && numeric) << ",\"numeric_valid\":";
    if (ok && numeric) std::cout << valid;
    else std::cout << "null";
    std::cout << ",\"output_hex\":";
    if (ok && numeric) std::cout << '"' << hex(output) << '"';
    else std::cout << "null";
    std::cout << ",\"output_f32\":";
    if (ok && numeric && output.size() == d.bytes)
        std::cout << '[' << read_f32(output, 0) << ',' << read_f32(output, 1) << ']';
    else std::cout << "null";
    std::cout << ",\"plan\":";
    write_plan();
    std::cout << ",\"batches\":[";
    Time offset = 0;
    for (std::size_t i = 0; i < trace.size(); ++i) {
        if (i) std::cout << ',';
        write_batch(trace[i], offset, stage == "workload" ? i + 1 : 0);
        offset = plus_ns(offset, trace[i].elapsed);
    }
    std::cout << "],\"sim_time_ns\":" << offset << ",\"events\":[";
    offset = 0;
    bool emitted = false;
    for (std::size_t i = 0; i < trace.size(); ++i) {
        if (!trace[i].events.empty()) {
            if (emitted) std::cout << ',';
            write_events(trace[i], offset, stage == "workload" ? i + 1 : 0, hardware);
            emitted = true;
        }
        offset = plus_ns(offset, trace[i].elapsed);
    }
    std::cout << "]}\n";
    return !ok ? 3 : !valid ? 4 : 0;
}
} // namespace simulation
