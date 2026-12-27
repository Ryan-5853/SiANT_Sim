#include "check.hpp"
#include "packed_plan.hpp"
#include "siant/session.hpp"

#include <algorithm>
#include <fstream>
#include <iostream>

namespace {
using namespace siant;
using namespace siant::llama;
const Options options{4,128,128,Strategy::paired,2,NormPolicy::stream};

template<class F> void rejected(F f) {
    try { f(); }
    catch (const std::invalid_argument&) { return; }
    throw std::runtime_error("invalid packed experiment was accepted");
}

void limits(const Layout& l) {
    for (auto m : {tiny("tiny-dense",Precision::w4a8), smollm2(Precision::f32), smollm2(Precision::w8a8)})
        rejected([&]{ packed_layout(m,options,{}); });
    for (int choice = 0; choice < 6; ++choice) {
        auto o = options;
        if (choice == 0) o.nodes = 2;
        if (choice == 1) o.strategy = Strategy::pipeline;
        if (choice == 2) o.norms = NormPolicy::resident;
        if (choice == 3) o.block = 64;
        if (choice == 4) o.tile_rows = 112;
        if (choice == 5) o.windows_per_node = 1;
        rejected([&]{ packed_layout(l.model,o,{}); });
    }
    for (int choice = 0; choice < 5; ++choice) {
        Hardware h;
        if (choice == 0) h.data.bytes_per_second = 51'999'999;
        if (choice == 1) h.baud *= 2;
        if (choice == 2) h.records = 15;
        if (choice == 3) h.storage.window_bytes = 65087;
        if (choice == 4) h.pools.dtcm_bytes = l.peak_dtcm-1;
        rejected([&]{ packed_layout(l.model,options,h); });
    }
    std::vector<Size> gens(8);
    for (int choice = 0; choice < 4; ++choice) {
        auto bad = l;
        if (choice == 0) bad.locals[1].region = bad.locals[0].region;
        if (choice == 1) --bad.locals.back().region.size;
        if (choice == 2) ++bad.tensors[0].region.address;
        if (choice == 3) --bad.tensors.back().region.size;
        rejected([&]{ packed_plan_step(bad,{},0,504,gens); });
    }
    rejected([&]{ packed_plan_step(l,{},512,504,gens); });
    rejected([&]{ packed_plan_step(l,{},0,49152,gens); });
    gens[3] = UINT32_MAX;
    rejected([&]{ packed_plan_step(l,{},0,504,gens); });
}

// A second, one-sided check for this workload. Even identical damage to
// both programs must not legitimize a write into an active weight tile.
// Each compressed/embedding byte is consumed exactly once, in order.
void weight_lifetime(const Layout& l, const Program& p) {
    struct Tile {
        Size bytes = 0, consumed = 0;
        const Mark* source = nullptr;
    };
    const std::array<Region,2> banks{l.local("W"), l.local("W_next")};
    std::array<std::array<Tile,2>,4> active{};
    std::array<const Mark*,8> prefetched{};
    auto require = [](bool valid) {
        if (!valid) throw std::invalid_argument("unbound, stale or overlapping W transfer");
    };
    auto locate = [&](Region r) -> Size {
        for (Size i = 0; i < 2; ++i)
            if (overlaps(r,banks[i])) return i;
        return 2;
    };
    for (Size i = 0; i < p.batches.size(); ++i) {
        const auto& b = p.batches[i];
        const auto& m = p.marks.at(i);
        auto& local = active.at(b.endpoint%128);
        Size pending = 2;
        for (const auto& op : b.records) {
            const auto& a = op.a;
            if (b.endpoint >= 128) {
                if (op.op == Op::prefetch) prefetched.at(a[0]) = &m;
            } else if (is_load(op.op)) {
                auto& source = prefetched.at(a[1]);
                require(source && source->layer == m.layer && source->stage == m.stage);
                const auto& tensor = l.tensor(source->tensor);
                const Size slot = locate({a[0],a[3]});
                require((tensor.role == Role::matrix) == (slot != 2));
                if (slot != 2) {
                    auto& tile = local[slot];
                    require(a[0] == banks[slot].address && a[3] && a[3] <= banks[slot].size &&
                            pending != slot && tile.bytes == tile.consumed);
                    tile = {a[3],0,source};
                    if (is_async(op.op)) { require(pending == 2); pending = slot; }
                }
                source = nullptr;
            } else if (op.op == Op::wait) {
                require(pending != 2 && a[0] == 1);
                pending = 2;
            } else if (!is_dma(op.op)) {
                // W and W_next are the first two allocations. Every kernel
                // result is above them, including the extra activation scale.
                require(a[0] >= l.local("X").address);
                if (op.op == Op::quantize) require(a[2] >= l.local("X").address);
                std::uint64_t n = 0;
                if (op.op == Op::unpack4) n = std::uint64_t(a[2])*a[3]/2;
                if ((op.op == Op::gemv && a[1] != l.local("decoded").address) ||
                    (op.op == Op::dequantize && op.fmt == 2)) n = std::uint64_t(a[3])*a[4];
                if (!n) continue;
                const Size slot = locate({a[1],1});
                require(slot < 2 && pending != slot);
                auto& tile = local[slot];
                require(tile.source && tile.source->layer == m.layer && tile.source->stage == m.stage &&
                        a[1] == banks[slot].address+tile.consumed && n <= tile.bytes-tile.consumed);
                tile.consumed += static_cast<Size>(n);
            }
        }
        require(pending == 2);
    }
    for (const auto& row : active)
        for (const auto& t : row) require(t.bytes == t.consumed);
}

void bad_weights(const Layout& l) {
    const std::vector<Size> gen(8);
    const auto raw = plan_step(l,{},0,504,gen);
    const auto next = packed::transform(l,{},raw,gen);
    auto fail = [&](const Program& bad) {
        rejected([&]{ packed::equivalent(l,raw,bad,gen); });
        rejected([&]{ weight_lifetime(l,bad); });
    };
    for (auto id : {"W","W_next"}) {
        auto bad = next;
        Size i = 0;
        while (bad.marks.at(i).stage != "input_norm" || bad.batches[i].endpoint >= 128) ++i;
        auto& load = bad.batches[i].records.at(0);
        EQ(load.op,Op::load);
        load.a[0] = l.local(id).address+32; // aligned subrange of a different allocation
        fail(bad);
    }
    for (int which = 0; which < 3; ++which) {
        auto bad = next;
        auto it = std::ranges::find_if(bad.batches,[](const auto& b){return b.records.size()==16;});
        CHECK(it != bad.batches.end());
        auto& ops = it->records;
        if (which == 0) ops[3].a[0] = ops[0].a[0]+32; // dequantize into in-flight DMA
        if (which == 1) ops[0].a[0] = ops[1].a[1];    // overwrite unread first microtile
        if (which == 2) ops[4].a[1] = ops[1].a[1];    // reuse old rows
        fail(bad);
    }
    auto bad = next;
    for (auto& b : bad.batches) {
        for (auto& op : b.records) if (op.op == Op::unpack4 && op.a[2] == 90) {
            // The prior full bank was 65088 B, but only 25920 B are valid now.
            op.a[1] += 32;
            fail(bad);
            return;
        }
    }
    CHECK(false);
}

void boundaries(const Layout& l) {
    std::vector<Size> gen(8);
    for (Size p : {0,127,128,255,256,383,384,511}) {
        Hardware hw;
        if (p%2) hw.data.bytes_per_second = 52'000'000;
        const auto plan = packed_plan_step(l,hw,p,49151,gen);
        weight_lifetime(l,plan_step(l,hw,p,49151,gen));
        weight_lifetime(l,plan);
        EQ(plan.batches.size(),8386+270*(p/128));
        Size full = 0, mcus = 0;
        std::vector<Size> q, gate, down, unpack;
        for (std::size_t i = 0; i < plan.batches.size(); ++i) {
            const auto& b = plan.batches[i];
            const auto& m = plan.marks[i];
            CHECK(!b.records.empty() && b.records.size() <= max_records);
            for (auto parent : b.predecessors) CHECK(parent && parent <= i);
            if (b.endpoint >= 128) continue;
            ++mcus;
            full += b.records.size() == 16;
            if (m.layer != 0 || b.endpoint) continue;
            for (const auto& op : b.records) {
                if (op.op == Op::unpack4) unpack.push_back(op.a[2]);
                if (!is_load(op.op) || (op.a[0] != l.local("W").address &&
                                        op.a[0] != l.local("W_next").address)) continue;
                if (m.stage == "q_proj") q.push_back(op.a[3]);
                if (m.stage == "gate_proj") gate.push_back(op.a[3]);
                if (m.stage == "down_proj") down.push_back(op.a[3]);
            }
        }
        EQ(mcus,2577+90*(p/128));
        EQ(full,120u);
        CHECK(q == (std::vector<Size>{41472}));
        CHECK(gate == (std::vector<Size>{65088,65088,65088,25920}));
        CHECK(down == (std::vector<Size>{32256,32256,46080}));
        CHECK(unpack == (std::vector<Size>{113,31,96,113,31,113,113,113,113,113,113,90,42,42,42,18}));
        gen = plan.generations;
    }
}

void corrupt(const Layout& l) {
    const std::vector<Size> gen(8);
    const auto raw = plan_step(l,{},0,504,gen);
    const auto next = packed::transform(l,{},raw,gen);
    const auto first = [](const Program& p, std::string_view stage) {
        std::size_t i = 0;
        while (p.marks.at(i).stage != stage) ++i;
        return i;
    };
    {
        auto bad = raw;
        const auto q = first(raw,"q_proj");
        ++bad.batches.at(q+1).records.at(0).a[2];  // correct ticket, shifted weight request
        rejected([&]{ packed::transform(l,{},bad,gen); });
        bad = raw;
        bad.batches.at(first(raw,"k_proj")).predecessors = {static_cast<Size>(q+1)};
        rejected([&]{ packed::transform(l,{},bad,gen); });
        bad = raw;
        ++bad.batches.front().records.front().a[1];
        rejected([&]{ packed::transform(l,{},bad,gen); });
    }
    for (int error = 0; error < 7; ++error) {
        auto bad = next;
        const auto packet = std::ranges::find_if(bad.batches,
            [](const auto& b){ return b.records.size() == 16; });
        CHECK(packet != bad.batches.end());
        auto& records = packet->records;
        EQ(records[0].op,Op::load_async);
        EQ(records[1].op,Op::unpack4);
        EQ(records[4].op,Op::unpack4);
        EQ(records[7].op,Op::wait);
        if (error == 0) records[4].a[1] = records[1].a[1]; // legal local address, wrong weights
        if (error == 1) records[1].a[1] = records[0].a[0]; // not visible until WAIT
        if (error == 2) ++records[4].a[2];                  // truncated last byte
        if (error == 3) ++records[0].a[2];                  // stale generation
        if (error == 4) records[7] = {};                    // unresolved completion
        if (error == 5) records.push_back({});              // seventeenth record
        if (error == 6) std::swap(records[2],records[3]);   // changed arithmetic order
        rejected([&]{ packed::equivalent(l,raw,bad,gen); });
    }
}

// A readable local operand can still belong to the wrong node or arrive
// from the wrong DDR object. Both are distinct from a bank/ticket error.
void ownership(const Layout& l) {
    const std::vector<Size> gen(8);
    const auto raw = plan_step(l,{},0,504,gen);
    const auto next = packed::transform(l,{},raw,gen);
    auto fail = [&](const Program& bad) {
        rejected([&]{ packed::equivalent(l,raw,bad,gen); });
    };
    for (const auto op : {Op::prefetch, Op::flush}) {
        auto bad = next;
        const auto it = std::ranges::find_if(bad.batches,[&](const auto& b) {
            return b.records.front().op == op;
        });
        CHECK(it != bad.batches.end());
        auto& args = it->records.front().a;
        const auto other = l.tensor(layer_name(0,"q")).region;
        CHECK(args[4] <= other.size && args[2] != other.address);
        args[2] = static_cast<Size>(other.address);
        fail(bad);
    }
    auto moved = next;
    Size i = 0;
    while (moved.marks.at(i).stage != "q_proj" ||
           moved.batches.at(i).records.back().op != Op::quantize) ++i;
    auto& source = moved.batches[i];
    EQ(source.endpoint,0u);
    auto op = source.records.back();
    source.records.pop_back();
    // Preserve global arithmetic order. Rebase every successor to wait for
    // the new packet just after i. Its MCU has not loaded this activation.
    for (Size j = i+1; j < moved.batches.size(); ++j)
        for (auto& parent : moved.batches[j].predecessors)
            if (parent >= i+1) ++parent;
    const auto label = moved.marks.at(i);
    moved.batches.insert(moved.batches.begin()+i+1,LogicalBatch{1,{op},{i+1},{}});
    moved.marks.insert(moved.marks.begin()+i+1,label);
    fail(moved);

    // A same-size K/V exchange changes the STORE-to-FLUSH mapping even if
    // both final addresses still name legal, allocated objects.
    auto switched = next;
    i = 0;
    while (switched.marks.at(i).tensor != "Kcache" ||
           switched.batches.at(i).records.front().op != Op::flush) ++i;
    EQ(switched.batches.at(i+1).records.front().op,Op::flush);
    std::swap(switched.batches[i].records[0].a[2],switched.batches[i+1].records[0].a[2]);
    fail(switched);
    auto disconnected = next;
    disconnected.batches.back().predecessors.clear();
    fail(disconnected);
}

// Independent byte binding. Generate expected successful v0.1 responses,
// without running the device or claiming a second numerical measurement.
void wire(std::string_view rate) {
    CHECK(rate == "52000000" || rate == "64000000");
    Hardware hw;
    if (rate == "52000000") hw.data.bytes_per_second = 52'000'000;
    const auto l = packed_layout(smollm2(Precision::w4a8),options,hw);
    std::vector<Size> gen(8);
    std::array<Size,132> seq{};
    std::ios::sync_with_stdio(false);
    std::cout.exceptions(std::ios::failbit | std::ios::badbit);
    Size n = 0;
    CHECK(std::cin >> n);
    CHECK(n == 16 || n == 512);
    for (Size p = 0; p < n; ++p) {
        Size token = 0;
        CHECK(std::cin >> token);
        CHECK(token && token < l.model.vocabulary);
        const auto plan = packed_plan_step(l,hw,p,token,gen);
        weight_lifetime(l,plan_step(l,hw,p,token,gen));
        weight_lifetime(l,plan);
        gen = plan.generations;
        Bytes requests, replies;
        for (const auto& b : plan.batches) {
            const Route route{b.endpoint,1,++seq.at(b.endpoint)};
            const auto request = encode_request(route,b.records);
            Result ok{};
            ok.completed = static_cast<Size>(b.records.size());
            const auto reply = encode_response(route,ok);
            requests.insert(requests.end(),request.begin(),request.end());
            replies.insert(replies.end(),reply.begin(),reply.end());
        }
        std::cout << p << ' ' << requests.size() << ' ' << replies.size() << '\n';
        for (const auto* bytes : {&requests,&replies})
            std::cout.write(reinterpret_cast<const char*>(bytes->data()),
                            static_cast<std::streamsize>(bytes->size()));
    }
    std::cin >> std::ws;
    CHECK(std::cin.eof());
    std::cout.flush();
}

// A sparse, length-only input is usable only by this test's Timing session.
// Neither model values nor checkpoints are asserted here.
void loss(const Layout& l) {
    const auto image = std::filesystem::path("length-only");
    CHECK(!std::filesystem::exists(image));
    {
        std::ofstream out(image,std::ios::binary);
        out.seekp(static_cast<std::streamoff>(l.image_bytes-1));
        out.put('\0');
        CHECK(out.good());
    }
    Session session(l,{},{},false,image);
    EQ(session.start().status,Status::ok);
    auto drop = [](bool recover) {
        return [=](Size, const LogicalBatch& b) -> ReplyFilter {
            if (b.records.size() != 16) return {};
            return [=](std::uint64_t attempt,Bytes&){ return recover && attempt > 1; };
        };
    };
    auto a = session.submit(504,"prefill",drop(true));
    EQ(a.schedule.status,Status::ok);
    Size repeated = 0;
    for (std::size_t i = 0; i < a.program.batches.size(); ++i) {
        const auto& b = a.program.batches[i];
        if (b.records.size() != 16) continue;
        const auto& tx = a.schedule.transactions.at(i);
        ++repeated;
        EQ(tx.request_frames,2u);
        EQ(tx.instructions,16u);
        EQ(tx.data_read_bytes,b.records[0].a[3]+b.records[8].a[3]);
    }
    EQ(repeated,120u);
    auto b = session.submit(3575,"prefill",drop(false));
    EQ(b.schedule.status,Status::timeout);
    EQ(session.past(),1u);
    CHECK(!session.ready() && b.logits.empty());
    CHECK(session.valid_cache(true,0,0,0) && session.valid_cache(false,0,0,0));
    CHECK(!session.valid_cache(true,0,0,1) && !session.valid_cache(false,0,0,1));
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "--wire") {
            wire(argv[2]);
            return 0;
        }
        CHECK(argc == 1);
        const auto l = packed_layout(smollm2(Precision::w4a8),options,{});
        limits(l);
        boundaries(l);
        corrupt(l);
        ownership(l);
        bad_weights(l);
        loss(l);
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << ex.what() << '\n';
        return 1;
    }
}
