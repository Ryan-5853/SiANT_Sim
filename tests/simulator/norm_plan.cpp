#include "norm_plan.hpp"

#include <algorithm>
#include <array>
#include <bit>
#include <tuple>

namespace siant::llama {
namespace {
using Records = std::vector<Instruction>;

void require(bool ok, const char* reason) {
    if (!ok) throw std::invalid_argument(reason);
}

void profile(const Layout& l, const Hardware& hw) {
    static const auto ref = make_layout(smollm2(Precision::w8a8),
        {4,128,128,Strategy::paired,2,NormPolicy::stream}, Hardware{});
    auto spec = [](const Hardware& h) {
        return std::tie(h.storage.ddr_bytes,h.storage.windows,h.storage.window_bytes,
            h.pools.axi_bytes,h.pools.dtcm_bytes,h.clock_hz,h.baud,h.bits_per_byte,
            h.dispatch_cycles,h.records,h.data.setup_ns,h.data.turnaround_ns,
            h.control.bytes_per_second,h.control.setup_ns,h.control.turnaround_ns,
            h.ddr.bytes_per_second,h.ddr.setup_ns,h.ddr.turnaround_ns,h.host_dispatch_ns);
    };
    const Hardware lab;
    require(!hw.cpu_cost && spec(hw) == spec(lab) &&
            (hw.data.bytes_per_second == 52'000'000 || hw.data.bytes_per_second == 64'000'000),
            "requires lab-4 at 52 or 64 MB/s");
    auto shape = [](const Model& m) {
        return std::tie(m.id,m.precision,m.layers,m.hidden,m.intermediate,m.heads,m.kv_heads,
                        m.dim,m.vocabulary,m.capacity,m.theta,m.epsilon,m.external);
    };
    const auto& o = l.options;
    require(shape(l.model) == shape(ref.model) && o.paired() && o.norms == NormPolicy::stream &&
            o.nodes == 4 && o.windows_per_node == 2 && o.block == 128 && o.tile_rows == 128,
            "requires SmolLM2 W8A8, paired, 4x2, stream, block/tile 128");
    require(l.peak_axi == 222080 && l.peak_dtcm == 2368 && !l.norm_reserved_bytes &&
            l.ddr_bytes == ref.ddr_bytes && l.image_bytes == ref.image_bytes &&
            l.indices == ref.indices && l.tensors.size() == ref.tensors.size() &&
            l.locals.size() == ref.locals.size(), "wrong W8A8 allocation");
    auto tensor = [](const Tensor& t) {
        return std::tie(t.name,t.type,t.role,t.rows,t.columns,t.ordinal,t.region.address,t.region.size);
    };
    for (std::size_t i = 0; i < l.tensors.size(); ++i)
        require(tensor(l.tensors[i]) == tensor(ref.tensors[i]), "DDR alias or extent changed");
    for (std::size_t i = 0; i < l.locals.size(); ++i) {
        const auto& a = l.locals[i];
        const auto& b = ref.locals[i];
        require(a.name == b.name && a.region == b.region && a.occupied == b.occupied,
                "local alias or allocation changed");
    }
}

bool norm(const Mark& m) {
    return m.stage == "input_norm" || m.stage == "post_norm" || m.stage == "final_norm";
}

// Only node zero's bank zero loses generations. Omitted PREFETCH X and
// LOAD X batches each have one direct predecessor in the original chain.
Program rewrite(const Layout& l, const Program& base) {
    Program out{base.position,base.input_id,{},{},base.generations};
    out.batches.reserve(base.batches.size());
    out.marks.reserve(base.marks.size());
    std::vector<Size> ids(base.batches.size()+1);
    Size omitted = 0;
    auto emit = [&](Size i, LogicalBatch b) {
        for (auto& parent : b.predecessors) {
            require(parent && parent <= i && ids.at(parent), "unsupported forward dependency");
            parent = ids[parent];
        }
        for (auto& op : b.records) {
            if (!is_dma(op.op) && op.op != Op::prefetch && op.op != Op::reserve && op.op != Op::flush)
                continue;
            const Size k = is_dma(op.op) ? 1 : 0;
            if (!op.a[k]) {
                require(op.a[k+1] > omitted, "window generation underflow");
                op.a[k+1] -= omitted;
            }
        }
        out.batches.push_back(std::move(b));
        out.marks.push_back(base.marks.at(i));
        ids.at(i+1) = static_cast<Size>(out.batches.size());
    };
    for (Size i = 0; i < base.batches.size();) {
        if (!norm(base.marks.at(i))) {
            emit(i,base.batches[i]);
            ++i;
            continue;
        }
        require(i >= 6 && i+6 <= base.batches.size(), "truncated paired normalization");
        ++omitted;
        ids[i+1] = ids[i]; // Gain prefetch now waits for the producer's FLUSH.
        emit(i+1,base.batches[i+1]);
        ids[i+3] = ids[i+2];
        emit(i+3,base.batches[i+3]);
        auto merged = base.batches[i+4];
        merged.records.at(0).a[1] = l.local(omitted == 1 ? "X" : "Y").address;
        merged.records.insert(merged.records.begin(),base.batches[i+2].records.at(1));
        emit(i+4,std::move(merged));
        emit(i+5,base.batches[i+5]);
        i += 6;
    }
    require(omitted == 61 && out.generations.at(0) >= omitted, "wrong norm count");
    out.generations[0] -= omitted;
    return out;
}

// Independently walk the transformed request stream. A successful LOAD
// consumes its entire ticket. STORE leaves an occupied output until FLUSH.
struct WindowCheck {
    struct Ticket { Size bytes = 0; bool output = false, stored = false; };
    std::array<Ticket,8> tickets{};
    std::vector<Size> generation;

