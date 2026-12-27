// Test-only bounded stream from the production Timing session. Requests and
// replies follow logical batch order, not the virtual port start-time order.
// Python consumes one position at a time and keeps only counters and digests.
#include "replay_stream.hpp"

#include <array>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

struct Node {
    Time cpu = 0, compute = 0, uart = 0, dma = 0, wait = 0, overlap = 0, queue = 0;
    std::uint64_t request = 0, response = 0;
};

struct Position {
    std::array<Node, 4> nodes{};
    std::array<std::optional<std::pair<Size, Time>>, 8> windows{};
    Time control = 0, control_queue = 0, ddr = 0, ddr_queue = 0, occupied = 0;
    std::uint64_t requests = 0, replies = 0, reads = 0, writes = 0, load = 0, store = 0;
    std::uint64_t kv_read = 0, kv_write = 0, norm = 0, macs = 0, commits = 0, segments = 0;
    Size adjacent_reversals = 0;

    void open(Size w, Size gen, Time start) {
        check(!windows.at(w), "overlapping window lifetimes");
        windows[w] = std::pair{gen, start};
    }

    void close(Size w, Size gen, Time end) {
        auto& use = windows.at(w);
        check(use && use->first == gen && use->second < end, "missing window lifetime");
        occupied += end - use->second;
        use.reset();
    }

    void observe(const Transaction& tx, const LogicalBatch& batch, const Mark& label,
                 const Layout& layout) {
        check(tx.status == Status::ok && !tx.cancelled && tx.request_frames == 1 &&
              tx.response_frames == 1 && tx.request.size() == tx.request_bytes &&
              tx.response.size() == tx.response_bytes && tx.route.endpoint == batch.endpoint &&
              tx.instructions == batch.records.size(), "expected a successful single exchange");
        auto& node = nodes.at(batch.endpoint & 127);
        requests += tx.request_bytes;
        replies += tx.response_bytes;
        if (batch.endpoint < 128) {
            node.request += tx.request_bytes;
            node.response += tx.response_bytes;
        }
        reads += tx.ddr_read_bytes;
        writes += tx.ddr_write_bytes;
        load += tx.data_read_bytes;
        store += tx.data_write_bytes;
        macs += tx.macs;
        if (label.tensor == "Kcache" || label.tensor == "Vcache") {
            kv_read += tx.ddr_read_bytes;
            kv_write += tx.ddr_write_bytes;
        }
        if (tx.ddr_read_bytes && layout.tensor(label.tensor).role == Role::norm)
            norm += tx.ddr_read_bytes;

        // Within a batch, CPU services and DMA services are each serialized.
        // Count only compute/DMA intersections, as in the regular CLI.
        std::array<Slot, max_records> compute{}, dma{};
        Size nc = 0, nd = 0;
        for (const auto& ev : tx.events) {
            const auto& s = ev.slot;
            const Time cost = s.end - s.start;
            if (ev.type == "wait_end") {
                node.wait += cost;
                continue;
            }
            if (ev.type != "request_start" && ev.type != "response_start" &&
                ev.type != "transfer_start" && ev.type != "instruction_start") continue;
            check(s.ready <= s.start && s.start <= s.end && s.end <= tx.end_ns, "bad service interval");
            if (ev.resource == "control") {
                control += cost;
                control_queue += s.start - s.ready;
                const auto& op = batch.records.front();
                if (ev.type == "request_start" && op.op == Op::reserve)
                    open(op.a[0], op.a[1], s.end);
            } else if (ev.resource == "uart_tx" || ev.resource == "uart_rx") {
                node.uart += cost;
            } else if (ev.resource == "ddr") {
                ddr += cost;
                ddr_queue += s.start - s.ready;
                const auto& op = batch.records.front();
                if (op.op == Op::prefetch) open(op.a[0], op.a[1], s.start);
                else if (op.op == Op::flush) close(op.a[0], op.a[1], s.end);
                else throw std::runtime_error("unexpected DDR request");
            } else if (ev.resource == "data") {
                node.dma += cost;
                node.queue += s.start - s.ready;
                dma.at(nd++) = s;
                const auto& op = batch.records.at(ev.instruction);
                check(is_dma(op.op), "not a DMA record");
                if (is_load(op.op)) close(op.a[1], op.a[2], s.end);
                ++commits;
                segments += (op.a[3] + 4095) / 4096;
            } else if (ev.resource == "cpu") {
                node.cpu += cost;
                const auto code = batch.records.at(ev.instruction).op;
                if (code >= Op::dot && code <= Op::unpack4) {
                    node.compute += cost;
                    compute.at(nc++) = s;
                }
            } else throw std::runtime_error("unsupported service");
        }
        for (Size i = 0; i < nc; ++i)
            for (Size j = 0; j < nd; ++j) {
                const auto start = std::max(compute[i].start, dma[j].start);
                const auto end = std::min(compute[i].end, dma[j].end);
                if (start < end) node.overlap += end - start;
            }
    }

