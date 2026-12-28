// Full, single-factor W8A8 experiment. No frozen token, value or timing
// inputs except the five prompt IDs. stdout follows the packed-run stream.
#include "norm_plan.hpp"
#include "replay_stream.hpp"

#include <array>

namespace {
using namespace siant;
using namespace siant::llama;
using namespace siant::test;

void bytes(View data) {
    std::cout.write(reinterpret_cast<const char*>(data.data()),static_cast<std::streamsize>(data.size()));
}

void snapshot(const Session& s, const Layout& l, Size position, bool cache_only) {
    auto read = [&](SharedRegion r) {
        const auto data = s.committed(r);
        check(data.size() == r.size,"missing committed observation");
        bytes(data);
    };
    for (Size layer = 0; layer < l.model.layers; ++layer) {
        auto get = [&](std::string_view id) { read(l.tensor(layer_name(layer,id)).region); };
        if (!cache_only) { get("q"); get("q_rope"); }
        for (Size head = 0; head < l.model.kv_heads; ++head)
            for (bool key : {true,false}) read(l.cache(key,layer,head,position,1));
        if (!cache_only) { get("heads"); get("h"); get("x"); }
    }
    if (!cache_only) read(l.tensor("logits").region);
}

struct Metrics {
    std::uint64_t mcu = 0, records = 0, request = 0, reply = 0, uart = 0;
    std::uint64_t load = 0, store = 0, macs = 0, commits = 0, segments = 0;
    std::uint64_t kv_read = 0, kv_write = 0, gains = 0, waits = 0, blocked = 0;
    Time compute = 0, overlap = 0, wait = 0, data = 0, serial = 0, control = 0, ddr = 0;
    std::size_t peak = 0;
    std::array<bool,180> current{};

    void collect(const Layout& l, const Step& step, std::size_t i) {
        const auto& b = step.program.batches.at(i);
        const auto& mark = step.program.marks.at(i);
        const auto& t = step.schedule.transactions.at(i);
        check(t.status == Status::ok && !t.cancelled && t.request_frames == 1 && t.response_frames == 1 &&
              t.route.endpoint == b.endpoint && t.instructions == b.records.size() &&
              t.request_bytes == t.request.size() && t.response_bytes == t.response.size(),"invalid response");
        request += t.request_bytes;
        reply += t.response_bytes;
        load += t.data_read_bytes;
        store += t.data_write_bytes;
        macs += t.macs;
        if (b.endpoint < 128) {
            ++mcu;
            records += b.records.size();
            peak = std::max(peak,b.records.size());
            uart += t.request_bytes+t.response_bytes;
            for (const auto& op : b.records) waits += op.op == Op::wait;
        }
        if (t.ddr_read_bytes && l.tensor(mark.tensor).role == Role::norm) gains += t.ddr_read_bytes;
        if (mark.tensor == "Kcache" || mark.tensor == "Vcache") {
            kv_read += t.ddr_read_bytes;
            kv_write += t.ddr_write_bytes;
            if (t.ddr_write_bytes) {
                const bool k = mark.tensor == "Kcache";
                const auto layer = mark.layer.value(), head = mark.head.value();
                const auto r = l.cache(k,layer,head,step.program.position,1);
                const auto& f = b.records.at(0);
                auto& seen = current.at(6*layer+2*head+(k ? 0u : 1u));
                check(!seen && f.op == Op::flush && !f.a[3] && f.a[2] == r.address &&
                      f.a[4] == r.size && r.size == t.ddr_write_bytes,"invalid KV publication");
                seen = true;
            }
        }
        std::array<Slot,16> dma{}, kernels{};
        Size nd = 0, nc = 0;
        for (const auto& e : t.events) {
            const auto& s = e.slot;
            const auto ns = s.end-s.start;
            if (e.type == "wait_end") { ++blocked; wait += ns; }
            if (e.type != "request_start" && e.type != "response_start" &&
                e.type != "transfer_start" && e.type != "instruction_start") continue;
            if (e.resource == "data") {
                dma.at(nd++) = s;
                data += ns;
                ++commits;
                segments += (b.records.at(e.instruction).a[3]+4095)/4096;
            } else if (e.resource == "cpu") {
                const auto op = b.records.at(e.instruction).op;
                if (op >= Op::dot && op <= Op::unpack4) {
                    kernels.at(nc++) = s;
                    compute += ns;
                }
            } else if (e.resource == "ddr") ddr += ns;
            else if (e.resource == "control") control += ns;
            else if (e.resource == "uart_tx" || e.resource == "uart_rx") serial += ns;
            else throw std::runtime_error("unknown resource");
        }
        for (Size c = 0; c < nc; ++c) for (Size d = 0; d < nd; ++d) {
            const auto start = std::max(kernels[c].start,dma[d].start);
            const auto end = std::min(kernels[c].end,dma[d].end);
            if (start < end) overlap += end-start;
        }
    }

