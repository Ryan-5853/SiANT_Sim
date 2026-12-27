// Closed lab-4 experiment. Real Timing sessions, one altered service term at a time.
// For each JSON marker, write the requests then the replies in logical batch order.
#include "replay_stream.hpp"

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

Hardware profile(std::string_view which) {
    Hardware hw;
    hw.data.bytes_per_second = 52'000'000;
    if (which == "command") hw.baud = 2'400'000;
    else if (which == "payload") hw.data.bytes_per_second = 41'600'000;
    else if (which == "setup") hw.data.setup_ns = 2500;
    else if (which == "ddr") hw.ddr.bytes_per_second = 256'000'000;
    else if (which == "gemv") {
        auto costs = std::make_shared<CpuCostProfile>();
        costs->set(Op::gemv, 2, {1'250'000, 0});
        hw.cpu_cost = costs;
    } else check(which == "baseline", "unsupported case");
    return hw;
}

Time rounded(std::uint64_t units, std::uint32_t rate) {
    return (units * 1'000'000'000 + rate - 1) / rate;
}

struct Transfer {
    Time busy = 0, serial = 0;
    std::uint64_t count = 0, turns = 0, bytes = 0;

    void add(const Lane& spec, Time span, std::uint64_t length) {
        const auto payload = rounded(length, spec.bytes_per_second);
        const auto fixed = payload + spec.setup_ns;
        check(span == fixed || span == fixed + spec.turnaround_ns, "unexpected transfer duration");
        turns += span != fixed;
        busy += span;
        serial += payload;
        bytes += length;
        ++count;
    }
};

void emit(const Hardware& hw, const Step& step) {
    const auto& run = step.schedule;
    const auto& plan = step.program;
    check(run.status == Status::ok && step.past_after == plan.position+1 && step.host_read &&
          step.host_read->start == step.start_ns + run.elapsed && step.host_read->end == step.end_ns &&
          step.logits.empty() && step.checkpoints.empty() && run.transactions.size() == plan.batches.size(),
          "incomplete timing position");
    Transfer dma, ddr;
    std::uint64_t rq = 0, rp = 0, macs = 0, loads = 0, stores = 0;
    std::uint64_t gemvs = 0, gemv_macs = 0, gemv_cycles = 0;
    Time uart = 0, cpu = 0, gemv = 0, control = 0;
    for (std::size_t i = 0; i < run.transactions.size(); ++i) {
        const auto& tx = run.transactions[i];
        const auto& batch = plan.batches[i];
        check(!tx.cancelled && tx.status == Status::ok && tx.request_frames == 1 && tx.response_frames == 1 &&
              tx.request.size() == tx.request_bytes && tx.response.size() == tx.response_bytes &&
              tx.route.endpoint == batch.endpoint && tx.instructions == batch.records.size(),
              "missing or repeated exchange");
        rq += tx.request_bytes;
        rp += tx.response_bytes;
        macs += tx.macs;
        loads += tx.data_read_bytes;
        stores += tx.data_write_bytes;
        for (const auto& ev : tx.events) {
            const Time dt = ev.slot.end - ev.slot.start;
            if (ev.type == "request_start" || ev.type == "response_start") {
                const auto bytes = ev.type == "request_start" ? tx.request_bytes : tx.response_bytes;
                if (ev.resource == "control") {
                    check(dt == 1520, "control command changed");
                    control += dt;
                } else {
                    check(dt == rounded(bytes * 10, hw.baud), "command serialization");
                    uart += dt;
                }
            } else if (ev.type == "transfer_start") {
                const auto& inst = batch.records.at(ev.instruction);
                if (ev.resource == "ddr") ddr.add(hw.ddr, dt, inst.a[4]);
                else {
                    check(ev.resource == "data" && is_dma(inst.op), "unexpected transfer");
                    dma.add(hw.data, dt, inst.a[3]);
                }
            } else if (ev.type == "instruction_start") {
                const auto& inst = batch.records.at(ev.instruction);
                check(ev.resource == "cpu" && dt == rounded(ev.cycles, 520'000'000), "CPU service");
                cpu += dt;
                if (inst.op != Op::gemv) continue;
                const auto count = std::uint64_t{inst.a[3]} * inst.a[4];
                const auto arithmetic = hw.cpu_cost ? (5*count+1)/2 : 2*count;
                check(inst.fmt == 2 && ev.cycles == 52 + arithmetic, "GEMV arithmetic model changed");
                ++gemvs;
                gemv += dt;
                gemv_macs += count;
                gemv_cycles += ev.cycles;
            }
        }
    }
    check(ddr.bytes == dma.bytes && dma.bytes == loads + stores && dma.count == ddr.count,
          "incomplete or unbalanced transfer");
    const auto read = step.host_read->end-step.host_read->start;
    ddr.add(hw.ddr, read, 49152*4);
    std::cout << "{\"position\":" << plan.position << ",\"input_id\":" << plan.input_id
              << ",\"phase\":\"" << step.phase << "\",\"start_ns\":" << step.start_ns
              << ",\"end_ns\":" << step.end_ns << ",\"frames\":" << run.transactions.size()
              << ",\"request_bytes\":" << rq << ",\"reply_bytes\":" << rp
              << ",\"macs\":" << macs << ",\"load_bytes\":" << loads << ",\"store_bytes\":" << stores
              << ",\"dma_commits\":" << dma.count << ",\"host_read_ns\":" << read
              << ",\"control_busy_ns\":" << control << ",\"uart_busy_ns\":" << uart
              << ",\"dma_busy_ns\":" << dma.busy << ",\"dma_serial_ns\":" << dma.serial
              << ",\"dma_turns\":" << dma.turns << ",\"ddr_busy_ns\":" << ddr.busy
              << ",\"ddr_serial_ns\":" << ddr.serial << ",\"ddr_turns\":" << ddr.turns
              << ",\"cpu_busy_ns\":" << cpu << ",\"gemv_busy_ns\":" << gemv
              << ",\"gemv_calls\":" << gemvs << ",\"gemv_cycles\":" << gemv_cycles
              << ",\"gemv_macs\":" << gemv_macs << "}\n";
    for (bool response : {false, true})
        for (const auto& tx : run.transactions) {
            const auto& bytes = response ? tx.response : tx.request;
            std::cout.write(reinterpret_cast<const char*>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
        }
    std::cout.flush();
}

void execute(char** argv) {
    const auto hw = profile(argv[1]);
    const std::filesystem::path image(argv[2]);
    check(image.is_absolute() && std::filesystem::is_regular_file(image), "expected verified image");
    const auto positions = number(argv[3]);
    check(positions == 16 || positions == 512, "expected 16 or 512 positions");
    const auto model = smollm2(Precision::w4a8);
    Prompt prompt;
    prompt.max_new_tokens = positions - 4;
    prompt.eos = 0;
    for (Size i = 0; i <= positions; ++i) {
        char line[12];
        std::cin.getline(line, sizeof line);
        check(std::cin.good() && line[0] != '0', "truncated or invalid IDs");
        const Size token = number({line, static_cast<std::size_t>(std::cin.gcount()-1)});
        check(token && token < model.vocabulary, "unexpected token");
        (i < 5 ? prompt.prompt_ids : prompt.replay_ids).push_back(token);
    }
    check(std::cin.peek() == std::char_traits<char>::eof() &&
          prompt.prompt_ids == std::vector<Size>{504,3575,282,4649,314}, "wrong input history");
    const auto layout = make_layout(model, {4, 128, 128, Strategy::paired, 2, NormPolicy::stream}, hw);
    check(std::filesystem::is_empty("."), "expected empty working directory");
    write_layout(layout, hw);
    const auto ppm = hw.cpu_cost ? hw.cpu_cost->get(Op::gemv, 2).scale_ppm : 1'000'000;
    std::cout << "{\"baud\":" << hw.baud << ",\"data_Bps\":" << hw.data.bytes_per_second
              << ",\"setup_ns\":" << hw.data.setup_ns << ",\"ddr_Bps\":" << hw.ddr.bytes_per_second
              << ",\"gemv_ppm\":" << ppm << "}\n";
    const auto done = infer(layout, hw, {}, false, prompt, [&](Step&& step) { emit(hw, step); }, image);
    check(done.status == Status::ok && done.stop_reason == "max_new_tokens" &&
          done.token_times.size() == positions - 4 && done.past == positions &&
          done.generated_ids.empty() && done.replayed_ids == prompt.replay_ids, "incomplete replay");
    std::cout << "{\"positions\":" << done.past << ",\"end_ns\":" << done.elapsed
              << ",\"ttft_ns\":" << done.token_times.front() << "}\n";
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4, "usage: board-sensitivity CASE IMAGE POSITIONS");
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        std::cout.exceptions(std::ios::badbit | std::ios::failbit);
        execute(argv);
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "board sensitivity: " << e.what() << '\n';
        return 2;
    }
}
