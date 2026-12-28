#include "check.hpp"
#include "norm_plan.hpp"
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
    } catch (const std::logic_error&) {
        return;
    }
    throw std::runtime_error("accepted invalid reuse or failed session");
}

std::vector<Size> merged(const Program& p) {
    std::vector<Size> indices;
    for (Size i = 0; i < p.batches.size(); ++i) {
        const auto& b = p.batches[i];
        CHECK(!b.records.empty() && b.records.size() <= 8);
        if (b.records.size() == 3 && b.records[1].op == Op::rmsnorm) indices.push_back(i);
    }
    EQ(indices.size(),61u);
    return indices;
}

void bounds(const Layout& l) {
    std::vector<Size> gen(8);
    for (auto pos : {0u,6u,127u,128u,255u,256u,383u,384u,511u}) {
        const auto p = norm_plan_step(l,{},pos,pos ? 49151 : 0,gen);
        const auto old = plan_step(l,{},pos,p.input_id,gen);
        EQ(p.batches.size(),9464u+270u*(pos/128));
        EQ(old.batches.size(),p.batches.size()+122);
        for (Size i = 0; i < 8; ++i)
            EQ(old.generations[i]-p.generations[i],i == 0 ? 61u : 0u);
        auto positions = merged(p);
        for (auto i : positions) {
            const auto& b = p.batches[i];
            const auto& load = b.records[0];
            const auto& rms = b.records[1];
            const auto& store = b.records[2];
            EQ(b.endpoint,0u);
            EQ(load.op,Op::load);
            EQ(load.a[0],l.local("G").address);
            EQ(rms.a[0],l.local("Y").address);
            EQ(rms.a[1],l.local(i == positions.front() ? "X" : "Y").address);
            EQ(rms.a[2],load.a[0]);
            EQ(store.op,Op::store);
            EQ(store.a[0],rms.a[0]);
            EQ(p.batches[i-3].records[0].op,Op::flush);
            EQ(p.batches[i+1].records[0].op,Op::flush);
        }
        gen = p.generations;
    }
    for (auto prec : {Precision::f32,Precision::w4a8})
        reject([&]{ norm_layout(smollm2(prec),options,{}); });
    reject([&]{ norm_layout(tiny("tiny-dense",Precision::w8a8),options,{}); });
    for (auto mode : {NormPolicy::distributed,NormPolicy::resident}) {
        auto bad = options;
        bad.norms = mode;
        reject([&]{ norm_layout(l.model,bad,{}); });
    }
    reject([&]{ norm_plan_step(l,{},512,504,gen); });
    reject([&]{ norm_plan_step(l,{},0,49152,gen); });
    for (auto i : {0u,4u}) {
        auto wrap = gen;
        wrap[i] = UINT32_MAX;
        reject([&]{ norm_plan_step(l,{},1,504,wrap); });
    }
    for (Size i = 0; i < 5; ++i) {
        auto bad = l;
        if (i == 0) bad.options.nodes = 2;
        if (i == 1) bad.options.windows_per_node = 1;
        if (i == 2) bad.options.strategy = Strategy::pipeline;
        if (i == 3) bad.locals[3].region = l.local("Y");
        if (i == 4) bad.tensors[0].region.address += 32;
        reject([&]{ norm_plan_step(bad,{},0,504,gen); });
    }
    Hardware bad;
    bad.data.bytes_per_second = 65'000'000;
    reject([&]{ norm_plan_step(l,bad,0,504,gen); });
    bad = {};
    bad.records = 8;
    reject([&]{ norm_plan_step(l,bad,0,504,gen); });
}

void corrupt(const Layout& l) {
    std::vector<Size> gen(8);
    const auto p = norm_plan_step(l,{},0,504,gen);
    verify_norm_plan(l,{},p,gen);
    const auto indices = merged(p);
    for (auto i : {indices.front(),indices[1],indices.back()}) {
        auto fail = [&](auto edit) {
            auto bad = p;
            edit(bad.batches);
            reject([&]{ verify_norm_plan(l,{},bad,gen); });
        };
        fail([&](auto& b){ b[i-2].predecessors.clear(); }); // skip producer FLUSH
        fail([&](auto& b){ --b[i].predecessors[0]; }); // skip reservation
        fail([&](auto& b){ ++b[i-4].records[0].a[0]; }); // local source
        fail([&](auto& b){ b[i-3].records[0].a[2] += 32; }); // producer DDR address
        fail([&](auto& b){ b[i-2].records[0].a[2] += 32; }); // gain row
        fail([&](auto& b){ b[i].records[1].a[1] += 4; }); // partial alias
        fail([&](auto& b){ b[i].records[1].a[1] = l.local("G").address; });
        fail([&](auto& b){ b[i].records[1].a[1] = l.local(i == indices.front() ? "Y" : "X").address; });
        fail([&](auto& b){ --b[i].records[0].a[2]; }); // stale gain ticket
        fail([&](auto& b){ ++b[i].records[2].a[2]; });
        fail([&](auto& b){ b[i].records.erase(b[i].records.begin()); });
        fail([&](auto& b){ b[i+1].records[0].a[2] += 32; });
        fail([&](auto& b){ b[i].endpoint = 1; });
        fail([&](auto& b){ b[i].records.resize(17); });
    }
    auto stale = p;
    ++stale.generations[0];
    reject([&]{ verify_norm_plan(l,{},stale,gen); });
    ++gen[4];
    reject([&]{ verify_norm_plan(l,{},p,gen); });
}

