// Closed experiment. Validate the exact existing paired projections before
// changing their transfers. Never use this pass as a generic tensor optimizer.
#include "packed_plan.hpp"

#include <algorithm>
#include <array>
#include <tuple>

namespace siant::llama {
namespace {
using Records = std::vector<Instruction>;
void require(bool value, const char* what) {
    if (!value) throw std::invalid_argument(what);
}

void profile(const Model& m, Options o, const Hardware& hw) {
    const auto expected = smollm2(Precision::w4a8);
    const auto signature = [](const Model& a) {
        return std::tie(a.id, a.precision, a.layers, a.hidden, a.intermediate, a.heads, a.kv_heads,
                        a.dim, a.vocabulary, a.capacity, a.theta, a.epsilon, a.external);
    };
    require(signature(m) == signature(expected) && o.paired() && o.nodes == 4 &&
            o.windows_per_node == 2 && o.block == 128 && o.tile_rows == 128 &&
            o.norms == NormPolicy::stream, "requires SmolLM2 W4A8 paired 4x2 stream, block/tile 128");
    const Hardware lab;
    const auto spec = [](const Hardware& h) {
        return std::tie(h.storage.ddr_bytes, h.storage.windows, h.storage.window_bytes,
                 h.pools.axi_bytes, h.pools.dtcm_bytes, h.clock_hz, h.baud, h.bits_per_byte,
                 h.dispatch_cycles, h.records, h.data.setup_ns, h.data.turnaround_ns,
                 h.control.bytes_per_second, h.control.setup_ns, h.control.turnaround_ns,
                 h.ddr.bytes_per_second, h.ddr.setup_ns, h.ddr.turnaround_ns, h.host_dispatch_ns);
    };
    require(!hw.cpu_cost && spec(hw) == spec(lab) &&
            (hw.data.bytes_per_second == 52'000'000 || hw.data.bytes_per_second == 64'000'000),
            "unsupported lab configuration");
}

void allocations(const Layout& l, const Hardware& hw) {
    profile(l.model, l.options, hw);
    static const auto reference = make_layout(smollm2(Precision::w4a8),
        {4,128,128,Strategy::paired,2,NormPolicy::stream}, Hardware{});
    require(l.peak_axi == 222080 && l.peak_dtcm == 67456 && l.ddr_bytes == 106697216 &&
            l.image_bytes == reference.image_bytes && !l.norm_reserved_bytes &&
            l.tensors.size() == reference.tensors.size() && l.indices == reference.indices &&
            l.locals.size() == reference.locals.size(), "unexpected memory layout");
    for (std::size_t i = 0; i < l.locals.size(); ++i) {
        const auto& a = l.locals[i];
        const auto& b = reference.locals[i];
        require(a.name == b.name && a.region == b.region && a.occupied == b.occupied,
                "unexpected local alias or size");
    }
    const auto key = [](const Tensor& t) {
        return std::tie(t.name,t.type,t.role,t.rows,t.columns,t.ordinal,t.region.address,t.region.size);
    };
    for (std::size_t i = 0; i < l.tensors.size(); ++i)
        require(key(l.tensors[i]) == key(reference.tensors[i]), "unexpected DDR alias or size");
}

Size advance(Size& n) {
    require(n != UINT32_MAX, "window generation exhausted");
    return ++n;
}

bool target(std::string_view s) {
    return s == "q_proj" || s == "o_proj" || s == "down_proj" ||
           s == "gate_proj" || s == "up_proj";
}

// A node's original projection is one chain, from PREFETCH X through FLUSH Y.
// First replay this grammar against the original, checking every record and
// edge. Then emit the same microkernels with different transfer boundaries.
struct Projection {
    const Layout& layout;
    const Mark& mark;
    Size node;
    std::vector<Size>& generation;
    std::vector<Size> deps;
    const Program& original;
    Size cursor;
    Program* dest;
    Size first = 0, count = 0;

