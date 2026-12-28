// Optional Timing-only study of the exclusive interval after a verified MCU
// reply. Nothing here is linked into a deployed planner or measured as UART.
#include "check.hpp"
#include "wave_plan.hpp"
#include "siant/session.hpp"
#include "../../src/runtime/exchange.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <fstream>
#include <iostream>
#include <set>

namespace siant::detail {
namespace {
struct Trial {
    bool wave = false;
    std::uint32_t baud = 3'000'000;
    Time gap = 0;
};

Trial trial; // One trial per process, no shared state across runs.

Hardware transport(Hardware h) {
    CHECK(h.baud == 3'000'000 && !h.host_dispatch_ns && h.bits_per_byte == 10);
    CHECK(trial.baud == 3'000'000 || (trial.baud == 2'400'000 && !trial.gap));
    h.baud = trial.baud;
    return h;
}
} // namespace

// Keep the real physical end, timer cancellation, CPU, asynchronous DMA and
// serialization intact. Only publish success to the graph after a local gap.
// The graph includes the implicit FIFO edge to every next same-route request.
class GapExchange {
    Exchange wire_;
    Clock& clock_;
    Key key_;
    Time hold_;
public:
    GapExchange(Endpoint& ep, Hardware h, Policy policy, Route route,
                std::span<const Instruction> batch, ReplyFilter filter,
                Directions& dir, Clock& clock, Resource& command, Resource& data, std::uint32_t id)
        : wire_(ep,transport(h),policy,route,batch,std::move(filter),dir,clock,command,data,id),
          clock_(clock), key_{route.endpoint,id,0}, hold_(ep.is_fabric() ? 0 : trial.gap) {}

    void start(std::function<void(Status)> done, Resource* host) {
        if (!hold_) return wire_.start(std::move(done),host);
        wire_.start([this,done=std::move(done)](Status status) {
            if (status != Status::ok) return done(status);
            clock_.post(plus_ns(clock_.now(),hold_),Phase::arrive,key_,
                        [done] { done(Status::ok); });
        },host);
    }
    Transaction take() { return wire_.take(); }
};
} // namespace siant::detail

// Instantiate the unmodified scheduler with the wrapper above. Its private
// graph, queue arbitration and clock are the same as in run_cluster. Rename
// both exported functions; the regular siant_core still owns the originals.
#define Exchange GapExchange
#define run_cluster wave_gap_cluster
#define finish_cluster wave_gap_finish_cluster
#include "../../src/runtime/cluster.cpp"
#undef finish_cluster
#undef run_cluster
#undef Exchange

namespace siant::llama {
Program wave_gap_step(const Layout& l, const Hardware& h, Size p, Size token,
                      std::span<const Size> generations) {
    return detail::trial.wave ? wave_plan_step(l,h,p,token,generations)
                              : wave::base_step(l,h,p,token,generations);
}
} // namespace siant::llama

namespace {
using namespace siant;
using namespace siant::llama;
using detail::trial;

Time release(const Transaction& t) {
    return plus_ns(t.end_ns,t.route.endpoint < 4 ? trial.gap : 0);
}

struct Chain {
    Time uart = 0, body = 0, fabric = 0, hold = 0;
    Time control = 0, control_queue = 0, ddr = 0, ddr_queue = 0;
    std::uint32_t mcu = 0;
};

struct Summary {
    Time ddr = 0, queue = 0, uart = 0, ack = 0, mcu = 0, body = 0;
    std::uint64_t request_bytes = 0, reply_bytes = 0, ddr_jobs = 0;
    Chain path;