    void inspect(const LogicalBatch& b) {
        require(!b.records.empty() && b.records.size() <= (b.endpoint < 128 ? 16u : 1u),
                "invalid batch count");
        for (const auto& op : b.records) {
            const bool dma = is_dma(op.op);
            if (!dma && op.op != Op::prefetch && op.op != Op::reserve && op.op != Op::flush) continue;
            const Size slot = op.a[dma ? 1 : 0], g = op.a[dma ? 2 : 1];
            require(slot < 8 && b.endpoint == slot % 4 + (dma ? 0 : 128), "window owner");
            auto& t = tickets[slot];
            auto& prev = generation.at(slot);
            if (dma) {
                require(g == prev && t.bytes && t.bytes == op.a[3] && !t.stored &&
                        is_load(op.op) != t.output, "bad DMA ticket");
                if (t.output) t.stored = true;
                else t = {};
            } else if (op.op == Op::flush) {
                require(g == prev && t.output && t.stored && op.a[4] == t.bytes, "bad FLUSH");
                t = {};
            } else {
                const bool out = op.op == Op::reserve;
                const Size bytes = op.a[out ? 2 : 4];
                require(!t.bytes && bytes && bytes <= 65536 && prev != UINT32_MAX && g == prev+1,
                        "generation reuse or oversized transfer");
                prev = g;
                t = {bytes,out,false};
            }
        }
    }
};

// The provenance chain is local to this position. The old read named an
// exact DDR object. Require its producer to be immediately before the gain,
// with no opportunity to overwrite X/Y, and the FLUSH to gate the whole norm.
void check_norm(const Layout& l, Size ordinal, const Program& original, Size offset,
                const Program& actual, Size index) {
    const bool embedding = ordinal == 0, final = ordinal == 60, post = ordinal%2 != 0;
    const auto layer = ordinal/2;
    const auto stage = final ? "final_norm" : post ? "post_norm" : "input_norm";
    const auto producer = embedding ? "embedding" : post ? "attention_residual" : "ffn_residual";
    const auto& source = l.tensor(embedding ? "input" : post ? layer_name(layer,"h")
                                                             : layer_name(layer-1,"x"));
    const auto& gain = l.tensor(final ? "model.norm.weight" :
        layer_name(layer,post ? "post_attention_layernorm.weight" : "input_layernorm.weight"));
    const auto& output = l.tensor(final ? "final" : "u");
    const auto x = l.local("X").address, y = l.local("Y").address, g = l.local("G").address;
    const Size input = embedding ? x : y, n = 576, bytes = 4*n;
    const auto address = [](const Tensor& t) { return static_cast<Size>(t.region.address); };
    const auto transfer = [&](Op op, Size w, Size gen, const Tensor& t) -> Instruction {
        return {op,{w,gen,address(t),0,bytes}};
    };
    const auto rms = [&](Size a) -> Instruction {
        return {Op::rmsnorm,{y,a,g,1,n,std::bit_cast<Size>(l.model.epsilon)},1};
    };
    const auto& old = original.batches;
    require(ordinal <= 60 && index >= 6 && offset+6 <= old.size() &&
            index+4 <= actual.batches.size(), "wrong producer or norm length");
    const auto old_g = old.at(offset).records.at(0).a[1];
    const auto gain_g = old.at(offset+1).records.at(0).a[1];
    const Instruction load{Op::load,{g,4,gain_g,bytes}};
    const auto expected = [&](const Program& program, Size i, Size ep, const Records& records) {
        const auto& b = program.batches.at(i);
        require(b.endpoint == ep && b.records == records &&
                b.predecessors == std::vector<Size>{i}, "unexpected norm owner, operand or edge");
    };
    expected(original,offset,128,{transfer(Op::prefetch,0,old_g,source)});
    expected(original,offset+1,128,{transfer(Op::prefetch,4,gain_g,gain)});
    expected(original,offset+2,0,{{Op::load,{x,0,old_g,bytes}},load});
    expected(original,offset+3,128,{{Op::reserve,{0,old_g+1,bytes}}});
    expected(original,offset+4,0,{rms(x),{Op::store,{y,0,old_g+1,bytes}}});
    expected(original,offset+5,128,{transfer(Op::flush,0,old_g+1,output)});

    const auto producer_g = actual.batches.at(index-1).records.at(0).a[1];
    const Instruction op = embedding
        ? Instruction{Op::dequantize,{x,l.local("W").address,l.local("S").address,1,n},2}
        : Instruction{Op::add,{y,x,g,n},1};
    require(actual.marks.at(index-2).stage == producer &&
            actual.marks.at(index-1).tensor == source.name, "wrong local activation source");
    expected(actual,index-2,0,{op,{Op::store,{input,0,producer_g,bytes}}});
    expected(actual,index-1,128,{transfer(Op::flush,0,producer_g,source)});
    const Size next = producer_g+1;
    expected(actual,index,128,{transfer(Op::prefetch,4,gain_g,gain)});
    expected(actual,index+1,128,{{Op::reserve,{0,next,bytes}}});
    expected(actual,index+2,0,{load,rms(input),{Op::store,{y,0,next,bytes}}});
    expected(actual,index+3,128,{transfer(Op::flush,0,next,output)});
    for (Size i = 0; i < 4; ++i) {
        const auto& mark = actual.marks.at(index+i);
        require(mark.stage == stage && mark.layer == (final ? std::optional<Size>{} : layer) &&
                mark.tensor == (i ? output.name : gain.name), "wrong normalization metadata");
    }
}

void audit(const Layout& l, const Program& raw, const Program& actual, std::span<const Size> start) {
    require(start.size() == 8 && raw.position == actual.position && raw.input_id == actual.input_id &&
            actual.batches.size() == actual.marks.size() && actual.batches.size()+122 == raw.batches.size(),
            "wrong plan boundaries");
    WindowCheck windows{{},{start.begin(),start.end()}};
    for (const auto& b : actual.batches) windows.inspect(b);
    require(windows.generation == actual.generations &&
            std::ranges::all_of(windows.tickets,[](const auto& t){ return !t.bytes; }),
            "wrong final window ownership");

    // Independently match every unmodified batch to the ordinary planner.
    // Only the old chain's final FLUSH may be an external dependency.
    auto label = [](const Mark& m) {
        return std::tie(m.layer,m.stage,m.tensor,m.head,m.first_row,m.rows);
    };
    std::vector<Size> remap(raw.batches.size()+1);
    Size index = 0, offset = 0, count = 0;
    while (offset < raw.batches.size()) {
        if (norm(raw.marks.at(offset))) {
            check_norm(l,count,raw,offset,actual,index);
            index += 4;
            offset += 6;
            ++count;
        } else {
            const auto& old = raw.batches.at(offset);
            const auto& b = actual.batches.at(index);
            require(old.endpoint == b.endpoint && old.block == b.block &&
                    old.predecessors.size() == b.predecessors.size() &&
                    old.records.size() == b.records.size() &&
                    label(raw.marks.at(offset)) == label(actual.marks.at(index)), "wrong stage or owner");
            for (std::size_t p = 0; p < old.predecessors.size(); ++p) {
                const Size parent = remap.at(old.predecessors[p]);
                require(parent && parent == b.predecessors[p], "lost stage or publication edge");
            }
            for (std::size_t i = 0; i < b.records.size(); ++i) {
                auto op = b.records[i];
                if (is_dma(op.op) && !op.a[1]) op.a[2] += count;
                if (b.endpoint == 128 && !op.a[0]) op.a[1] += count;
                require(op == old.records[i], "unrelated instruction or data changed");
            }
            ++index;
            ++offset;
        }
        remap.at(offset) = index;
    }
    require(count == 61 && index == actual.batches.size(), "incomplete normalization coverage");
}
} // namespace

Layout norm_layout(Model m, Options o, const Hardware& hw) {
    auto l = make_layout(std::move(m),o,hw);
    profile(l,hw);
    return l;
}

void verify_norm_plan(const Layout& l, const Hardware& h, const Program& actual,
                      std::span<const Size> start) {
    profile(l,h);
    audit(l,plan_step(l,h,actual.position,actual.input_id,start),actual,start);
}

Program norm_plan_step(const Layout& l, const Hardware& h, Size position, Size token,
                       std::span<const Size> start) {
    profile(l,h);
    const auto original = plan_step(l,h,position,token,start);
    auto result = rewrite(l,original);
    audit(l,original,result,start);
    return result;
}
} // namespace siant::llama
