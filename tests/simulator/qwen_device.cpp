#include "check.hpp"
#include "siant/dot.hpp"
#include "siant/experimental/qwen_bounded.hpp"

#include <algorithm>
#include <iostream>

namespace {
using namespace siant;
using namespace siant::qwen::bounded;

template<class Failure = std::invalid_argument, class F>
void rejects(F f) {
    bool hit = false;
    try { f(); }
    catch (const Failure&) { hit = true; }
    CHECK(hit);
}

void limits() {
    Layout layout(96);
    auto first = layout.add("a", 1, false);
    auto second = layout.add("b", 33, true);
    EQ(first.address, 0u);
    EQ(second.address, 32u);
    EQ(layout.size(), 96u);
    rejects([&] { layout.add("c", 1, true); });
    rejects([&] { (void)part(second, 32, 2); });
    rejects([&] { (void)part(first, UINT32_MAX, 1); });
    rejects([&] { (void)part(Region{dtcm, 4}, 0, 0); });
    rejects([&] { Layout empty(32); empty.add("a", 0, true); });
    rejects([&] { Layout a(64); a.add("x", 32, true); a.add("x", 1, false); });
    Limits l;
    l.context = 513;
    rejects([&] { Device d(l); });
    l = {};
    l.ddr_bytes += 1;
    rejects([&] { Device d(l); });
    l = {};
    l.window_bytes = 33;
    rejects([&] { Device d(l); });
    l = {};
    l.pools.axi_bytes += 1;
    rejects([&] { Device d(l); });
}

void catalog() {
    for (auto bits : {8u, 4u}) {
        Limits limits;
        const Model m(limits, bits, 32);
        EQ(m.weight_bytes, bits == 8 ? 756481536u : 507674112u);
        EQ(m.layout.size(), bits == 8 ? 810733184u : 561925760u);
        EQ(m.tied.bits, 8u);
        EQ(m.parameters.size(), 320 + 187u);
        std::uint64_t end = 0;
        for (const auto& object : m.layout.entries()) {
            EQ(object.range.address, end);
            EQ(object.range.address % 32, 0u);
            end += object.range.size;
        }
        EQ(end, m.layout.size());
        for (unsigned i = 0; i < 24; ++i) {
            const auto& block = m.blocks.at(i);
            EQ(block.linear, i % 4 != 3);
            EQ(block.q.bits, bits);
            if (block.linear) {
                EQ(block.states[0].size, 1u << 20);
                EQ(block.history[1].size, 73728u);
            } else EQ(block.values.size, 512 * 512 * 4u);
        }
        limits.ddr_bytes = end;
        EQ(Model(limits, bits, 128).layout.size(), end);
        --limits.ddr_bytes;
        rejects([&] { Model shortfall(limits, bits, 32); });
        limits = {};
        limits.context = 8;
        EQ(Model(limits, bits, 8).layout.size(), end - 504u * (6 * 4096 + 256));
        Device device(limits);
        Local slots(device, bits);
        EQ(device.axi_objects().size(), bits == 8 ? 184832u : 250368u);
        EQ(device.dtcm_objects().size(), 6144 + 32 + 4096 + 32 + 1024 + 128u);
        limits.pools.axi_bytes = static_cast<unsigned>(device.axi_objects().size()) - 1;
        Device small(limits);
        rejects([&] { Local invalid(small, bits); });
    }
    rejects([] { Model f32({}, 32, 32); });
    rejects([] { Model tail({}, 4, 17); });
    rejects([] { Model uneven({}, 8, 24); });
    rejects([] { Model small({8, 1ull << 30, {}, 16384}, 8, 64); });
}

void transfers() {
    using enum Access;
    Limits limits{8, 192, {192, 96}, 32};
    std::ostringstream trace;
    Device d(limits, &trace);
    Layout layout(limits.ddr_bytes);
    const auto input = layout.add("input", 68, false);
    const auto output = layout.add("output", 68, true);
    siant::Bytes values;
    for (unsigned i = 0; i < 17; ++i) {
        auto bytes = f32_bytes(static_cast<float>(i));
        values.insert(values.end(), bytes.begin(), bytes.end());
    }
    d.bind(layout.entries().front(), values);
    d.bind(layout.entries().back());
    rejects([&] { d.bind(layout.entries().front(), values); });
    auto a = d.local("input", 68), b = d.local("output", 68);
    auto t = d.local("local", 68, true);
    rejects([&] { d.local("too_large", 1); });
    rejects([&] { d.local("too_large", 1, true); });
    rejects([&] { d.load(a, input); });
    d.start();
    rejects([&] { d.start(); });
    rejects([&] { d.local("late", 1); });
    rejects([&] { d.load(a, output); });
    rejects([&] { d.load(t, input); });
    rejects([&] { d.load(Region{a.address + 4, 4}, part(input, 0, 4)); });
    rejects([&] { d.load(a, part(input, 0, 32)); });
    rejects([&] { d.load(a, {input.address + 4, 68}); });
    rejects([&] { d.store(output, a); });
    rejects([&] { d.discard(input); });
    rejects([&] { d.compute({Op::reset}); });
    d.load(a, input);
    rejects([&] { d.store(input, a); });
    CHECK(!d.visible(output));
    d.compute({Op::copy, {t.address, a.address, a.size}});
    d.compute({Op::add, {b.address, t.address, a.address, 17}, 1});
    d.store(output, b);
    CHECK(d.visible(output));
    auto stored = d.observe(output);
    for (unsigned i = 0; i < 17; ++i) EQ(read_f32(stored, i), 2 * i);
    d.discard(output);
    rejects([&] { (void)d.observe(output); });
    const auto& totals = d.totals();
    EQ(totals.prefetch_bytes, 68u);
    EQ(totals.flush_bytes, 68u);
    EQ(totals.dma_locks_checked, 6u);
    EQ(totals.flush_checks, 3u);
    CHECK(d.drained());
    rejects([&] { d.extension("overlap", {{a, read}, {a, write}}, [](auto) {}); });
    rejects<std::domain_error>([&] {
        d.extension("incomplete", {{b, write}}, [](auto args) { args[0][0] = 1; });
    });
    rejects([&] { d.store(output, b); });
    d.extension("test_add", {{a, read}, {b, write}}, [](auto args) {
        std::transform(args[0].begin(), args[0].end(), args[1].begin(),
                       [](float x) { return x + 1; });
    });
    d.store(output, b);
    EQ(read_f32(d.observe(output), 16), 17.0f);
    d.position(Phase::begin, 0, 1);
    rejects([&] { (void)d.observe(b); });
    rejects([&] { d.position(Phase::begin, 0, 2); });
    rejects([&] { d.position(Phase::discard, 0, 2); });
    rejects([&] { d.position(Phase::commit, 1, 1); });
    d.position(Phase::discard, 0, 1);
    rejects([&] { d.position(Phase::begin, 0, 1); });
    d.position(Phase::begin, 0, 2);
    d.position(Phase::commit, 0, 2);
    rejects([&] { d.position(Phase::discard, 0, 2); });
    rejects([&] { d.position(Phase::begin, 0, 3); });
    d.halt();
    rejects([&] { d.load(a, input); });
    EQ(totals.requests, 2 * 2 + 3 * 2 + 2 + 2 * 3 * 3 + 1u);
    EQ(totals.replies, totals.requests);
    EQ(totals.request_bytes, totals.requests * 52);
    EQ(totals.response_bytes, totals.requests * 52);
    CHECK(trace.str().find("\"request_hex\":\"5341") != std::string::npos);
    CHECK(trace.str().find("\"extension\":\"test_add\"") != std::string::npos);
}
} // namespace

int main() {
    try { limits(); catalog(); transfers(); }
    catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
