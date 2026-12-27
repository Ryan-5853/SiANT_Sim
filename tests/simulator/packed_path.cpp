// Compare phase barriers without charging a shared-resource queue twice.
// A backward walk selects the latest completed predecessor at each join;
// queueing for other endpoints remains part of the selected transaction.
#include "siant/session.hpp"
#include <algorithm>
#include <array>
#include <iostream>
#include <stdexcept>
#include <vector>
using namespace siant;
using namespace siant::llama;
namespace {
void ok(bool x, const char* why) {
    if (!x) throw std::runtime_error(why);
}
enum Index {
    Elapsed, Uart, Control, ControlWait, Ddr, DdrWait, Compute, Issue,
    SyncW, SyncOther, Wait, Async, DmaBusy, Overlap, IssueOverlap,
    Request, Reply, Attempts, Fetched, Flushed, Selected0, Selected1, Selected2,
    Selected3, Ties, Count
};
using Data = std::array<Time, Count>;

void account(Data& s, const LogicalBatch& b, const Transaction& tx, bool tie, const Layout& layout) {
    ok(tx.status == Status::ok && tx.request_frames == 1 && tx.response_frames == 1 && !tx.cancelled,
       "transaction failure");
    Data m{};
    m[Elapsed] = tx.end_ns - tx.ready_ns;
    m[Selected0 + (b.endpoint % 128)] = 1;
    m[Ties] = tie;
    m[Request] = tx.request_bytes;
    m[Reply] = tx.response_bytes;
    m[Attempts] = 1;
    m[Fetched] = tx.data_read_bytes;
    m[Flushed] = tx.data_write_bytes;
    std::array<Slot, 16> transfers{};
    Size n = 0;
    // Charge blocking WAIT only, never the entire asynchronous transfer.
    // The second identity checks where every hidden nanosecond went.
    for (const auto& e : tx.events) {
        const auto& t = e.slot;
        const auto dt = t.end - t.start, wait = t.start - t.ready;
        if (e.type == "wait_end") m[Wait] += dt;
        if (e.type != "request_start" && e.type != "response_start" &&
                e.type != "transfer_start" && e.type != "instruction_start") continue;
        ok(t.start >= t.ready && t.end >= t.start && t.end <= tx.end_ns, "slot");
        if (e.resource == "uart_tx" || e.resource == "uart_rx") {
            ok(!wait, "unmodelled UART queue");
            m[Uart] += dt;
        } else if (e.resource == "control") {
            m[Control] += dt;
            m[ControlWait] += wait;
        } else if (e.resource == "ddr") {
            m[Ddr] += dt;
            m[DdrWait] += wait;
        } else if (e.resource == "data") {
            ok(!wait, "unmodelled data queue");
            m[DmaBusy] += dt;
            const auto& op = b.records.at(e.instruction);
            if (is_async(op.op)) {
                m[Async] += dt;
                transfers.at(n++) = t;
            } else {
                const bool weight = is_load(op.op) &&
                                    (op.a[0] == layout.local("W").address || op.a[0] == layout.local("W_next").address);
                m[weight ? SyncW : SyncOther] += dt;
            }
        } else if (e.resource == "cpu") {
            ok(!wait, "unmodelled CPU queue");
            const auto code = b.records.at(e.instruction).op;
            const bool kernel = code >= Op::dot && code <= Op::unpack4;
            m[kernel ? Compute : Issue] += dt;
            for (Size i = 0; i < n; ++i) {
                const auto a = std::max(t.start, transfers[i].start);
                const auto z = std::min(t.end, transfers[i].end);
                if (z > a) m[kernel ? Overlap : IssueOverlap] += z - a;
            }
        } else throw std::runtime_error("unsupported service");
    }
    Time charge = 0;
    for (Size i = Uart; i <= Wait; i++) charge += m[i];
    ok(charge == m[Elapsed], "unattributed elapsed");
    ok(m[Async] == m[Wait] + m[Overlap] + m[IssueOverlap], "hidden payload inconsistency");
    ok(m[DmaBusy] == m[Async] + m[SyncW] + m[SyncOther], "DMA");
    for (Size i = 0; i < Count; i++) s[i] += m[i];
}

std::string key(const Mark& m) {
    auto n = m.stage;
    if (n == "q_proj" || n == "k_proj" || n == "v_proj") return "qkv";
    if (n == "gate_proj" || n == "up_proj") return "gate_up";
    return n;
}

void emit(const Step& step, const Layout& layout) {
    const auto& plan = step.program;
    const auto& all = step.schedule.transactions;
    ok(step.schedule.status == Status::ok && step.host_read.has_value() && step.logits.empty() &&
       !all.empty() && all.size() == plan.batches.size(), "run");
    std::map<std::string, Data> groups;
    Time at = step.schedule.elapsed;
    // Ties select the lowest batch ID. Other endpoints can contribute
    // queue delay, which is already charged to the waiting transaction.
    auto end = std::max_element(all.begin(), all.end(), [](const auto& a, const auto& b) {
        return a.end_ns < b.end_ns;
    });
    auto index = static_cast<Size>(end - all.begin() + 1);
    bool tie = false;
    while (index) {
        const auto& tx = all.at(index - 1);
        const auto& b = plan.batches.at(index - 1);
        ok(tx.end_ns == at, "hole at barrier");
        account(groups[key(plan.marks.at(index - 1))], b, tx, tie, layout);
        at = tx.ready_ns;
        Size latest = 0, matches = 0;
        for (Size p : b.predecessors) {
            ok(p && p < index && all.at(p - 1).end_ns <= at, "predecessor");
            if (all[p - 1].end_ns == at) {
                if (!latest || p < latest) latest = p;
                ++matches;
            }
        }
        ok(bool(latest) == bool(at), "no explicit latest");
        index = latest;
        tie = matches > 1;
    }
    const auto r = step.host_read.value();
    ok(r.start == step.start_ns + step.schedule.elapsed && r.end == step.end_ns, "Host gap");
    std::cout << "@ " << step.program.position << " " << step.start_ns << " " << step.end_ns << " " << r.end - r.start << "\n";
    for (const auto& [name, v] : groups) {
        std::cout << name;
        for (auto n : v) std::cout << " " << n;
        std::cout << "\n";
    }
    std::cout << "-\n";
    for (bool reply : {false,true})
        for (const auto& tx : all) {
            const auto& x = reply ? tx.response : tx.request;
            std::cout.write(reinterpret_cast<const char*>(x.data()), static_cast<std::streamsize>(x.size()));
        }
    std::cout.flush();
}
} // namespace
int main(int argc, char** argv) {
    try {
        ok(argc == 4, "expected DATA_Bps BAUD VERIFIED_IMAGE");
        std::string_view rate = argv[1], baud = argv[2];
        ok((rate == "52000000" || rate == "64000000") &&
           (baud == "3000000" || (baud == "2400000" && rate == "52000000")), "unsupported profile");
        Hardware hw;
        if (rate == "52000000") hw.data.bytes_per_second = 52'000'000;
        if (baud == "2400000") hw.baud = 2'400'000;
        const auto layout = make_layout(smollm2(Precision::w4a8), {4, 128, 128, Strategy::paired, 2, NormPolicy::stream}, hw);
        Session session(layout, hw, {}, false, argv[3]);
        ok(session.start().status == Status::ok, "startup");
        std::array<Size, 16> ids{};
        for (auto& id : ids) ok((std::cin >> id) && id && id < layout.model.vocabulary, "invalid replay token");
        std::cin >> std::ws;
        ok(std::cin.eof(), "trailing input");
        std::cout.exceptions(std::ios::failbit | std::ios::badbit);
        for (auto id : ids) emit(session.submit(id, session.past() < 5 ? "prefill" : "decode"), layout);
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "paired path: " << e.what() << '\n';
        return 2;
    }
}
