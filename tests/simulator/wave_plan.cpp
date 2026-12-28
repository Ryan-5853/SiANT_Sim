// Two independent changes selected by projection, never by link speed.
// A tail transfer fits in the final STORE frame. Splitting an interior pair
// spends a command header and a reply to overlap two distinct window banks.
#include "wave_plan.hpp"
#include "norm_plan.hpp"
#include "packed_plan.hpp"
#include <algorithm>
#include <array>
#include <stdexcept>

namespace siant::llama {
namespace {
using Records = std::vector<Instruction>;
void valid(bool x, const char* msg) {
    if (!x) throw std::runtime_error(msg);
}
Size rows(std::span<const Instruction> ops) {
    Size n = 0;
    for (const auto& op : ops) if (op.op == Op::gemv) n += op.a[3];
    return n;
}
bool one(const LogicalBatch& batch, Op op) {
    return batch.records.size() == 1 && batch.records.front().op == op;
}
bool pre(const LogicalBatch& batch, Size bank) {
    return batch.endpoint >= 128 && batch.endpoint < 132 &&
           one(batch,Op::prefetch) && batch.records.front().a[0] == (batch.endpoint-128u)+4*bank;
}
bool candidate(const Mark& m, bool four, bool final) {
    if (m.stage == "lm_head") return !final;
    if (four && !final) return false;
    if (final && !four) return m.stage == "q_proj" || m.stage == "o_proj" || m.stage == "down_proj";
    return m.stage == "gate_proj" || m.stage == "up_proj";
}
Size cut(const Records& ops) {
    valid(ops.back() == Instruction{Op::wait,{1}}, "async completion");
    Size boundary = 0;
    for (Size i = 0; i < ops.size(); ++i)
        if (ops.at(i).op == Op::load_async) boundary = i;
    valid(boundary && ops[boundary].a[4] == 1, "no second transfer");
    return boundary;
}
void chain(const Program& plan, Size start, Size length) {
    const auto& m = plan.marks.at(start);
    for (Size i = 1; i < length; ++i) {
        const auto& mark = plan.marks.at(start+i);
        valid(mark.layer == m.layer && mark.stage == m.stage &&
              plan.batches[start+i].predecessors == std::vector<Size>{start+i}, "nonlinear slice");
    }
}
// Keep the final weight in its prefetched window. The preceding MCU now
// needs only bank 0, so bank 1 DDR service can overlap its execution.
Program shift(const Program& old, bool four) {
    auto out = old;
    Size changes = 0;
    for (Size i = 0; i+5 < old.batches.size(); ++i) {
        const auto* x = &old.batches[i];
        if (!candidate(old.marks[i],four,true) || !pre(x[0],0) || !pre(x[1],1) ||
            !one(x[3],Op::reserve) || !one(x[5],Op::flush)) continue;
        const auto ep = x[2].endpoint;
        valid(ep < 4 && ep == x[4].endpoint && x[3].records[0].a[0] == ep &&
              x[4].records.back().op == Op::store, "tail owner");
        chain(old,i,6);
        auto& earlier = out.batches[i+2];
        auto& last = out.batches[i+4];
        auto& a = earlier.records;
        auto& b = last.records;
        const auto j = cut(a);
        valid(a[j].a[1] == ep+4u && a[0].a[1] == ep, "tail bank");
        const auto n = rows(std::span(a).subspan(j));
        auto& m = out.marks.at(i+2);
        auto& f = out.marks.at(i+4);
        valid(n && rows(a) == m.rows && rows(b) == f.rows &&
              m.first_row.value()+m.rows == f.first_row.value(), "tail mark");
        m.rows -= n;
        if (!m.rows) m.tensor = out.marks[i].tensor;
        f.first_row = f.first_row.value()-n;
        f.rows += n;
        b.insert(b.begin(),a.begin()+j,a.end());
        a.resize(j);
        if (earlier.block) last.block = *earlier.block+(m.rows ? 1u : 0u);
        earlier.predecessors = {i+1};
        out.batches[i+3].predecessors = {i+2,i+3};
        ++changes;
        i += 5;
    }
    valid(changes == (four ? 120u : 360u), "changed shift count");
    return out;
}

// Only asynchronous pairs in long streams are separated. Keep the initial
// X/W and S/W frames and final STORE frame intact. P0 for the next pair
// must wait for the previous C0 and the preceding Fabric job. Both P1
// and C0 must also wait for the preceding C1 to release its ticket.
Program split(const Program& old, bool four) {
    Program out{old.position,old.input_id,{},{},old.generations};
    const auto& b = old.batches;
    std::vector<Size> map(b.size()+1);
    Size prev0 = 0, prev1 = 0, prevp = 0, changes = 0;
    auto copy = [&](Size i) {
        auto item = b[i];
        for (auto& t : item.predecessors) {
            valid(t && t <= i && map.at(t), "forward parent");
            t = map[t];
        }
        out.batches.push_back(std::move(item));
        out.marks.push_back(old.marks[i]);
        map[i+1] = static_cast<Size>(out.batches.size());
    };
    for (Size i = 0; i < b.size();) {
        bool pair = i+2 < b.size() && candidate(old.marks[i],four,false) &&
                    pre(b[i],0) && pre(b[i+1],1) &&
                    b[i+2].records.front().op == Op::load_async;
        if (!pair) {
            if (prev1 && pre(b[i],0) && i+1 < b.size() && one(b[i+1],Op::reserve)) {
                chain(old,i,2);
                valid(b[i+1].records[0].a[0] == (b[i].endpoint-128u)+4 &&
                      b[i].predecessors == std::vector<Size>{i}, "tail bank release");
                copy(i++);
                out.batches.back().predecessors = {prevp,prev0};
                copy(i++);
                out.batches.back().predecessors.push_back(prev1);
            } else copy(i++);
            prev0 = prev1 = prevp = 0;
            continue;
        }
        chain(old,i,3);
        const auto ep = b[i+2].endpoint;
        const auto& ops = b[i+2].records;
        const auto j = cut(ops);
        valid(ep < 4 && ops[0].a[1] == ep && ops[j].a[1] == ep+4u &&
              ops[j-1] == Instruction{Op::wait,{1}}, "wrong pair");
        if (prev1) valid(b[i].predecessors == std::vector<Size>{i},"noncontiguous pair");
        copy(i++);
        const auto p0 = map[i];
        if (prev1) out.batches.back().predecessors = {prevp,prev0};
        copy(i++);
        const auto p1 = map[i];
        if (prev1) out.batches.back().predecessors.push_back(prev1);
        copy(i);
        const auto c0 = map[i+1];
        out.batches.back().records.resize(j);
        out.batches.back().predecessors = {p0};
        if (prev1) out.batches.back().predecessors.push_back(prev1);
        const Size n = rows(out.batches.back().records);
        valid(rows(ops) == old.marks[i].rows && n, "pair mark");
        out.marks.back().rows = n;
        copy(i++);
        auto& rest = out.batches.back();
        rest.records.erase(rest.records.begin(),rest.records.begin()+j);
        rest.predecessors = {p1,c0};
        if (rest.block) ++*rest.block;
        auto& mark = out.marks.back();
        mark.rows -= n;
        mark.first_row = mark.first_row.value()+n;
        prev0 = c0;
        prev1 = map[i];
        prevp = p1;
        ++changes;
    }
    valid(changes == (four ? 192u : 432u), "changed split count");
    return out;
}

// IDs in the batch table are 1-based. The eight FIFO frontiers also
// retain transitive edges crossing unrelated MCU and Fabric queues.
Size channel(Size ep) {
    valid(ep < 4 || (ep >= 128 && ep < 132),"unknown endpoint");
    return ep < 4 ? ep : ep-124;
}

struct Frontiers {
    using Row = std::array<Size,8>;
    std::vector<Row> seen;
    Row latest{}, ticket{};
    explicit Frontiers(std::size_t count) : seen(count+1) {}