    void emit(const Layout& l, const Step& step, Size best) {
        const auto& work = step.schedule.transactions;
        check(work.size() == step.program.batches.size(), "missing transactions");
        for (std::size_t i = 0; i < work.size(); ++i) collect(l,step,i);
        const auto host = step.host_read.value();
        check(host.start == step.start_ns+step.schedule.elapsed && host.end == step.end_ns &&
              gains == 61*2304 && std::ranges::all_of(current,[](bool b){return b;}),
              "incomplete normalization, KV or Host read");
        std::cout << "{\"position\":" << step.program.position << ",\"input_id\":" << step.program.input_id
                  << ",\"top1\":" << best << ",\"start_ns\":" << step.start_ns << ",\"end_ns\":" << step.end_ns
                  << ",\"frames\":" << work.size() << ",\"mcu_frames\":" << mcu
                  << ",\"mcu_records\":" << records << ",\"record_peak\":" << peak
                  << ",\"uart_bytes\":" << uart << ",\"request_bytes\":" << request
                  << ",\"reply_bytes\":" << reply << ",\"load_bytes\":" << load
                  << ",\"store_bytes\":" << store << ",\"macs\":" << macs
                  << ",\"kv_read_bytes\":" << kv_read << ",\"kv_write_bytes\":" << kv_write
                  << ",\"norm_read_bytes\":" << gains << ",\"dma_commits\":" << commits
                  << ",\"dma_segments\":" << segments << ",\"waits\":" << waits
                  << ",\"blocked_waits\":" << blocked << ",\"wait_ns\":" << wait
                  << ",\"dma_busy_ns\":" << data << ",\"overlap_ns\":" << overlap
                  << ",\"compute_busy_ns\":" << compute << ",\"uart_busy_ns\":" << serial
                  << ",\"control_busy_ns\":" << control << ",\"host_read_ns\":" << host.end-host.start
                  << ",\"ddr_busy_ns\":" << ddr+host.end-host.start << "}\n";
        for (const auto& t : work) bytes(t.request);
        for (const auto& t : work) bytes(t.response);
    }
};

void run(char** argv) {
    Hardware hw;
    hw.data.bytes_per_second = number(argv[1]);
    const auto count = number(argv[2]);
    check((count == 1 || count == 16 || count == 512) &&
          to_string(hw.data.bytes_per_second) == argv[1] && to_string(count) == argv[2],
          "expected canonical decimals and 1, 16 or 512 positions");
    const auto l = norm_layout(smollm2(Precision::w8a8),
                                {4,128,128,Strategy::paired,2,NormPolicy::stream},hw);
    const std::filesystem::path image(argv[3]);
    check(image.is_absolute() && std::filesystem::is_regular_file(image) &&
          std::filesystem::file_size(image) == l.image_bytes && std::filesystem::is_empty("."),
          "expected verified image and empty working directory");
    std::ios::sync_with_stdio(false);
    std::cout.exceptions(std::ios::failbit | std::ios::badbit);
    Session s(l,hw,{},true,image);
    check(s.start().status == Status::ok,"startup failed");
    write_layout(l,hw);
    std::cout << "{\"precision\":\"w8a8\",\"schedule\":\"paired\",\"norm_policy\":\"stream\""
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
        check(p < 4 || token,"unexpected EOS");
        Metrics{}.emit(l,step,token);
        snapshot(s,l,p,false);
        std::cout.flush();
    }
    for (Size p = 0; p < count; ++p) snapshot(s,l,p,true);
    std::cout.flush();
}
} // namespace

int main(int argc, char** argv) {
    try {
        check(argc == 4,"usage: siant-norm-run {52000000|64000000} {1|16|512} VERIFIED_WEIGHTS");
        run(argv);
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "normalization run: " << e.what() << '\n';
        return 2;
    }
}