// Simulate the real session using a sparse length-only input in Timing.
// No logits, numerical reference or model files are needed for these tests.
void sessions(const Layout& l) {
    const auto image = std::filesystem::path("sparse-w8");
    CHECK(!std::filesystem::exists(image));
    {
        std::ofstream file(image,std::ios::binary);
        file.seekp(static_cast<std::streamoff>(l.image_bytes-1));
        file.put('\0');
        CHECK(file.good());
    }
    const Policy policy{10'000'000,1,false};
    auto drop = [](Size batch, unsigned count) {
        return [=](Size i, const LogicalBatch&) -> ReplyFilter {
            if (i != batch) return {};
            return [=](std::uint64_t attempt, Bytes&){ return attempt > count; };
        };
    };
    Session s(l,{},policy,false,image);
    EQ(s.start().status,Status::ok);
    {
        const auto good = s.submit(504,"prefill",drop(9,1));
        EQ(good.schedule.status,Status::ok);
        const auto& a = good.schedule.transactions;
        EQ(a[8].request_frames,2u);
        EQ(a[8].instructions,3u);
        EQ(a[8].data_read_bytes,2304u);
        EQ(a[8].data_write_bytes,2304u);
        CHECK(a[8].end_ns <= a[9].start_ns);
        EQ(a[9].ddr_write_bytes,2304u);
        EQ(a[8].route.seq,3u);
        EQ(s.past(),1u);
    }
    {
        // First post-norm failed after writing its window. It cannot publish
        // or be retried via a fresh position with stale Y in the same session.
        const auto failed = s.submit(3575,"prefill",drop(175,2));
        EQ(failed.schedule.status,Status::timeout);
        EQ(failed.schedule.failed_batch,175u);
        EQ(failed.schedule.transactions[174].request_frames,2u);
        EQ(failed.schedule.transactions[174].data_write_bytes,2304u);
        CHECK(failed.schedule.transactions[175].request.empty());
        CHECK(!s.ready() && !failed.host_read && failed.logits.empty());
        EQ(s.past(),1u);
        for (bool key : {true,false}) {
            CHECK(s.valid_cache(key,0,0,0));
            CHECK(!s.valid_cache(key,0,0,1));
        }
        reject([&]{ s.submit(3575,"prefill"); });
        reject([&]{ s.start(); });
    }
    for (Size fault : {6u,7u,8u,10u}) {
        Session fresh(l,{},policy,false,image);
        EQ(fresh.start().status,Status::ok);
        const auto failed = fresh.submit(123,"prefill",drop(fault,2));
        EQ(failed.schedule.status,Status::timeout);
        EQ(failed.schedule.failed_batch,fault);
        EQ(fresh.past(),0u);
        const auto& t = failed.schedule.transactions;
        CHECK(t[fault].request.empty() && !fresh.ready());
        EQ(t[0].route.seq,1u);
        EQ(t[2].route.seq,1u);
        EQ(failed.program.batches[0].records[0].a[1],1u);
        if (fault == 6) EQ(t[5].ddr_write_bytes,2304u);
        if (fault == 7) EQ(t[6].ddr_read_bytes,2304u);
    }
    Session next(l,{},policy,false,image);
    EQ(next.start().status,Status::ok);
    const auto retry = next.submit(49151,"prefill",drop(6,1));
    EQ(retry.schedule.status,Status::ok);
    EQ(retry.schedule.transactions[5].request_frames,2u);
    EQ(retry.schedule.transactions[5].ddr_write_bytes,2304u);
    CHECK(retry.schedule.transactions[6].start_ns >= retry.schedule.transactions[5].end_ns);
    EQ(retry.program.batches[0].records[0].a[2],l.tensor("model.embed_tokens.weight").slice(49151,1).address);
    EQ(next.past(),1u);
}

// Independent reconstruction from the caller's input IDs. These are
// expected successful frames, never evidence of an execution by themselves.
void wire(std::string_view rate) {
    CHECK(rate == "52000000" || rate == "64000000");
    Hardware hw;
    if (rate == "52000000") hw.data.bytes_per_second = 52'000'000;
    const auto l = norm_layout(smollm2(Precision::w8a8),options,hw);
    std::array<Size,132> sequence{};
    std::vector<Size> generation(8);
    std::ios::sync_with_stdio(false);
    std::cout.exceptions(std::ios::failbit | std::ios::badbit);
    Size n = 0;
    CHECK(std::cin >> n);
    CHECK(n == 1 || n == 16 || n == 512);
    for (Size position = 0; position < n; ++position) {
        Size token = 0;
        CHECK(std::cin >> token);
        CHECK(token < l.model.vocabulary);
        const auto plan = norm_plan_step(l,hw,position,token,generation);
        generation = plan.generations;
        Bytes requests, responses;
        for (const auto& b : plan.batches) {
            Route route{b.endpoint,1,++sequence.at(b.endpoint)};
            Result success;
            success.completed = static_cast<Size>(b.records.size());
            auto request = encode_request(route,b.records);
            auto reply = encode_response(route,success);
            requests.insert(requests.end(),request.begin(),request.end());
            responses.insert(responses.end(),reply.begin(),reply.end());
        }
        std::cout << position << ' ' << requests.size() << ' ' << responses.size() << '\n';
        for (const auto* data : {&requests,&responses})
            std::cout.write(reinterpret_cast<const char*>(data->data()),static_cast<std::streamsize>(data->size()));
    }
    std::cin >> std::ws;
    CHECK(std::cin.eof());
    std::cout.flush();
}
} // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "--wire") {
            wire(argv[2]);
            return 0;
        }
        CHECK(argc == 1);
        const auto l = norm_layout(smollm2(Precision::w8a8),options,{});
        bounds(l);
        corrupt(l);
        sessions(l);
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