    void packet(bool fabric, Records ops, const std::string& name) {
        const auto ep = static_cast<std::uint8_t>(node + (fabric ? 128 : 0));
        require(!ops.empty() && ops.size() <= 16, "projection frame too long");
        if (!dest) {
            const auto& b = original.batches.at(cursor);
            const auto& m = original.marks.at(cursor);
            require(b.endpoint == ep && b.predecessors == deps && b.records == ops &&
                    m.stage == mark.stage && m.layer == mark.layer && m.tensor == name,
                    "unsupported source projection or dependency");
        } else {
            dest->batches.push_back({ep,std::move(ops),std::move(deps),{}});
            dest->marks.push_back({mark.layer,mark.stage,name,{},first,count});
        }
        deps = {++cursor};
    }

    Size local(std::string_view id) const { return layout.local(id).address; }

    Instruction prepare(const Tensor& t, SharedRegion part, std::string_view slot,
                        Size bank, bool write = false) {
        const auto w = node + 4 * bank;
        const auto g = advance(generation.at(w));
        require(part.size && part.size <= layout.local(slot).size && part.size <= 65536 &&
                part.address >= t.region.address &&
                part.address + part.size <= t.region.address + t.region.size, "invalid packed slice");
        if (write) packet(true, {{Op::reserve,{w,g,part.size}}}, t.name);
        else packet(true, {{Op::prefetch,{w,g,static_cast<Size>(part.address),0,part.size}}}, t.name);
        return {write ? Op::store : Op::load, {local(slot),w,g,part.size}};
    }