    void visit(const LogicalBatch& b, Size id) {
        const Size slot = channel(b.endpoint);
        auto& current = seen[id];
        current = seen[latest[slot]];
        for (Size parent : b.predecessors) {
            valid(parent && parent < id,"non-forward plan");
            for (Size k = 0; k < 8; ++k)
                current[k] = std::max(current[k],seen[parent][k]);
        }
        current[slot] = latest[slot] = id;
    }
    bool ordered(Size before, Size after) const {
        return before && before < after && seen.at(after)[owner(before)] >= before;
    }
    Size owner(Size id) const {
        const auto& row = seen.at(id);
        for (Size i = 0; i < 8; ++i) if (row[i] == id) return i;
        throw std::logic_error("unvisited parent");
    }
    void window(Size id, const Instruction& op) {
        const bool dma = is_dma(op.op);
        if (!dma && op.op != Op::prefetch && op.op != Op::reserve && op.op != Op::flush) return;
        auto& last = ticket.at(op.a[dma ? 1 : 0]);
        // The next use of a bank waits for the entire consuming batch.
        valid(!last || ordered(last,id),"missing window completion");
        last = id;
    }
};

bool same_stage(const Mark& a, const Mark& b) {
    return a.layer == b.layer && a.stage == b.stage;
}
} // namespace

namespace wave {
Program base_step(const Layout& l, const Hardware& h, Size p, Size token, std::span<const Size> gen) {
    if (l.model.precision == Precision::w4a8) return packed_plan_step(l,h,p,token,gen);
    return norm_plan_step(l,h,p,token,gen);
}

void verify(const Program& base, const Program& changed) {
    valid(base.position == changed.position && base.input_id == changed.input_id &&
          base.generations == changed.generations && !base.batches.empty() &&
          base.marks.size() == base.batches.size() && changed.marks.size() == changed.batches.size(),
          "changed input, generations or marks");
    // Match individual instructions, not just total counts. Include the
    // endpoint, phase, all zero padding, event slot, operands and generation.
    struct Origin { Size batch; const Instruction* record; };
    std::array<std::vector<Origin>,8> reference;
    std::array<std::size_t,8> cursor{};
    for (Size i = 0; i < base.batches.size(); ++i) {
        const auto& b = base.batches[i];
        for (const auto& op : b.records)
            reference[channel(b.endpoint)].push_back({i+1,&op});
    }
    Frontiers proof(changed.batches.size());
    std::vector<Size> first(base.batches.size()+1), last(first.size());
    for (Size i = 0; i < changed.batches.size(); ++i) {
        const auto& b = changed.batches[i];
        const auto route = channel(b.endpoint);
        valid(!b.records.empty() && b.records.size() <= (route < 4 ? 16u : 1u),"record limit");
        proof.visit(b,i+1);
        Size pending = 0;
        for (const auto& op : b.records) {
            valid(cursor[route] < reference[route].size(),"unexpected operation");
            const auto saved = reference[route][cursor[route]++];
            valid(same_stage(base.marks[saved.batch-1],changed.marks[i]) &&
                  op == *saved.record,"changed phase or operation");
            if (!first[saved.batch]) first[saved.batch] = i+1;
            last[saved.batch] = i+1;
            proof.window(i+1,op);
            if (is_async(op.op)) {
                valid(!pending && op.a[4] == 1,"unexpected DMA event");
                pending = 1;
            }
            if (op.op == Op::wait) {
                valid(pending && op.a[0] == pending,"unbound WAIT");
                pending = 0;
            }
        }
        valid(!pending,"asynchronous DMA crosses a frame");
    }
    for (Size k = 0; k < 8; ++k)
        valid(cursor[k] == reference[k].size(),"lost endpoint records");
    // Only intra-projection ordering between the two banks may be relaxed.
    // All stage and cross-owner dependencies still cover whole source batches.
    for (Size i = 0; i < base.batches.size(); ++i) {
        const auto& b = base.batches[i];
        for (Size parent : b.predecessors) {
            const auto& src = base.batches.at(parent-1);
            if (b.endpoint%128 == src.endpoint%128 &&
                same_stage(base.marks[i],base.marks[parent-1]) &&
                (candidate(base.marks[i],false,true) || candidate(base.marks[i],false,false))) continue;
            valid(proof.ordered(last[parent],first[i+1]),"lost input or publication edge");
        }
    }
}
} // namespace wave

Layout wave_layout(Model m, Options o, const Hardware& h) {
    if (m.precision == Precision::w4a8) return packed_layout(std::move(m),o,h);
    return norm_layout(std::move(m),o,h);
}

Program wave_plan_step(const Layout& l, const Hardware& h, Size p, Size token,
                       std::span<const Size> gen) {
    const bool four = l.model.precision == Precision::w4a8;
    const auto base = wave::base_step(l,h,p,token,gen);
    auto result = split(shift(base,four),four);
    wave::verify(base,result);
    return result;
}
} // namespace siant::llama