    void emit(const Step& step, const Layout& layout) {
        const auto& run = step.schedule;
        const auto& plan = step.program;
        check(run.status == Status::ok && step.host_read && step.checkpoints.empty() && step.logits.empty() &&
              step.past_after == plan.position + 1 && run.transactions.size() == plan.batches.size(),
              "incomplete timing position");
        const auto& host = *step.host_read;
        check(host.start == step.start_ns + run.elapsed && host.end == step.end_ns, "host read boundary");
        Time previous = 0;
        for (std::size_t i = 0; i < run.transactions.size(); ++i) {
            const auto& tx = run.transactions[i];
            if (tx.start_ns < previous) ++adjacent_reversals;
            previous = tx.start_ns;
            observe(tx, plan.batches[i], plan.marks.at(i), layout);
        }
        check(reads == load && writes == store, "unbalanced DMA and DDR");
        for (const auto& w : windows) check(!w, "occupied window at a barrier");
        const auto host_ns = host.end - host.start;
        std::cout << "{\"position\":" << plan.position << ",\"input_id\":" << plan.input_id
                  << ",\"phase\":\"" << step.phase << "\",\"start_ns\":" << step.start_ns
                  << ",\"end_ns\":" << step.end_ns << ",\"frames\":" << run.transactions.size()
                  << ",\"request_bytes\":" << requests << ",\"reply_bytes\":" << replies
                  << ",\"adjacent_start_reversals\":" << adjacent_reversals
                  << ",\"load_bytes\":" << load << ",\"store_bytes\":" << store
                  << ",\"dma_commits\":" << commits << ",\"dma_segments\":" << segments
                  << ",\"macs\":" << macs << ",\"kv_read_bytes\":" << kv_read
                  << ",\"kv_write_bytes\":" << kv_write << ",\"norm_read_bytes\":" << norm
                  << ",\"host_ddr_read_bytes\":" << layout.tensor("logits").region.size
                  << ",\"host_read_ns\":" << host_ns << ",\"ddr_busy_ns\":" << ddr + host_ns
                  << ",\"ddr_wait_ns\":" << ddr_queue << ",\"control_busy_ns\":" << control
                  << ",\"control_wait_ns\":" << control_queue << ",\"window_total_ns\":" << occupied
                  << ",\"nodes\":[";
        bool comma = false;
        for (const auto& n : nodes) {
            if (comma) std::cout << ',';
            comma = true;
            std::cout << "{\"cpu_busy_ns\":" << n.cpu << ",\"compute_busy_ns\":" << n.compute
                      << ",\"dma_busy_ns\":" << n.dma << ",\"dma_queue_ns\":" << n.queue
                      << ",\"overlap_ns\":" << n.overlap << ",\"wait_ns\":" << n.wait
                      << ",\"uart_busy_ns\":" << n.uart << ",\"request_bytes\":" << n.request
                      << ",\"reply_bytes\":" << n.response << '}';
        }
        std::cout << "]}\n";
        // Byte counts in the preceding JSON line delimit both streams.
        for (bool response : {false, true})
            for (const auto& tx : run.transactions) {
                const auto& data = response ? tx.response : tx.request;
                std::cout.write(reinterpret_cast<const char*>(data.data()), static_cast<std::streamsize>(data.size()));
            }
        std::cout.flush();
    }
};

