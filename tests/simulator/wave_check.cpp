#include "check.hpp"
#include "wave_plan.hpp"
#include "siant/session.hpp"

#include <array>
#include <fstream>
#include <iostream>

namespace {
using namespace siant;
using namespace siant::llama;

constexpr Options options{4,128,128,Strategy::paired,2,NormPolicy::stream};

template<class Work> void reject(Work action) {
    try {
        action();
    } catch (const std::exception&) {
        return;
    }
    throw std::runtime_error("accepted invalid wave plan");
}

struct Targets {
    Size tail = 0, split = 0, reuse = 0;
};

// Return zero-based indices. A shifted tail is now in the STORE frame.
// An interior pair has two adjacent MCU frames and the next prefetch
// waits for only the first completion before reusing its window.
Targets locate(const Program& p) {
    Targets indices;
    const auto& b = p.batches;
    for (Size i = 2; i+2 < b.size(); ++i) {
        if (b[i].endpoint != 0) continue;
        const auto& ops = b[i].records;
        if (!indices.tail && ops.front().op == Op::load_async &&
            ops.back().op == Op::store && b[i-1].records.front().op == Op::reserve &&
            b[i-1].predecessors.size() == 2)
            indices.tail = i;
        if (p.marks.at(i).stage == "lm_head" && ops.front().op == Op::load_async &&
            ops.back().op == Op::wait && b[i+1].endpoint == 0 && b[i+2].endpoint == 128 &&
            b[i+2].records.front().op == Op::prefetch && !indices.split) {
            indices.split = i;
            indices.reuse = i+2;
        }
    }
    CHECK(indices.tail && indices.split && indices.reuse);
    return indices;
}

void bounds(const Layout& l) {
    std::vector<Size> gen(8);
    const bool four = l.model.precision == Precision::w4a8;
    for (Size pos : {0u,6u,127u,128u,255u,256u,383u,384u,511u}) {
        auto step = wave_plan_step(l,{},pos,pos ? 49151 : 0,gen);
        const auto base = wave::base_step(l,{},pos,step.input_id,gen);
        EQ(step.batches.size(),(four ? 8578u : 9896u)+270*(pos/128));
        EQ(step.batches.size()-base.batches.size(),four ? 192u : 432u);
        CHECK(step.generations == base.generations);
        std::array<int,132> extra{};
        for (const auto& b : base.batches) --extra.at(b.endpoint);
        for (const auto& b : step.batches) {
            ++extra.at(b.endpoint);
            CHECK(b.records.size() <= (four ? 12u : 8u));
        }
        for (Size i = 0; i < 4; ++i) {
            EQ(extra[i],four ? 48 : 108);
            EQ(extra[i+128],0);
        }
        locate(step);
        gen = step.generations;
    }
    Hardware bad;
    bad.records = 15;
    reject([&]{ wave_plan_step(l,bad,0,504,gen); });
    bad = {};
    bad.data.bytes_per_second = 65'000'000;
    reject([&]{ wave_plan_step(l,bad,0,504,gen); });
    reject([&]{ wave_plan_step(l,{},512,504,gen); });
    reject([&]{ wave_plan_step(l,{},0,49152,gen); });
    for (int i = 0; i < 6; ++i) {
        auto wrong = l;
        if (i == 0) wrong.options.nodes = 2;
        if (i == 1) wrong.options.strategy = Strategy::pipeline;
        if (i == 2) wrong.options.norms = NormPolicy::resident;
        if (i == 3) wrong.options.windows_per_node = 1;
        if (i == 4) wrong.locals.at(1).region = l.local("W");
        if (i == 5) wrong.tensors.front().region.address += 32;
        reject([&]{ wave_plan_step(wrong,{},0,504,gen); });
    }
    gen[0] = UINT32_MAX;
    reject([&]{ wave_plan_step(l,{},0,504,gen); });
}

Targets corrupt(const Layout& l) {
    std::vector<Size> gen(8);
    const auto original = wave::base_step(l,{},0,504,gen);
    auto p = wave_plan_step(l,{},0,504,gen);
    const auto ids = locate(p);
    const auto a = ids.tail, b = ids.split, c = ids.reuse;
    const std::array touched{a-1,a,a+1,b,b+1,c};
    // Keep each mutation independent without copying every unaffected
    // allocation in a 10k-frame program under the sanitizers.
    auto fail = [&](auto edit) {
        std::vector<LogicalBatch> saved;
        for (auto ix : touched) saved.push_back(p.batches.at(ix));
        const auto mark = p.marks.at(b);
        const auto generations = p.generations;
        edit(p);
        reject([&]{ wave::verify(original,p); });
        for (std::size_t i = 0; i < touched.size(); ++i)
            p.batches[touched[i]] = std::move(saved[i]);
        p.marks[b] = mark;
        p.generations = generations;
    };
    fail([&](auto& s){ s.batches[a].records.resize(17); });
    fail([&](auto& s){ s.batches[a].records[0].a[0] += 32; });
    fail([&](auto& s){ s.batches[a].records[0].a[2]--; });
    fail([&](auto& s){ s.batches[a].endpoint = 1; });
    fail([&](auto& s){ s.batches[a+1].records[0].a[2] += 4; });
    fail([&](auto& s){ s.batches[a-1].predecessors.clear(); });
    fail([&](auto& s){ s.batches[b].predecessors.clear(); });
    fail([&](auto& s){ s.batches[b].predecessors = {c+1}; });
    fail([&](auto& s){ s.batches[c].predecessors.clear(); });
    fail([&](auto& s){ s.marks[b].stage = "attention"; });
    fail([&](auto& s){ s.generations[4]++; });
    fail([&](auto& s){ s.batches[b].records.back().a[0] = 2; });
    fail([&](auto& s){
        // Same ordered payload and count overall, but the WAIT now escapes
        // its submitting frame. An endpoint-only comparison would miss it.
        auto& ops = s.batches[b].records;
        auto& next = s.batches[b+1].records;
        next.insert(next.begin(),ops.back());
        ops.pop_back();
    });
    // Return only indices located before any edit, never mutated plan data.
    return ids;
}

// A sparse image is used by Timing only. Suppress the first or every
// acknowledgement after a real completed command, never after a fake op.
ReplyInjection drop(Size id, bool recover) {
    return [=](Size batch, const LogicalBatch&) -> ReplyFilter {
        if (batch != id) return {};
        return [=](std::uint64_t attempt, Bytes&) { return recover && attempt > 1; };
    };
}

void sessions(const Layout& l, Targets targets) {
    const auto image = std::filesystem::path(name(l.model.precision));
    CHECK(!std::filesystem::exists(image));
    {
        std::ofstream f(image,std::ios::binary);
        f.seekp(static_cast<std::streamoff>(l.image_bytes-1));
        f.put('\0');
        CHECK(f.good());
    }
    const Policy policy{10'000'000,1,false};
    for (Size index : {targets.tail,targets.split}) {
        Session s(l,{},policy,false,image);
        EQ(s.start().status,Status::ok);
        // Drop the complete transaction log before delivering the next token.
        {
            const auto a = s.submit(504,"prefill",drop(index+1,true));
            EQ(a.schedule.status,Status::ok);
            const auto& tx = a.schedule.transactions.at(index);
            const auto& ops = a.program.batches[index].records;
            EQ(tx.request_frames,2u);
            EQ(tx.instructions,ops.size());
            EQ(tx.data_read_bytes,ops.front().a[3]);
            EQ(tx.data_write_bytes,index == targets.tail ? ops.back().a[3] : 0u);
            CHECK(a.schedule.transactions[index+1].start_ns >= tx.end_ns);
            if (index == targets.split)
                CHECK(a.schedule.transactions[targets.reuse].start_ns >= tx.end_ns);
            EQ(s.past(),1u);
        }
        const auto failed = s.submit(3575,"prefill",drop(index+1,false));
        EQ(failed.schedule.status,Status::timeout);
        EQ(failed.schedule.failed_batch,index+1);
        EQ(failed.schedule.transactions[index].request_frames,2u);
        CHECK(failed.schedule.transactions[index+1].request.empty());
        if (index == targets.split)
            CHECK(failed.schedule.transactions[targets.reuse].request.empty());
        CHECK(!s.ready() && !failed.host_read && failed.logits.empty());
        EQ(s.past(),1u);
        for (bool key : {true,false}) {
            CHECK(s.valid_cache(key,0,0,0));
            CHECK(!s.valid_cache(key,0,0,1));
        }
        reject([&]{ s.submit(3575,"prefill"); });
    }
    Session fresh(l,{},policy,false,image);
    EQ(fresh.start().status,Status::ok);
    const auto first = fresh.submit(504,"prefill");
    EQ(first.schedule.status,Status::ok);
    EQ(first.program.batches[0].records.front().a[1],1u);
    EQ(first.schedule.transactions[0].route.seq,1u);
    EQ(first.end_ns,l.model.precision == Precision::w4a8 ? 1299366356u : 1441090119u);
}

// Regenerate the canonical expected-success pair. This mode is a plan
// comparison only. Numeric and resource evidence comes from Full.
void wire(std::string_view fmt, std::string_view speed) {
    CHECK(fmt == "w8a8" || fmt == "w4a8");
    CHECK(speed == "52000000" || speed == "64000000");
    Hardware h;
    if (speed == "52000000") h.data.bytes_per_second = 52'000'000;
    const auto l = wave_layout(smollm2(fmt == "w8a8" ? Precision::w8a8 : Precision::w4a8),options,h);
    std::array<Size,132> seq{};
    std::vector<Size> gen(8);
    Size n = 0;
    std::ios::sync_with_stdio(false);
    std::cout.exceptions(std::ios::failbit | std::ios::badbit);
    CHECK(std::cin >> n);
    CHECK(n == 1 || n == 16 || n == 512);
    for (Size p = 0; p < n; ++p) {
        Size token = 0;
        CHECK(std::cin >> token);
        CHECK(token < l.model.vocabulary);
        const auto base = wave::base_step(l,h,p,token,gen);
        const auto plan = wave_plan_step(l,h,p,token,gen);
        gen = plan.generations;
        Bytes requests, replies, shape;
        for (const auto& b : plan.batches) {
            const Route route{b.endpoint,1,++seq.at(b.endpoint)};
            const auto tx = encode_request(route,b.records);
            const auto rx = encode_response(route,{Status::ok,no_index,static_cast<Size>(b.records.size())});
            requests.insert(requests.end(),tx.begin(),tx.end());
            replies.insert(replies.end(),rx.begin(),rx.end());
        }
        for (const auto& b : base.batches) {
            shape.push_back(b.endpoint);
            shape.push_back(static_cast<std::uint8_t>(b.records.size()));
        }
        std::cout << p << " " << requests.size() << " " << replies.size() << " " << shape.size() << "\n";
        for (const auto* data : {&requests,&replies,&shape})
            std::cout.write(reinterpret_cast<const char*>(data->data()),static_cast<std::streamsize>(data->size()));
    }
    std::cin >> std::ws;
    CHECK(std::cin.eof());
    std::cout.flush();
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 4 && std::string_view(argv[1]) == "--wire") {
            wire(argv[2],argv[3]);
            return 0;
        }
        const std::string_view only = argc == 3 ? argv[2] : "";
        CHECK(argc == 1 || (argc == 3 && std::string_view(argv[1]) == "--controls" &&
                            (only == "w4a8" || only == "w8a8")));
        reject([]{ wave_layout(smollm2(Precision::f32),options,{}); });
        for (auto fmt : {Precision::w4a8,Precision::w8a8}) {
            if (!only.empty() && only != name(fmt)) continue;
            reject([&]{ wave_layout(tiny("tiny-dense",fmt),options,{}); });
            const auto l = wave_layout(smollm2(fmt),options,{});
            bounds(l);
            const auto targets = corrupt(l);
            sessions(l,targets);
        }
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
