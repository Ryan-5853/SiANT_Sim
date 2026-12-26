#include "experiment.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <iostream>
#include <stdexcept>

namespace simulation {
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

std::vector<std::uint32_t> tokens(std::string_view text) {
    std::vector<std::uint32_t> ids;
    if (text == "-") return ids;
    while (!text.empty()) {
        const auto end = text.find(',');
        ids.push_back(number<std::uint32_t>(text.substr(0, end)));
        if (end == text.npos) break;
        text.remove_prefix(end + 1);
        if (text.empty()) throw std::invalid_argument("invalid token list");
    }
    return ids;
}

void cpu_profile(Hardware& hw, std::string_view text) {
    const auto fields = tokens(text);
    if (fields.empty() || !fields[0]) throw std::invalid_argument("missing dispatch cost");
    hw.dispatch_cycles = fields[0];
    if (fields.size() == 1) return;
    if (fields.size() < 3 || (fields.size() - 3) % 4)
        throw std::invalid_argument("invalid CPU cost record length");
    auto profile = std::make_shared<CpuCostProfile>(fields[1], fields[2]);
    for (std::size_t i = 3; i < fields.size(); i += 4) {
        if (fields[i] > 255 || fields[i+1] > 255)
            throw std::invalid_argument("invalid CPU cost opcode or format");
        profile->set(static_cast<Op>(fields[i]), static_cast<std::uint8_t>(fields[i+1]),
                     {fields[i+2], fields[i+3]});
    }
    hw.cpu_cost = std::move(profile);
}

void write_events(const Transaction& tx, Time offset, std::size_t batch, const Hardware& hw) {
    bool first = true;
    for (const auto& ev : tx.events) {
        if (!first) std::cout << ',';
        first = false;
        std::cout << "{\"time_ns\":" << plus_ns(offset, ev.time_ns) << ",\"step\":" << ev.step
                  << ",\"type\":\"" << ev.type << "\",\"resource\":\"" << ev.resource
                  << "\",\"ready_ns\":" << plus_ns(offset, ev.slot.ready) << ",\"start_ns\":" << plus_ns(offset, ev.slot.start)
                  << ",\"end_ns\":" << plus_ns(offset, ev.slot.end) << ",\"attempt\":" << ev.attempt
                  << ",\"endpoint\":" << +tx.route.endpoint << ",\"epoch\":" << tx.route.epoch
                  << ",\"seq\":" << tx.route.seq << ",\"batch\":" << batch
                  << ",\"instruction\":";
        if (ev.instruction == no_index) std::cout << "null";
        else {
            std::cout << ev.instruction;
            const auto inst = inspect_frame(tx.request).value().instruction(ev.instruction);
            if (ev.type == "instruction_start" && ev.resource == "cpu") {
                const auto cost = cost_breakdown(inst, hw);
                if (cost.total_cycles != ev.cycles)
                    throw std::logic_error("trace cost differs from the scheduled instruction");
                std::cout << ",\"cost\":{\"op\":" << static_cast<unsigned>(inst.op)
                          << ",\"fmt\":" << +inst.fmt
                          << ",\"dispatch_cycles\":" << cost.dispatch_cycles
                          << ",\"arithmetic_base_cycles\":" << cost.arithmetic_base_cycles
                          << ",\"axi_bytes\":" << cost.axi_bytes
                          << ",\"dtcm_bytes\":" << cost.dtcm_bytes
                          << ",\"scale_ppm\":" << cost.scale_ppm
                          << ",\"extra_cycles\":" << cost.extra_cycles
                          << ",\"arithmetic_cycles\":" << cost.arithmetic_cycles
                          << ",\"traffic_cycles\":" << cost.traffic_cycles
                          << ",\"total_cycles\":" << cost.total_cycles << '}';
            }
            const bool dma = is_dma(inst.op);
            if (dma || inst.op == Op::prefetch || inst.op == Op::flush ||
                inst.op == Op::reserve || inst.op == Op::drop) {
                const auto n = dma ? inst.a[3] : inst.op == Op::reserve ? inst.a[2] : inst.a[4];
                std::cout << ",\"window\":" << inst.a[dma ? 1 : 0]
                          << ",\"generation\":" << inst.a[dma ? 2 : 1]
                          << ",\"bytes\":" << n
                          << ",\"transaction\":\"" << batch << '.' << ev.instruction << '"';
            }
        }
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
              << ",\"data_read_bytes\":" << tx.data_read_bytes
              << ",\"data_write_bytes\":" << tx.data_write_bytes
              << ",\"ddr_read_bytes\":" << tx.ddr_read_bytes
              << ",\"ddr_write_bytes\":" << tx.ddr_write_bytes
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
    write_events(tx, 0, tx.route.seq, hw);
    std::cout << "]}\n";
    return !success ? 3 : !valid ? 4 : 0;
}
} // namespace simulation

int main(int argc, char** argv) {
    using namespace simulation;
    try {
        Hardware hardware;
        if (argc == 30 || argc == 39) {
            hardware.host_dispatch_ns = number<Time>(argv[--argc]);
            if (hardware.host_dispatch_ns > 1'000'000'000)
                throw std::invalid_argument("host dispatch outside supported range");
        }
        if (argc != 13 && argc != 25 && argc != 29 && argc != 35 && argc != 37 && argc != 38)
            throw std::invalid_argument("invoke siant-sim --help for usage");
        const std::string_view mode = argv[1];
        if (mode != "full" && mode != "timing" && mode != "functional")
            throw std::invalid_argument("unsupported execution mode");
        hardware.pools = {number<std::uint32_t>(argv[2]), number<std::uint32_t>(argv[3])};
        hardware.clock_hz = number<std::uint32_t>(argv[4]);
        hardware.baud = number<std::uint32_t>(argv[5]);
        hardware.bits_per_byte = number<std::uint32_t>(argv[6]);
        cpu_profile(hardware, argv[7]);
        hardware.records = number<std::uint16_t>(argv[8]);
        const Policy policy{number<Time>(argv[9]), number<std::uint32_t>(argv[10]),
                            number<unsigned>(argv[11]) != 0};
        const std::string_view workload = argv[12];
        if (workload == "fill32" && argc == 13) return simulate(hardware, policy, mode != "timing");
        const bool cluster = workload == "gemv-4096-w8a8" && argc == 29;
        const bool transformer = (workload == "tiny-zero" || workload == "tiny-dense" ||
                                  workload == "decoder" || workload == "smollm2-135m") &&
                                 (argc == 35 || argc == 37 || argc == 38);
        if (!cluster && !transformer && (workload != "gemv-2x3" || argc != 25))
            throw std::invalid_argument("unsupported workload or incomplete hardware profile");
        hardware.storage = {number<std::uint64_t>(argv[13]), number<std::uint32_t>(argv[14]),
                            number<std::uint32_t>(argv[15])};
        const auto lane = [&](int i) {
            return Lane{number<std::uint32_t>(argv[i]), number<Time>(argv[i + 1]),
                        number<Time>(argv[i + 2])};
        };
        hardware.data = lane(16);
        hardware.ddr = lane(19);
        hardware.control = lane(22);
        if (transformer) {
            using namespace siant::llama;
            Options options{number<Size>(argv[25]), number<Size>(argv[26]), number<Size>(argv[27])};
            if (argc >= 37) {
                const std::string_view schedule = argv[35];
                options.strategy = schedule == "row-sharded" ? Strategy::row_sharded :
                    schedule == "serial" ? Strategy::serial :
                    schedule == "batched" ? Strategy::batched :
                    schedule == "pipeline" ? Strategy::pipeline :
                    schedule == "paired" ? Strategy::paired :
                    throw std::invalid_argument("invalid decoder strategy");
                options.windows_per_node = number<Size>(argv[36]);
            }
            if (argc == 38) {
                const std::string_view norms = argv[37];
                options.norms = norms == "stream" ? NormPolicy::stream :
                    norms == "distributed" ? NormPolicy::distributed :
                    norms == "resident" ? NormPolicy::resident :
                    throw std::invalid_argument("invalid normalization placement");
            }
            const std::string_view format = argv[28];
            const auto precision = format == "w4a8" ? Precision::w4a8 :
                format == "w8a8" ? Precision::w8a8 : format == "f32" ? Precision::f32 :
                throw std::invalid_argument("invalid model precision");
            Prompt prompt{tokens(argv[29]), tokens(argv[30]), tokens(argv[32]),
                          number<Size>(argv[31]), {}};
            if (std::string_view(argv[33]) != "-") prompt.eos = number<Size>(argv[33]);
            auto model = workload == "decoder" || workload == "smollm2-135m"
                ? smollm2(precision) : tiny(std::string(workload), precision);
            return run_llama(hardware, policy, mode != "timing", model, options, prompt,
                             std::string_view(argv[34]) == "-" ? "" : argv[34]);
        }
        if (cluster) {
            const Workload work{number<std::uint32_t>(argv[25]), number<std::uint32_t>(argv[26]),
                                number<unsigned>(argv[27]) != 0, number<unsigned>(argv[28]) != 0};
            return run_w8a8(hardware, policy, mode != "timing", work);
        }
        return run_gemv(hardware, policy, mode != "timing");
    } catch (const std::invalid_argument& error) {
        std::cerr << error.what() << '\n';
        return 2;
    } catch (const std::overflow_error& error) {
        std::cerr << "hardware or timeout outside virtual clock range: " << error.what() << '\n';
        return 2;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 5;
    }
}
