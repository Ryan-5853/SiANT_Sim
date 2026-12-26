#include "siant/runtime.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <iostream>
#include <stdexcept>

namespace {
using namespace siant;

template<class T>
T number(std::string_view text) {
    T value{};
    auto end = text.data() + text.size();
    auto parsed = std::from_chars(text.data(), end, value);
    if (parsed.ec != std::errc{} || parsed.ptr != end)
        throw std::invalid_argument("invalid simulator parameter");
    return value;
}

// The synthetic plan describes writes only. No answer bytes or acceptance
// times are loaded into the emulator. The observer reads the committed range.
struct FillPlan {
    Region output{axi, 32};
    std::uint8_t value = 0xa5;

    Instruction command() const {
        return Instruction{Op::fill, {output.address, output.size, value}};
    }
    bool matches(View bytes) const {
        return bytes.size() == output.size &&
               std::all_of(bytes.begin(), bytes.end(), [this](auto b) { return b == value; });
    }
};

void write_events(const Transaction& tx) {
    bool first = true;
    for (const auto& ev : tx.events) {
        if (!first) std::cout << ',';
        first = false;
        std::cout << "{\"time_ns\":" << ev.time_ns
                  << ",\"type\":\"" << ev.type << "\",\"resource\":\"" << ev.resource
                  << "\",\"ready_ns\":" << ev.slot.ready << ",\"start_ns\":" << ev.slot.start
                  << ",\"end_ns\":" << ev.slot.end << ",\"attempt\":" << ev.attempt
                  << ",\"endpoint\":" << +tx.route.endpoint << ",\"epoch\":" << tx.route.epoch
                  << ",\"seq\":" << tx.route.seq << ",\"batch\":" << tx.route.seq
                  << ",\"instruction\":";
        if (ev.instruction == no_index) std::cout << "null";
        else std::cout << ev.instruction;
        std::cout << ",\"cycles\":" << ev.cycles << ",\"valid_bytes\":" << ev.valid_bytes
                  << ",\"reason\":\"" << (ev.type == "timeout" ? "TIMEOUT" : "")
                  << "\"}";
    }
}

int simulate(const Hardware& hw, Policy policy, bool numeric) {
    const FillPlan plan{};
    if (hw.pools.axi_bytes < plan.output.size)
        throw std::invalid_argument("AXI cannot hold the fill32 object");
    Endpoint mcu(0, hw.pools, numeric, hw.records);
    Runtime runtime(mcu, hw, policy);
    std::string_view stage = "probe";
    auto start = std::chrono::steady_clock::now();
    auto tx = runtime.probe();
    if (tx.status == Status::ok) {
        stage = "reset";
        tx = runtime.reset(1);
    }
    if (tx.status == Status::ok) {
        if (!mcu.memory().allocate(plan.output))
            throw std::invalid_argument("cannot reserve fill32 object");
        stage = "workload";
        start = std::chrono::steady_clock::now();
        tx = runtime.submit(std::array{plan.command()});
    }
    const auto wall = std::chrono::steady_clock::now() - start;
    const auto wall_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(wall).count();
    const bool success = tx.status == Status::ok;
    const bool checked = success && numeric;
    const auto bytes = checked ? mcu.memory().observe(plan.output) : View{};
    const bool valid = success && !mcu.busy() && mcu.state() == State::ready &&
                       mcu.memory().readable(plan.output) &&
                       mcu.memory().valid_bytes() == plan.output.size &&
                       (!checked || plan.matches(bytes));

    // All strings here are internal enum names or hex. User-provided JSON
    // stays entirely in the CLI, outside the simulator library.
    std::cout << std::boolalpha
              << "{\"status\":\"" << (success && !valid ? "MISMATCH" : name(tx.status))
              << "\",\"stage\":\"" << stage << "\",\"sim_time_ns\":" << tx.elapsed
              << ",\"wall_time_ns\":" << wall_ns << ",\"epoch\":" << tx.route.epoch
              << ",\"seq\":" << tx.route.seq << ",\"next_seq\":" << mcu.next_seq()
              << ",\"request_frames\":" << tx.request_frames
              << ",\"response_frames\":" << tx.response_frames
              << ",\"request_bytes\":" << tx.request_bytes
              << ",\"response_bytes\":" << tx.response_bytes
              << ",\"command_bytes\":" << tx.request_bytes + tx.response_bytes
              << ",\"instructions\":" << tx.instructions
              << ",\"data_read_bytes\":0,\"data_write_bytes\":0"
              << ",\"ddr_read_bytes\":0,\"ddr_write_bytes\":0"
              << ",\"done\":" << (tx.reply ? tx.reply->completed : 0)
              << ",\"failed_index\":";
    if (tx.reply && tx.reply->failed != no_index) std::cout << tx.reply->failed;
    else std::cout << "null";
    std::cout << ",\"reply_ns\":";
    if (tx.reply_ns) std::cout << *tx.reply_ns;
    else std::cout << "null";
    std::cout << ",\"detail\":" << (tx.reply ? tx.reply->detail : tx.route.seq)
              << ",\"request_hex\":\"" << hex(tx.request) << "\",\"response_hex\":";
    if (tx.reply) std::cout << '"' << hex(tx.response) << '"';
    else std::cout << "null";
    std::cout << ",\"valid_bytes\":" << mcu.memory().valid_bytes()
              << ",\"numeric_checked\":" << checked << ",\"numeric_valid\":";
    if (checked) std::cout << valid;
    else std::cout << "null";
    std::cout << ",\"output_hex\":";
    if (checked) std::cout << '"' << hex(bytes) << '"';
    else std::cout << "null";
    std::cout << ",\"events\":[";
    write_events(tx);
    std::cout << "]}\n";
    return !success ? 3 : !valid ? 4 : 0;
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc != 13) throw std::invalid_argument("invoke siant-sim --help for usage");
        const std::string_view mode = argv[1];
        if (mode != "full" && mode != "timing" && mode != "functional")
            throw std::invalid_argument("unsupported execution mode");
        Hardware hardware;
        hardware.pools = {number<std::uint32_t>(argv[2]), number<std::uint32_t>(argv[3])};
        hardware.clock_hz = number<std::uint32_t>(argv[4]);
        hardware.baud = number<std::uint32_t>(argv[5]);
        hardware.bits_per_byte = number<std::uint32_t>(argv[6]);
        hardware.dispatch_cycles = number<std::uint32_t>(argv[7]);
        hardware.records = number<std::uint16_t>(argv[8]);
        const Policy policy{number<Time>(argv[9]), number<std::uint32_t>(argv[10]),
                            number<unsigned>(argv[11]) != 0};
        if (std::string_view(argv[12]) != "fill32")
            throw std::invalid_argument("unsupported workload");
        return simulate(hardware, policy, mode != "timing");
    } catch (const std::invalid_argument& error) {
        std::cerr << error.what() << '\n';
        return 2;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 5;
    }
}