Size parse(std::string_view digits) {
    check(!digits.empty() && (digits.size() == 1 || digits.front() != '0'), "invalid decimal");
    return number(digits);
}

void execute(char** argv) {
    const auto prec = option(argv[2], {Precision::f32, Precision::w8a8, Precision::w4a8});
    const auto schedule = option(argv[3], {Strategy::pipeline, Strategy::paired});
    const auto rate = parse(argv[4]);
    check(rate == 64000000 || rate == 52000000, "unsupported payload rate");
    const auto model = std::string_view(argv[1]) == "smollm2" ? smollm2(prec) : tiny(argv[1], prec);
    const auto count = parse(argv[6]);
    check(count && count <= model.capacity - 4, "bad number of replay IDs");
    std::filesystem::path image;
    if (model.external) {
        image = argv[5];
        check(image.is_absolute() && std::filesystem::is_regular_file(image), "expected verified image path");
    } else check(std::string_view(argv[5]) == "-", "Tiny expects no image");
    Prompt prompt;
    prompt.max_new_tokens = count;
    prompt.eos = 0;
    for (Size i = 0; i < 5+count; ++i) {
        char line[12];
        std::cin.getline(line, sizeof line);
        check(std::cin.good(), "incomplete or oversized input");
        const Size id = parse({line, static_cast<std::size_t>(std::cin.gcount()-1)});
        check(id && id < model.vocabulary, "token outside non-EOS trajectory");
        (i < 5 ? prompt.prompt_ids : prompt.replay_ids).push_back(id);
    }
    check(std::cin.peek() == std::char_traits<char>::eof(), "trailing input");
    if (model.external)
        check(prompt.prompt_ids == std::vector<Size>{504,3575,282,4649,314}, "wrong prompt");
    Hardware hw;
    hw.data.bytes_per_second = rate;
    Options opts{4, model.external ? 128u : 2u, model.external ? 128u : 16u, schedule, 2, NormPolicy::stream};
    const auto layout = make_layout(model, opts, hw);
    check(std::filesystem::is_empty("."), "expected empty working directory");
    write_layout(layout, hw);
    std::cout << "{\"precision\":\"" << name(prec) << "\",\"schedule\":\"" << name(schedule)
              << "\",\"norm_policy\":\"stream\",\"data_Bps\":" << rate
              << ",\"peak_axi\":" << layout.peak_axi << ",\"peak_dtcm\":" << layout.peak_dtcm
              << ",\"ddr_bytes\":" << layout.ddr_bytes << ",\"locals\":";
    write_locals(std::cout, layout);
    std::cout << "}\n";
    const auto observed = infer(layout, hw, {}, false, prompt, [&](Step&& step) {
        Position{}.emit(step, layout);
    }, image);
    check(observed.status == Status::ok && observed.stop_reason == "max_new_tokens" &&
          observed.generated_ids.empty() && observed.replayed_ids == prompt.replay_ids &&
          observed.token_times.size() == count && observed.past == count+4, "unexpected replay end");
    std::cout << "{\"positions\":" << observed.past << ",\"sim_time_ns\":" << observed.elapsed
              << ",\"ttft_ns\":" << observed.token_times.front() << "}\n";
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 7, "usage: siant-stream-timing MODEL PRECISION SCHEDULE DATA_Bps IMAGE SELECTION_COUNT");
        std::ios::sync_with_stdio(false);
        std::cin.tie(nullptr);
        std::cout.exceptions(std::ios::badbit | std::ios::failbit);
        execute(argv);
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "timing replay: " << error.what() << '\n';
        return 2;
    }
}