    explicit Summary(const Step& step) {
        const auto& all = step.schedule.transactions;
        const auto& batches = step.program.batches;
        CHECK(all.size() == batches.size() && !all.empty());
        std::array<Size,132> previous{};
        std::vector<Size> parents(all.size());
        std::vector<Time> serial(all.size());
        Size last = 0;
        auto later = [&](Size i, Size j) {
            if (!i) return j;
            if (!j) return i;
            const auto a = release(all.at(i-1)), b = release(all.at(j-1));
            return a == b ? std::min(i,j) : a > b ? i : j;
        };
        for (Size i = 0; i < all.size(); ++i) {
            const auto& b = batches[i];
            const auto& t = all[i];
            CHECK(t.status == Status::ok && !t.cancelled && t.reply_ns == t.end_ns &&
                  t.request_frames == 1 && t.response_frames == 1 && t.route.endpoint == b.endpoint);
            CHECK(t.request_bytes == 20+32*b.records.size() && t.response_bytes == 52);
            CHECK(t.end_ns == plus_ns(t.ready_ns,t.elapsed));
            request_bytes += t.request_bytes;
            reply_bytes += t.response_bytes;
            // Test the actual notification boundary, including explicit edges
            // from other queues, rather than assuming the plan is serial.
            auto parent = previous.at(b.endpoint);
            for (Size p : b.predecessors) {
                CHECK(p && p <= i);
                parent = later(parent,p);
            }
            EQ(t.ready_ns,parent ? release(all[parent-1]) : 0);
            parents[i] = parent;
            previous[b.endpoint] = i+1;
            last = later(last,i+1);
            unsigned wires = 0;
            for (const auto& e : t.events) {
                const auto dt = e.slot.end-e.slot.start;
                if (e.type == "transfer_start" && e.resource == "ddr") {
                    ddr += dt;
                    queue += e.slot.start-e.slot.ready;
                    ++ddr_jobs;
                }
                if (e.type != "request_start" && e.type != "response_start") continue;
                const bool tx = wires++ == 0;
                CHECK((e.type == "request_start") == tx);
                if (b.endpoint >= 128) {
                    CHECK(e.resource == "control" && dt == 1520);
                    continue;
                }
                CHECK(e.resource == (tx ? "uart_tx" : "uart_rx"));
                EQ(e.slot.ready,e.slot.start);
                EQ(tx ? e.slot.start : e.slot.end,tx ? t.ready_ns : t.end_ns);
                EQ(dt,duration_ns(10*(tx ? t.request_bytes : t.response_bytes),trial.baud));
                serial[i] += dt;
            }
            EQ(wires,2u);
            if (b.endpoint < 4) {
                CHECK(serial[i] && serial[i] <= t.elapsed);
                ++mcu;
                uart += serial[i];
                body += t.elapsed-serial[i];
                ack += release(t)-t.end_ns;
            }
        }
        EQ(release(all.at(last-1)),step.schedule.elapsed);
        for (Size id = last; id; id = parents[id-1]) {
            const auto& t = all[id-1];
            if (t.route.endpoint < 4) {
                path.uart += serial[id-1];
                path.body += t.elapsed-serial[id-1];
                path.hold += release(t)-t.end_ns;
                ++path.mcu;
            } else {
                path.fabric += t.elapsed;
                for (const auto& e : t.events) {
                    if (e.type != "request_start" && e.type != "response_start" &&
                        e.type != "transfer_start") continue;
                    const auto dt = e.slot.end-e.slot.start;
                    const auto delay = e.slot.start-e.slot.ready;
                    if (e.resource == "ddr") {
                        path.ddr += dt;
                        path.ddr_queue += delay;
                    } else {
                        CHECK(e.resource == "control");
                        path.control += dt;
                        path.control_queue += delay;
                    }
                }
            }
        }
        EQ(path.fabric,path.control+path.control_queue+path.ddr+path.ddr_queue);
        EQ(path.uart+path.body+path.fabric+path.hold,step.schedule.elapsed);
        EQ(ack,mcu*trial.gap);
        CHECK(step.host_read && step.host_read->start == step.start_ns+step.schedule.elapsed &&
              step.host_read->end == step.end_ns && step.host_read->end-step.host_read->start == 614700);
        ddr += step.host_read->end-step.host_read->start;
    }

