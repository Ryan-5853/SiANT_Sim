#include "check.hpp"
#include "siant/dot.hpp"
#include "siant/fabric.hpp"

#include <limits>

namespace test {
using namespace siant;
namespace {
constexpr Route owner{0x80, 1, 1}, node{0, 1, 1};
constexpr Instruction get{Op::prefetch, {0, 1, 0, 0, 4}};
constexpr Instruction read{Op::load_async, {axi, 0, 1, 4, 1}};
constexpr Instruction reserve{Op::reserve, {0, 2, 4}};
constexpr Instruction store{Op::store, {axi, 0, 2, 4}};
constexpr Instruction flush{Op::flush, {0, 2, 128, 0, 4}};
} // namespace

void storage() {
    Ddr ddr(UINT64_MAX, true);
    CHECK(ddr.allocate({0, 4}, false, Bytes{1, 2, 3, 4}));
    CHECK(ddr.allocate({4, 4}, true));
    CHECK(ddr.allocate({1ull << 32, 4}, true));
    EQ(ddr.allocate({3, 2}, true).status, Status::hazard);
    EQ(ddr.allocate({UINT64_MAX - 1, 2}, true).status, Status::range);
    EQ(ddr.check({0, 1}, true).status, Status::range);
    EQ(ddr.check({4, 4}, false).status, Status::hazard);
    EQ(ddr.check({0, 8}, false).status, Status::range);
    EQ(hex(ddr.observe({1, 2})), "0203");

    Memory memory;
    CHECK(memory.allocate({axi, 24}, 32));
    EQ(memory.allocate({axi + 24, 1}).status, Status::hazard);
    EQ(memory.fill({axi + 24, 1}, 1).status, Status::range);
    CHECK(memory.allocate({axi + 32, 32}));
    CHECK(memory.allocate({axi + 64, 4}));
    EQ(memory.dma_range({axi + 64, 4}).status, Status::range);
    EQ(memory.dma_range({axi + 1, 4}).status, Status::align);
    EQ(memory.dma_range({dtcm, 4}).status, Status::range);
    CHECK(memory.lock({axi + 32, 3}));
    EQ(memory.fill({axi + 63, 1}, 0x11).status, Status::hazard);
    EQ(memory.lock({axi + 32, 4}).status, Status::hazard);
    memory.unlock({axi + 32, 3});
    CHECK(memory.fill({axi + 63, 1}, 0x11));
}

void windows() {
    Fabric fabric({256, 2, 32});
    Memory m;
    CHECK(m.allocate({axi, 32}));
    CHECK(fabric.ddr().allocate({0, 4}, false, Bytes{1, 2, 3, 4}));
    CHECK(fabric.ddr().allocate({128, 4}, true));
    auto& w = fabric.windows();
    CHECK(fabric.reset(1));
    CHECK(fabric.begin(owner, get));
    EQ(w.state(0), WindowState::filling);
    EQ(fabric.reset(2).status, Status::state);
    EQ(fabric.begin(owner, get).status, Status::window);
    EQ(w.check_dma(node, read).status, Status::window);
    EQ(fabric.finish({0x80, 1, 9}, get).status, Status::window);
    CHECK(fabric.finish(owner, get));
    EQ(w.state(0), WindowState::input_ready);
    EQ(w.check_dma({1, 1, 1}, read).status, Status::window);
    EQ(w.check_dma({0, 2, 1}, read).status, Status::window);
    auto bad = read;
    bad.a[3] = 3;
    EQ(w.check_dma(node, bad).status, Status::window);
    CHECK(w.start_dma(node, read, m));
    EQ(w.state(0), WindowState::reading);
    auto other = read;
    other.a[0] += 32;
    Memory wrong;
    EQ(w.finish_dma(node, read, wrong).status, Status::window);
    EQ(w.finish_dma(node, other, m).status, Status::window);
    EQ(w.finish_dma({1, 1, 1}, read, m).status, Status::window);
    EQ(w.finish_dma({0, 1, 2}, read, m).status, Status::window);
    EQ(m.fill({axi, 1}, 42).status, Status::hazard);
    EQ(w.state(0), WindowState::reading);
    CHECK(w.finish_dma(node, read, m));
    CHECK(w.idle());
    EQ(m.readable({axi, 4}).status, Status::hazard);
    EQ(m.fill({axi + 31, 1}, 1).status, Status::hazard);
    m.unlock({axi, 4}); // WAIT
    EQ(hex(m.observe({axi, 4})), "01020304");
    EQ(fabric.begin(owner, get).status, Status::window);
    EQ(fabric.begin(owner, {Op::reserve, {0, 2, 33}}).status, Status::window);
    CHECK(fabric.begin(owner, reserve));
    EQ(fabric.begin(owner, flush).status, Status::window);
    CHECK(w.start_dma(node, store, m));
    EQ(fabric.begin(owner, flush).status, Status::window);
    CHECK(w.finish_dma(node, store, m));
    EQ(w.state(0), WindowState::output_ready);
    CHECK(fabric.ddr().observe({128, 4}).empty());
    EQ(fabric.begin(owner, {Op::flush, {0, 2, 0, 0, 4}}).status, Status::range);
    CHECK(fabric.begin(owner, flush));
    EQ(w.state(0), WindowState::draining);
    CHECK(fabric.ddr().observe({128, 4}).empty());
    CHECK(fabric.finish(owner, flush));
    EQ(hex(fabric.ddr().observe({128, 4})), "01020304");
    CHECK(w.idle());
    CHECK(fabric.begin({0x81, 1, 1}, {Op::reserve, {0, 3, 4}}));
    EQ(fabric.begin(owner, {Op::drop, {0, 3}}).status, Status::window);
    CHECK(fabric.begin({0x81, 1, 2}, {Op::drop, {0, 3}}));
    CHECK(fabric.reset(2));
    CHECK(fabric.ddr().observe({128, 4}).empty());
    CHECK(fabric.begin({0x80, 2, 1}, get));
    EQ(fabric.finish(owner, get).status, Status::window);
    CHECK(fabric.finish({0x80, 2, 1}, get));
    CHECK(w.start_dma({0, 2, 1}, read, m));
    EQ(w.finish_dma(node, read, m).status, Status::window);
    EQ(m.readable({axi, 1}).status, Status::hazard);
    EQ(w.finish_dma({0, 2, 1}, read, m, {Status::io, 9}).status, Status::io);
    EQ(w.state(0), WindowState::poisoned);
    EQ(fabric.begin({0x80, 2, 2}, get).status, Status::window);
}

void dot() {
    Memory memory;
    CHECK(memory.allocate({axi, 96}));
    const auto put = [&](std::uint32_t offset, std::initializer_list<float> data) {
        for (auto v : data) {
            CHECK(memory.write({axi + offset, 4}, f32_bytes(v)));
            offset += 4;
        }
    };
    const Instruction gemv{Op::gemv, {axi + 64, axi, axi + 32, 2, 3}, 1};
    DotLayout layout;
    CHECK(dot_layout(gemv, layout));
    EQ(layout.macs(), 6u);
    EQ(check_dot(layout, memory).status, Status::hazard);
    put(0, {1, 2, 3, -1, 0, 4});
    put(32, {2, -1, 3});
    layout.accumulate = true;
    EQ(check_dot(layout, memory).status, Status::hazard);
    layout.accumulate = false;
    CHECK(execute_dot(layout, memory));
    EQ(hex(memory.observe({axi + 64, 8})), "0000104100002041");
    layout.accumulate = true;
    CHECK(execute_dot(layout, memory));
    EQ(read_f32(memory.observe({axi + 64, 8}), 1), 20.0f);
    CHECK(dot_layout({Op::dot, {axi + 72, axi, axi + 32, 3}, 1}, layout));
    CHECK(execute_dot(layout, memory));
    EQ(read_f32(memory.observe({axi + 72, 4}), 0), 9.0f);
    auto bad = gemv;
    bad.a[0] = axi;
    CHECK(dot_layout(bad, layout));
    EQ(check_dot(layout, memory).status, Status::hazard);
    bad.a[0] = axi + 1;
    EQ(dot_layout(bad, layout).status, Status::align);
    bad.a[3] = 0;
    EQ(dot_layout(bad, layout).status, Status::shape);
    bad.a[3] = bad.a[4] = UINT32_MAX;
    EQ(dot_layout(bad, layout).status, Status::range);
    put(0, {std::numeric_limits<float>::infinity()});
    CHECK(dot_layout(gemv, layout));
    EQ(execute_dot(layout, memory).status, Status::numeric);
    CHECK(memory.observe({axi + 64, 8}).empty());
}
} // namespace test
