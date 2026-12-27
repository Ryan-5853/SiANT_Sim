// Closed Full replay: the next input comes from the live device logits.
// Output is a bounded position header, request stream, reply stream and
// committed F32 checkpoints, followed at EOF by a second read of KV.
#include "packed_plan.hpp"
#include "replay_stream.hpp"

#include <array>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

void raw(View bytes) {
    std::cout.write(reinterpret_cast<const char*>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
}

struct Meter {
    std::uint64_t mcu = 0, records = 0, uart = 0, requests = 0, replies = 0;
    std::uint64_t reads = 0, writes = 0, load = 0, store = 0, macs = 0, waits = 0, blocked = 0;
    std::uint64_t commits = 0, segments = 0, kv_read = 0, kv_write = 0;
    Time compute = 0, overlap = 0, payload = 0, wait = 0, command = 0, control = 0, ddr = 0;
    std::size_t peak = 0;
    std::array<bool,180> flushed{};

    void observe(const Layout& layout, const Step& step, std::size_t i) {
        const auto& b = step.program.batches.at(i);
        const auto& mark = step.program.marks.at(i);
        const auto& tx = step.schedule.transactions.at(i);
        check(tx.status == Status::ok && !tx.cancelled && tx.request_frames == 1 &&
              tx.response_frames == 1 && tx.route.endpoint == b.endpoint &&
              tx.request.size() == tx.request_bytes && tx.response.size() == tx.response_bytes &&
              tx.instructions == b.records.size() && b.records.size() <= 16, "invalid transaction");
        for (auto p : b.predecessors) check(p && p <= i, "unserializable batch");
        requests += tx.request_bytes;
        replies += tx.response_bytes;
        reads += tx.ddr_read_bytes;
        writes += tx.ddr_write_bytes;
        load += tx.data_read_bytes;
        store += tx.data_write_bytes;
        macs += tx.macs;
        if (b.endpoint < 128) {
            ++mcu;
            records += b.records.size();
            peak = std::max(peak,b.records.size());
            for (const auto& op : b.records) waits += op.op == Op::wait;
            uart += tx.request_bytes+tx.response_bytes;
        }
        if (mark.tensor == "Kcache" || mark.tensor == "Vcache") {
            kv_read += tx.ddr_read_bytes;
            kv_write += tx.ddr_write_bytes;
            if (tx.ddr_write_bytes) {
                const auto& f = b.records.at(0);
                const bool key = mark.tensor == "Kcache";
                const auto l = mark.layer.value(), h = mark.head.value();
                const auto r = layout.cache(key,l,h,step.program.position,1);
                auto& done = flushed.at((l*3+h)*2+(key ? 0 : 1));
                check(!done && f.op == Op::flush && !f.a[3] && f.a[2] == r.address &&
                      f.a[4] == r.size && r.size == tx.ddr_write_bytes, "wrong or duplicate KV write");
                done = true;
            }
        }
        std::array<Slot,16> cpu{}, dma{};
        Size nc = 0, nd = 0;
        for (const auto& ev : tx.events) {
            const auto& s = ev.slot;
            const auto dt = s.end-s.start;
            if (ev.type == "wait_end") { ++blocked; wait += dt; }
            if (ev.type != "request_start" && ev.type != "response_start" &&
                ev.type != "transfer_start" && ev.type != "instruction_start") continue;
            if (ev.resource == "data") {
                dma.at(nd++) = s;
                payload += dt;
                ++commits;
                segments += (b.records.at(ev.instruction).a[3]+4095)/4096;
            } else if (ev.resource == "cpu") {
                const auto op = b.records.at(ev.instruction).op;
                if (op >= Op::dot && op <= Op::unpack4) { cpu.at(nc++) = s; compute += dt; }
            } else if (ev.resource == "ddr") ddr += dt;
            else if (ev.resource == "control") control += dt;
            else if (ev.resource == "uart_tx" || ev.resource == "uart_rx") command += dt;
            else throw std::runtime_error("unknown resource");
        }
        for (Size c = 0; c < nc; ++c) for (Size d = 0; d < nd; ++d) {
            const auto a = std::max(cpu[c].start,dma[d].start), z = std::min(cpu[c].end,dma[d].end);
            if (z > a) overlap += z-a;
        }
    }

    void emit(const Layout& layout, const Step& step, Size best) {
        const auto& transactions = step.schedule.transactions;
        check(transactions.size() == step.program.batches.size(), "missing workload transaction");
        for (std::size_t i = 0; i < transactions.size(); ++i) observe(layout,step,i);
        check(reads == load && writes == store && std::ranges::all_of(flushed,[](bool x){return x;}),
              "incomplete transfer or KV write");
        const auto host = step.host_read.value();
        check(host.start == step.start_ns+step.schedule.elapsed && host.end == step.end_ns,
              "wrong Host read boundary");
        std::cout << "{\"position\":" << step.program.position << ",\"input_id\":" << step.program.input_id
                  << ",\"top1\":" << best << ",\"start_ns\":" << step.start_ns << ",\"end_ns\":" << step.end_ns
                  << ",\"frames\":" << transactions.size() << ",\"mcu_frames\":" << mcu
                  << ",\"mcu_records\":" << records << ",\"record_peak\":" << peak
                  << ",\"uart_bytes\":" << uart << ",\"request_bytes\":" << requests
                  << ",\"reply_bytes\":" << replies << ",\"load_bytes\":" << load
                  << ",\"store_bytes\":" << store << ",\"macs\":" << macs
                  << ",\"kv_read_bytes\":" << kv_read << ",\"kv_write_bytes\":" << kv_write
                  << ",\"dma_commits\":" << commits << ",\"dma_segments\":" << segments
                  << ",\"waits\":" << waits << ",\"blocked_waits\":" << blocked << ",\"wait_ns\":" << wait
                  << ",\"dma_busy_ns\":" << payload << ",\"overlap_ns\":" << overlap
                  << ",\"compute_busy_ns\":" << compute << ",\"uart_busy_ns\":" << command
                  << ",\"control_busy_ns\":" << control << ",\"host_read_ns\":" << host.end-host.start
                  << ",\"ddr_busy_ns\":" << ddr+host.end-host.start << "}\n";
        for (bool reply : {false,true})
            for (const auto& tx : transactions) raw(reply ? tx.response : tx.request);
    }
};

void snapshot(const Layout& layout, const Session& s, Size p, bool kv_only) {
    auto region = [&](SharedRegion r) {
        const auto data = s.committed(r);
        check(data.size() == r.size,"uncommitted read");
        raw(data);
    };
    for (Size l = 0; l < 30; ++l) {
        auto field = [&](std::string_view id) { region(layout.tensor(layer_name(l,id)).region); };
        if (!kv_only) { field("q"); field("q_rope"); }
        for (Size h = 0; h < 3; ++h)
            for (bool key : {true,false}) region(layout.cache(key,l,h,p,1));
        if (!kv_only) { field("heads"); field("h"); field("x"); }
    }
    if (!kv_only) region(layout.tensor("logits").region);
}

void run(char** argv) {
    Hardware hw;
    hw.data.bytes_per_second = number(argv[1]);
    const auto count = number(argv[2]);
    check((count == 1 || count == 16 || count == 512) &&
          to_string(hw.data.bytes_per_second) == argv[1] && to_string(count) == argv[2],
          "expected canonical decimals and 1, 16 or 512 positions");
    const auto l = packed_layout(smollm2(Precision::w4a8),
                                  {4,128,128,Strategy::paired,2,NormPolicy::stream},hw);
    const std::filesystem::path image(argv[3]);
    check(image.is_absolute() && std::filesystem::is_regular_file(image) &&
          std::filesystem::file_size(image) == l.image_bytes, "expected verified image");
    check(std::filesystem::is_empty("."), "requires empty working directory");
    std::ios::sync_with_stdio(false);
    std::cout.exceptions(std::ios::failbit | std::ios::badbit);
    Session s(l,hw,{},true,image);
    check(s.start().status == Status::ok,"startup failed");
    write_layout(l,hw);
    std::cout << "{\"precision\":\"w4a8\",\"schedule\":\"paired\",\"norm_policy\":\"stream\""
              << ",\"data_Bps\":" << hw.data.bytes_per_second << ",\"peak_axi\":" << l.peak_axi
              << ",\"peak_dtcm\":" << l.peak_dtcm << ",\"ddr_bytes\":" << l.ddr_bytes
              << ",\"locals\":";
    write_locals(std::cout,l);
    std::cout << "}\n";
    constexpr std::array<Size,5> prompt{504,3575,282,4649,314};
    Size token = 0;
    for (Size p = 0; p < count; ++p) {
        const bool prefill = p < prompt.size();
        auto step = s.submit(prefill ? prompt[p] : token,prefill ? "prefill" : "decode");
        check(step.schedule.status == Status::ok && step.past_after == p+1 && s.ready() &&
              step.checkpoints.size() == 30 && step.logits.size() == 49152,"failed Full position");
        token = greedy(step.logits);
        check(p < 4 || token, "unexpected EOS");
        Meter{}.emit(l,step,token);
        snapshot(l,s,p,false);
        std::cout.flush();
    }
    // No feedback of the final predicted token. Re-read the entire committed prefix.
    for (Size p = 0; p < count; ++p) snapshot(l,s,p,true);
    std::cout.flush();
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4,"usage: siant-packed-run {52000000|64000000} {1|16|512} VERIFIED_WEIGHTS");
        run(argv);
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "packed run: " << e.what() << '\n';
        return 2;
    }
}
