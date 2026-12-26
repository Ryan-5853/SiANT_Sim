#include "check.hpp"
#include "siant/llama.hpp"
#include "siant/dot.hpp"

namespace test {
using namespace siant;
using namespace siant::llama;
namespace {
template<class F> bool rejects(F fn) {
    try {
        fn();
        return false;
    } catch (const std::invalid_argument&) {
        return true;
    }
}
} // namespace

void llama_layout() {
    for (auto precision : {Precision::f32, Precision::w8a8, Precision::w4a8}) {
        const bool full = precision == Precision::f32;
        auto layout = make_layout(tiny("tiny-dense", precision), {}, {});
        const auto& embedding = layout.tensor("model.embed_tokens.weight");
        EQ(layout.tensor("lm_head.weight").region.address, embedding.region.address);
        EQ(layout.image_bytes, full ? 82560u : precision == Precision::w8a8 ? 23424u : 14208u);
        EQ(layout.tensor("Kcache").region.size, 2048u);
        EQ(layout.cache(false, 1, 1, 15, 1).address, layout.tensor("Vcache").region.address + 2016);
        CHECK(rejects([&] { layout.cache(true, 2, 1, 0, 1); }));
        CHECK(rejects([&] { layout.cache(true, 1, 1, 15, 2); }));
        auto end = std::uint64_t{0};
        for (auto& t : layout.tensors) {
            CHECK(t.region.address >= end);
            EQ(t.region.address % 32, 0u);
            end = t.region.address + t.region.size;
        }
        Ddr ddr(layout.ddr_bytes, true);
        initialize(layout, ddr, true);
        CHECK(!ddr.check(layout.cache(true, 0, 0, 0, 1), false));
        CHECK(!ddr.check(embedding.region, true));
        auto row = ddr.observe(embedding.slice(0, 1));
        EQ(row.size(), full ? 128u : 32u);
        if (full) EQ(read_f32(row, 0), -.0625f);
        else EQ(row[0], static_cast<std::uint8_t>(-68));
        const auto& up = layout.tensor("model.layers.1.mlp.up_proj.weight");
        EQ(up.ordinal, 14u);
        if (precision == Precision::w4a8) EQ(up.stride(), 16u);
        // Check the much larger profile's exact layout without reading an
        // image, allocating its 512-position KV or claiming model inference.
        auto large = make_layout(smollm2(precision), {4, 128, 128}, {});
        EQ(large.model.theta, 100000.0f);
        EQ(layout.model.theta, 10000.0f);
        EQ(large.image_bytes, full ? 538060032u :
                               precision == Precision::w8a8 ? 135439104u : 82354944u);
        EQ(large.tensor("Kcache").region.size, 11796480u);
        CHECK(large.peak_axi <= Pools{}.axi_bytes);
        CHECK(large.peak_dtcm <= Pools{}.dtcm_bytes);
    }
    Model wrong = tiny("tiny-zero");
    wrong.kv_heads = 3;
    CHECK(rejects([&] { make_layout(wrong, {}, {}); }));
    Hardware hw;
    hw.pools.axi_bytes = 64;
    CHECK(rejects([&] { make_layout(tiny("tiny-zero"), {}, hw); }));
    hw = {};
    hw.storage.ddr_bytes = 512ull << 20;
    CHECK(rejects([&] { make_layout(smollm2(Precision::f32), {}, hw); }));
}

void transformer_plan() {
    const std::array<Size, 4> initial{};
    for (auto precision : {Precision::f32, Precision::w8a8, Precision::w4a8}) {
        auto layout = make_layout(tiny("tiny-dense", precision), {4, 2, 5}, {});
        CHECK(rejects([&] { plan_step(layout, {}, 0, 64, initial); }));
        CHECK(rejects([&] { plan_step(layout, {}, 16, 1, initial); }));
        const auto p = plan_step(layout, {}, 4, 9, initial);
        CHECK(!p.batches.empty());
        EQ(p.batches.size(), p.marks.size());
        auto generations = initial;
        Size reads = 0, writes = 0, starts = 0, updates = 0, ends = 0, unpack = 0;
        Size rows = 0;
        for (Size i = 0; i < p.batches.size(); ++i) {
            const auto& batch = p.batches[i];
            const auto& mark = p.marks[i];
            const auto id = batch.endpoint & 31;
            for (auto pred : batch.predecessors) CHECK(pred && pred <= i);
            CHECK(!batch.records.empty() && batch.records.size() <= max_records);
            for (const auto& op : batch.records) {
                if (op.op == Op::prefetch || op.op == Op::reserve) {
                    EQ(op.a[0], id);
                    EQ(op.a[1], ++generations[id]);
                }
                if (mark.tensor == "Kcache" || mark.tensor == "Vcache") {
                    if (op.op == Op::prefetch) {
                        CHECK(op.a[4] == 64 || op.a[4] == 32);
                        reads += op.a[4];
                    }
                    if (op.op == Op::flush) writes += op.a[4];
                }
                if (op.op == Op::att_step) {
                    if (op.flags == 8) ++starts;
                    else ++updates;
                }
                if (op.op == Op::att_end) ++ends;
                if (op.op == Op::unpack4) ++unpack;
                if (mark.stage == "lm_head" && op.op == Op::gemv) {
                    CHECK(op.a[3] <= 5);
                    rows += op.a[3];
                }
            }
        }
        CHECK(std::equal(p.generations.begin(), p.generations.end(), generations.begin()));
        EQ(reads, 5u * 256u);
        EQ(writes, 256u);
        EQ(starts, 8u);
        EQ(updates, 16u);
        EQ(ends, 8u);
        EQ(rows, 64u);
        EQ(unpack > 0, precision == Precision::w4a8);
        const auto next = plan_step(layout, {}, 5, 1, generations);
        EQ(next.batches.front().records.front().a[1], generations[0] + 1);
    }
}
} // namespace test