    void emit(const Step& step) const {
        const auto& all = step.schedule.transactions;
        std::cout << "{\"position\":" << step.program.position << ",\"input_id\":" << step.program.input_id
                  << ",\"elapsed_ns\":" << step.end_ns-step.start_ns
                  << ",\"frames\":" << all.size() << ",\"mcu_frames\":" << mcu
                  << ",\"request_bytes\":" << request_bytes << ",\"reply_bytes\":" << reply_bytes
                  << ",\"uart_busy_ns\":" << uart << ",\"hold_ns\":" << ack
                  << ",\"ddr_busy_ns\":" << ddr << ",\"ddr_queue_ns\":" << queue
                  << ",\"ddr_jobs\":" << ddr_jobs+1
                  << ",\"path_uart_ns\":" << path.uart << ",\"path_body_ns\":" << path.body
                  << ",\"path_fabric_ns\":" << path.fabric << ",\"path_hold_ns\":" << path.hold
                  << ",\"body_ns\":" << body << ",\"path_control_ns\":" << path.control
                  << ",\"path_control_queue_ns\":" << path.control_queue
                  << ",\"path_ddr_ns\":" << path.ddr << ",\"path_ddr_queue_ns\":" << path.ddr_queue
                  << ",\"path_mcu\":" << path.mcu << "}\n";
        for (bool tx : {true,false}) {
            for (const auto& t : all) {
                const auto& bytes = tx ? t.request : t.response;
                std::cout.write(reinterpret_cast<const char*>(bytes.data()),static_cast<std::streamsize>(bytes.size()));
            }
        }
    }
};

// The physical responses beat the deadline. Holding an ACK must not
// trigger a retransmission or stall another MCU or the shared DDR.
void fixture() {
    trial = {true,3'000'000,300'000};
    Fabric f;
    const Bytes seed(65'536,0x5a);
    CHECK(f.ddr().allocate({0,65'536},false,seed));
    Endpoint m0(f.windows(),0), m1(f.windows(),1), q0(f,0), q1(f,1);
    std::array<Endpoint*,4> ep{&m0,&m1,&q0,&q1};
    for (auto* e : ep) EQ(Runtime(*e,{},{}).reset(1).status,Status::ok);
    const std::array<LogicalBatch,7> plan{{
        {0,{{Op::nop}}, {},{}}, {1,{{Op::nop},{Op::nop}}, {},{}},
        {128,{{Op::prefetch,{0,1,0,0,65'536}}}, {},{}},
        {129,{{Op::prefetch,{1,1,0,0,65'536}}}, {},{}},
        {0,{{Op::nop}}, {},{}}, // implicit FIFO only
        {128,{{Op::drop,{0,1}}}, {1},{}}, // explicit cross-queue edge
        {129,{{Op::drop,{1,1}}}, {},{}}
    }};
    auto result = wave_gap_cluster(ep,plan,{},{500'000,1,true},nullptr,{});
    finish_cluster(result,ep,f.windows());
    EQ(result.status,Status::ok);
    const auto& all = result.transactions;
    const auto& first = all.at(0);
    EQ(first.end_ns,346768u);
    EQ(release(first),646768u);
    EQ(all.at(4).start_ns,release(first));
    EQ(all.at(5).ready_ns,release(first));
    EQ(all.at(6).ready_ns,all.at(3).end_ns);
    EQ(result.elapsed,2*release(first));
    CHECK(first.end_ns < all.at(1).end_ns && all.at(1).end_ns < release(first));
    bool overlap = false;
    for (const auto& e : all.at(3).events) {
        if (e.type == "transfer_start" && e.resource == "ddr")
            overlap = e.slot.start < first.end_ns && first.end_ns < e.slot.end &&
                      e.slot.end < release(first) && e.slot.start > e.slot.ready;
    }
    CHECK(overlap && f.windows().idle());
    for (const auto& t : all) CHECK(t.request_frames == 1 && t.response_frames == 1);
    auto failed = wave_gap_cluster(ep,std::span(plan).first(1),{},{346'767,0,true},nullptr,{});
    EQ(failed.status,Status::timeout);
    EQ(failed.elapsed,346767u);
    CHECK(!failed.transactions.at(0).reply);
}

std::uint32_t number(std::string_view text) {
    std::uint32_t n = 0;
    const auto [p,ec] = std::from_chars(text.data(),text.data()+text.size(),n);
    CHECK(ec == std::errc{} && p == text.data()+text.size() && text == std::to_string(n));
    return n;
}

void run(char** argv) {
    const std::string_view fmt(argv[1]), kind(argv[2]);
    CHECK(fmt == "w4a8" || fmt == "w8a8");
    CHECK(kind == "base" || kind == "wave");
    Hardware h;
    h.data.bytes_per_second = number(argv[3]);
    CHECK(h.data.bytes_per_second == 52'000'000 || h.data.bytes_per_second == 64'000'000);
    trial = {kind == "wave",number(argv[4]),number(argv[5])};
    CHECK(trial.gap <= 1'000'000);
    detail::transport(h);
    const auto n = number(argv[6]);
    CHECK(n == 1 || n == 16 || n == 512);
    std::vector<Size> ids(n);
    for (auto& id : ids) {
        std::string text;
        CHECK(std::cin >> text);
        id = number(text);
        CHECK(id < 49152);
    }
    std::cin >> std::ws;
    CHECK(std::cin.eof() && ids.front() == 504 && std::filesystem::is_empty("."));
    const auto prec = fmt == "w4a8" ? Precision::w4a8 : Precision::w8a8;
    const auto l = wave_layout(smollm2(prec),{4,128,128,Strategy::paired,2,NormPolicy::stream},h);
    // Timing needs input validity and image size only. Never read model values.
    const std::filesystem::path image("placeholder");
    {
        std::ofstream file(image,std::ios::binary);
        file.seekp(static_cast<std::streamoff>(l.image_bytes-1));
        file.put('\0');
        CHECK(file.good());
    }
    Session s(l,h,{1'000'000'000,0,true},false,image);
    EQ(s.start().status,Status::ok);
    for (Size p = 0; p < n; ++p) {
        const auto step = s.submit(ids[p],p < 5 ? "prefill" : "decode");
        CHECK(step.schedule.status == Status::ok && step.past_after == p+1 &&
              step.logits.empty() && step.checkpoints.empty());
        Summary(step).emit(step);
    }
}
} // namespace

int main(int argc, char** argv) {
    try {
        std::ios::sync_with_stdio(false);
        std::cout.exceptions(std::ios::failbit | std::ios::badbit);
        if (argc == 2 && std::string_view(argv[1]) == "--fixture") {
            fixture();
            return 0;
        }
        CHECK(argc == 7);
        run(argv);
        std::cout.flush();
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