    void run() {
        const auto& stage = mark.stage;
        const bool q = stage == "q_proj", o = stage == "o_proj", down = stage == "down_proj";
        const bool split = !q && !o && !down;
        require(mark.layer && *mark.layer < 30 && node < 4 &&
                (!split || (stage == "gate_proj") == (node < 2)), "unsupported projection shard");
        const auto prefix = layer_name(*mark.layer,"");
        const auto& input = layout.tensor(o ? prefix+"heads" : down ? "product" : "u");
        const auto& w = layout.tensor(prefix + (q || o ? "self_attn." : "mlp.") + stage + ".weight");
        const auto& scale = layout.tensor(w.name+".scale");
        const auto& out = layout.tensor(q ? prefix+"q" : stage.substr(0,stage.size()-5));
        const Size ranks = split ? 2 : 4, k = w.columns, rows = w.rows/ranks;
        const Size begin = (node % ranks)*rows, micro = layout.local("decoded").size/k;
        require(w.type == Type::i4 && 2*w.stride() == k && k == (down ? 1536u : 576u) &&
                micro == (down ? 42u : 113u) && rows == (split ? 768u : 144u),
                "unsupported packed matrix");
        auto vector = [=](const Tensor& t) -> SharedRegion {
            return {t.region.address+begin*4,rows*4};
        };
        // Q/O: 113+31. Gate/up: three pairs, then a short tail.
        // Down: preserve the first two 42-row transfers to hide latency.
        auto width = [&](Size offset) {
            const bool pair = dest && (!down || offset >= 2*micro);
            return std::min(rows-offset, pair ? 2*micro : micro);
        };
        std::string_view active = "W", spare = "W_next";
        first = begin;
        count = rows;
        const auto x = prepare(input,input.region,"X",0);
        count = width(0);
        auto load = prepare(w,w.slice(begin,count),active,1);
        if (!dest) { load.op = Op::load_async; load.a[4] = 1; }
        Records initial{x,load,{Op::quantize,{local("codes"),local("X"),local("U"),1,k},2}};
        if (!dest) initial.push_back({Op::wait,{1}});
        packet(false,std::move(initial),w.name);

        for (Size row = 0; row < rows; ) {
            const auto start = row;
            Records ops;
            Size bank = 0;
            if (!row) {
                count = rows;
                ops.push_back(prepare(scale,vector(scale),"S",bank++));
            }
            std::optional<Instruction> store;
            for (; bank < 2 && row < rows; ++bank) {
                const Size n = width(row), next = row+n;
                if (next < rows) {
                    first = begin+next;
                    count = width(next);
                    auto pre = prepare(w,w.slice(first,count),spare,bank);
                    pre.op = Op::load_async;
                    pre.a[4] = 1;
                    ops.push_back(pre);
                }
                for (Size i = 0; i < n; i += micro) {
                    const Size size = std::min(micro,n-i), offset = 4*(row+i);
                    const Size y = local("Y")+offset;
                    ops.push_back({Op::unpack4,{local("decoded"),local(active)+i*w.stride(),size,k},4});
                    ops.push_back({Op::gemv,{y,local("decoded"),local("codes"),size,k},2});
                    ops.push_back({Op::dequantize,{y,y,local("S")+offset,1,size,local("U")},3});
                }
                if (next == rows) {
                    first = begin;
                    count = rows;
                    store = prepare(out,vector(out),"Y",bank,true);
                    ops.push_back(*store);
                } else {
                    ops.push_back({Op::wait,{1}});
                    std::swap(active,spare);
                }
                row = next;
            }
            first = begin+start;
            count = row-start;
            packet(false,std::move(ops),store ? out.name : w.name);
            if (store) {
                first = begin;
                count = rows;
                packet(true,{{Op::flush,{store->a[1],store->a[2],
                       static_cast<Size>(vector(out).address),0,rows*4}}},out.name);
            }
        }
    }
};

struct Slice {
    Size base = 0, bytes = 0;
    bool reserved = false, stored = false;
    Size local = 0;
};

struct Signature {
    using Chain = std::tuple<std::optional<Size>,std::string_view,Size>;
    std::vector<Chain> chains;
    std::vector<std::pair<Size,Instruction>> effects;
    // Normalize consecutive compressed reads to their complete DDR intervals.
    struct Read {
        Size node, base, bytes;
        bool operator==(const Read&) const = default;
    };
    std::vector<Read> compressed;
    bool operator==(const Signature&) const = default;
};

// In paired plans each node has one ordered chain per phase. All chains
// start at the previous phase's joint barrier. Changing the number of frames
// changes batch IDs, so validate each graph before comparing its structure.
void dependencies(Signature& signature, const Program& p) {
    require(p.batches.size() == p.marks.size() && p.batches.size() < UINT32_MAX,
            "inconsistent batch metadata");
    std::vector<Size> barrier, tails;
    unsigned participants = 0;
    for (Size i = 0; i < p.batches.size(); ++i) {
        const auto& mark = p.marks[i];
        const auto& b = p.batches[i];
        std::string_view stage = mark.stage;
        if (stage == "k_proj" || stage == "v_proj") stage = "q_proj";
        if (stage == "up_proj") stage = "gate_proj";
        const Size node = b.endpoint%128;
        require(node < 4, "unsupported node");
        auto& chains = signature.chains;
        const bool next = chains.empty() || std::get<0>(chains.back()) != mark.layer ||
                          std::get<1>(chains.back()) != stage;
        if (next) {
            barrier.swap(tails);
            tails.clear();
            participants = 0;
        }
        if (next || std::get<2>(chains.back()) != node) {
            require(!(participants & (1u<<node)) && b.predecessors == barrier,
                    "wrong node or phase barrier");
            participants |= 1u << node;
            tails.push_back(i+1);
            chains.emplace_back(mark.layer,stage,node);
        } else {
            require(b.predecessors.size() == 1 && b.predecessors.front() == i,
                    "not a contiguous node chain");
            tails.back() = i+1;
        }
    }
}

// Resolve each compressed operand back to DDR. Comparing only local operands
// would either reject legitimate bank changes or miss a shifted/aliased load.
Signature signature(const Layout& layout, const Program& p, std::span<const Size> input) {
    require(input.size() == 8, "wrong generation count");
    std::vector<Size> generation(input.begin(),input.end());
    std::array<Slice,8> tickets{};
    std::array<std::array<Slice,2>,4> resident{};
    const std::array<Region,2> weights{layout.local("W"),layout.local("W_next")};
    Signature result;
    dependencies(result,p);
    for (std::size_t index = 0; index < p.batches.size(); ++index) {
        const auto& batch = p.batches[index];
        const Size node = batch.endpoint % 128;
        require(node < 4 && !batch.records.empty() && batch.records.size() <= 16, "bad packet");
        unsigned banks = 0;
        constexpr Size idle = 2;  // neither W nor W_next
        Size pending = idle;
        for (auto op : batch.records) {
            auto& a = op.a;
            if (batch.endpoint >= 128) {
                require(batch.records.size() == 1 && a[0]%4 == node, "wrong control window");
                auto& use = tickets.at(a[0]);
                auto& gen = generation.at(a[0]);
                if (op.op == Op::flush) {
                    require(use.stored && gen == a[1] && !a[3] && use.bytes == a[4], "invalid flush");
                    // Relate the local source to this exact DDR destination, even
                    // when several same-size stores are simultaneously pending.
                    a[0] = use.local;
                    a[1] = 0;
                    result.effects.emplace_back(node,op);
                    use = {};
                } else {
                    const bool read = op.op == Op::prefetch;
                    require((read || op.op == Op::reserve) && !use.bytes && advance(gen) == a[1],
                            "invalid generation or occupied window");
                    use = {read ? a[2] : 0, read ? a[4] : a[2], !read, false};
                    require(use.bytes && use.bytes <= 65536 && (!read || !a[3]), "wrong slice size");
                }
            } else if (is_dma(op.op)) {
                require(a[1] < 8 && a[1]%4 == node && !(banks & (1u << a[1])), "duplicate MCU window");
                banks |= 1u << a[1];
                auto& use = tickets[a[1]];
                require(generation[a[1]] == a[2] && a[3] && use.bytes == a[3] &&
                        !use.stored && use.reserved != is_load(op.op), "DMA ticket mismatch");
                if (is_load(op.op)) {
                    for (Size i = 0; i < weights.size(); ++i) {
                        if (a[0] != weights[i].address) continue;
                        require(use.bytes <= weights[i].size, "weight pool overflow");
                        resident[node][i] = use;
                        if (is_async(op.op)) {
                            require(pending == idle && a[4] == 1, "unexpected asynchronous weight slot");
                            pending = i;
                        }
                    }
                    if (target(p.marks[index].stage) &&
                        (a[0] == weights[0].address || a[0] == weights[1].address)) {
                        auto& spans = result.compressed;
                        if (!spans.empty() && spans.back().node == node &&
                            std::uint64_t(spans.back().base)+spans.back().bytes == use.base)
                            spans.back().bytes += use.bytes;
                        else spans.push_back({node,use.base,use.bytes});
                    } else {
                        // Normalize ticket allocation. The lm_head's first W
                        // may switch from asynchronous to synchronous.
                        if (p.marks[index].stage == "lm_head" && a[0] == weights[0].address &&
                            batch.records.size() == 4 && batch.records[2].op == Op::quantize) {
                            op.op = Op::load;
                            a[4] = 0;
                        }
                        a[1] = use.base;
                        a[2] = 0;
                        result.effects.emplace_back(node,op);
                    }
                    use = {};
                } else {
                    use.stored = true;
                    use.local = a[0];
                    a[1] = a[2] = 0;
                    result.effects.emplace_back(node,op);
                }
            } else if (op.op == Op::wait) {
                require(pending != idle && a[0] == 1, "unknown completion");
                pending = idle;
            } else {
                if (op.op == Op::unpack4) {
                    const auto bytes = std::uint64_t(a[2])*a[3];
                    require(bytes && bytes <= layout.local("decoded").size && !(a[3]%2) &&
                            a[0] == layout.local("decoded").address, "decoded rows overflow");
                    bool found = false;
                    for (Size i = 0; i < weights.size(); ++i) {
                        const auto& tile = resident[node][i];
                        if (a[1] < weights[i].address) continue;
                        const auto offset = a[1]-weights[i].address;
                        if (offset + bytes/2 > tile.bytes) continue;
                        require(pending != i, "unpack before asynchronous weight ready");
                        a[1] = tile.base+offset;
                        found = true;
                        break;
                    }
                    require(found, "unpack outside live load");
                }
                result.effects.emplace_back(node,op);
            }
        }
        require(pending == idle, "unconsumed completion");
    }
    for (const auto& w : tickets) require(!w.bytes, "window at token barrier");
    require(p.generations == generation, "final generation mismatch");
    return result;
}
} // namespace

Layout packed_layout(Model m, Options o, const Hardware& hw) {
    profile(m,o,hw);
    auto layout = make_layout(std::move(m),o,hw);
    allocations(layout,hw);
    return layout;
}

void packed::equivalent(const Layout& l, const Program& a, const Program& b,
                        std::span<const Size> start) {
    require(a.position == b.position && a.input_id == b.input_id &&
            signature(l,a,start) == signature(l,b,start), "plan bindings or effects changed");
}

Program packed::transform(const Layout& l, const Hardware& hw, const Program& raw,
                          std::span<const Size> start) {
    allocations(l,hw);
    require(raw.position < 512 && raw.input_id < 49152 && start.size() == 8 &&
            raw.marks.size() == raw.batches.size() && raw.batches.size() < UINT32_MAX,
            "invalid input plan");
    std::vector<Size> previous(start.begin(),start.end());
    Program result{raw.position,raw.input_id,{},{},previous};
    result.batches.reserve(raw.batches.size());
    result.marks.reserve(raw.marks.size());
    std::vector<Size> ends(raw.batches.size()+1);
    Size projections = 0, heads = 0;
    for (Size index = 0; index < raw.batches.size();) {
        const auto& b = raw.batches[index];
        const auto& m = raw.marks[index];
        auto parents = b.predecessors;
        for (auto& parent : parents) {
            require(parent && parent <= index && ends[parent], "dependency into merged projection");
            parent = ends[parent];
        }
        if (target(m.stage)) {
            const Size node = b.endpoint % 128;
            Projection old{l,m,node,previous,b.predecessors,raw,index,nullptr};
            old.run();
            Projection next{l,m,node,result.generations,std::move(parents),raw,
                            static_cast<Size>(result.batches.size()),&result};
            next.run();
            index = old.cursor;
            ++projections;
        } else {
            auto records = b.records;
            for (auto& op : records) {
                if (op.op != Op::prefetch && op.op != Op::reserve && op.op != Op::flush &&
                    !is_dma(op.op)) continue;
                const Size slot = is_dma(op.op) ? 1 : 0, w = op.a[slot];
                if (op.op == Op::prefetch || op.op == Op::reserve) {
                    advance(previous.at(w));
                    advance(result.generations.at(w));
                }
                require(op.a[slot+1] == previous.at(w), "stale source generation");
                op.a[slot+1] = result.generations.at(w);
            }
            // lm_head uses I8, so keep the original loads and only remove the
            // initial overlap with QUANTIZE. No other asynchronous WAIT is elided.
            if (m.stage == "lm_head" && records.size() == 4 && records[2].op == Op::quantize) {
                require(records[0].op == Op::load && records[0].a[0] == l.local("X").address &&
                        records[1].op == Op::load_async && records[1].a[0] == l.local("W").address &&
                        records[1].a[4] == 1 && records[3] == Instruction{Op::wait,{1}},
                        "unexpected initial head frame");
                records[1].op = Op::load;
                records[1].a[4] = 0;
                records.pop_back();
                ++heads;
            }
            result.batches.push_back({b.endpoint,std::move(records),std::move(parents),b.block});
            result.marks.push_back(m);
            ++index;
        }
        // No exterior dependency is permitted to name an interior packet.
        ends[index] = static_cast<Size>(result.batches.size());
    }
    require(projections == 480 && heads == 4 && previous == raw.generations &&
            result.batches.size()+1200 == raw.batches.size(), "unexpected paired topology");
    equivalent(l,raw,result,start);
    return result;
}

Program packed_plan_step(const Layout& l, const Hardware& hw, Size p, Size token,
                         std::span<const Size> generations) {
    allocations(l,hw);
    return packed::transform(l,hw,plan_step(l,hw,p,token,generations),generations);
}
} // namespace siant::llama
