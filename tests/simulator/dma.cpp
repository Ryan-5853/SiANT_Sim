#include "check.hpp"
#include "siant/runtime.hpp"

namespace test {
using namespace siant;
namespace {
constexpr Instruction read_w{Op::prefetch, {0, 1, 0x1000, 0, 24}};
constexpr Instruction read_x{Op::prefetch, {1, 1, 0x1100, 0, 12}};
constexpr Instruction w{Op::load_async, {axi, 0, 1, 24, 1}};
constexpr Instruction x{Op::load, {axi + 0x20000, 1, 1, 12}};
constexpr Instruction wait1{Op::wait, {1}}, wait2{Op::wait, {2}}, signal{Op::signal, {1}};
constexpr Instruction gemv{Op::gemv, {axi + 0x28000, axi, axi + 0x20000, 2, 3}, 1};
constexpr Instruction reserve{Op::reserve, {0, 2, 8}};
constexpr Instruction store{Op::store_async, {axi + 0x28000, 0, 2, 8, 2}};
constexpr Instruction flush{Op::flush, {0, 2, 0x1200, 0, 8}};

struct System {
    Fabric fabric;
    Endpoint control{fabric}, mcu{fabric.windows()};
    Runtime shared{control, {}, {}}, local{mcu, {}, {}};
    System() {
        EQ(shared.probe().reply.value().report[3], 8u);
        EQ(local.probe().reply.value().report[4], 98304u);
        EQ(shared.reset(1).status, Status::ok);
        EQ(local.reset(1).status, Status::ok);
        // Independent IEEE 754 little-endian inputs.
        CHECK(fabric.ddr().allocate({0x1000, 24}, false, Bytes{
            0,0,128,63, 0,0,0,64, 0,0,64,64, 0,0,128,191, 0,0,0,0, 0,0,128,64}));
        CHECK(fabric.ddr().allocate({0x1100, 12}, false, Bytes{
            0,0,0,64, 0,0,128,191, 0,0,64,64}));
        CHECK(fabric.ddr().allocate({0x1200, 8}, true));
        CHECK(mcu.memory().allocate({axi, 32}, 32));
        CHECK(mcu.memory().allocate({axi + 0x20000, 12}, 32));
        CHECK(mcu.memory().allocate({axi + 0x28000, 8}, 32));
    }
    Result check(std::initializer_list<Instruction> program, Status expected) {
        auto result = local.submit(program).reply.value();
        EQ(result.status, expected);
        if (expected != Status::ok) EQ(result.completed, 0u);
        return result;
    }
};
} // namespace

void dma() {
    System s;
    EQ(s.shared.submit(std::array{read_w}).status, Status::ok);
    EQ(s.shared.submit(std::array{read_x}).status, Status::ok);
    s.check({wait1}, Status::event);
    s.check({signal}, Status::event);
    s.check({signal, signal, wait1}, Status::event);
    s.check({signal, wait1, wait1}, Status::event);
    s.check({{Op::signal, {9}}}, Status::event);
    s.check({{Op::wait, {0}}}, Status::event);
    s.check({signal, wait1}, Status::ok);
    s.check({w, signal, wait1}, Status::event);
    s.check({w, x}, Status::event);
    auto error = s.check({w, x, gemv}, Status::hazard);
    EQ(error.failed, 2u);
    EQ(error.detail, axi);
    s.check({w, {Op::fill, {axi + 31, 1, 0}}, wait1}, Status::hazard);
    s.check({w, {Op::copy, {axi + 0x20000, axi + 25, 3}}, wait1}, Status::hazard);
    s.check({w, wait1, w, wait1}, Status::window);
    s.check({{Op::load, {dtcm, 0, 1, 24}}}, Status::range);
    s.check({{Op::load, {axi + 1, 0, 1, 24}}}, Status::align);
    s.check({{Op::load, {axi, 0, 2, 24}}}, Status::window);
    EQ(s.fabric.windows().state(0), WindowState::input_ready);
    EQ(s.mcu.memory().valid_bytes(), 0u);
    s.check({w, x, wait1, gemv}, Status::ok);
    CHECK(s.mcu.events_empty());
    EQ(hex(s.mcu.memory().observe({axi + 0x28000, 8})), "0000104100002041");

    // An actual DMA fault reports its producer, not the blocked WAIT.
    System failed;
    EQ(failed.shared.submit(std::array{read_w}).status, Status::ok);
    auto& mcu = failed.mcu;
    auto frame = encode_request({0, 1, 1}, std::array{Instruction{}, w, wait1});
    EQ(mcu.receive(frame).action, Action::dispatch);
    CHECK(mcu.complete().empty());
    CHECK(mcu.begin_transfer());
    CHECK(mcu.waiting());
    auto reply = mcu.end_transfer({Status::io, 71});
    auto result = decode_response(reply, {0, 1, 1}).value();
    EQ(result.status, Status::io);
    EQ(result.failed, 1u);
    EQ(result.completed, 1u);
    EQ(result.detail, 71u);
    EQ(mcu.state(), State::fault);
    EQ(failed.fabric.windows().state(0), WindowState::poisoned);
    EQ(mcu.memory().fill({axi, 1}, 0).status, Status::hazard);
    EQ(failed.shared.reset(2).status, Status::ok);
    EQ(failed.local.reset(2).status, Status::ok);
    CHECK(mcu.events_empty());
    CHECK(mcu.memory().fill({axi, 1}, 0));

    // A CPU completion or a duplicate transfer end must not publish DDR.
    System guarded;
    auto& queue = guarded.control;
    auto request = encode_request({0x80, 1, 1}, std::array{read_w});
    EQ(queue.receive(request).action, Action::dispatch);
    bool refused = false;
    try { queue.complete(); } catch (const std::logic_error&) { refused = true; }
    CHECK(refused);
    EQ(guarded.fabric.windows().state(0), WindowState::free);
    CHECK(queue.begin_transfer());
    CHECK(!queue.end_transfer().empty());
    refused = false;
    try { queue.end_transfer(); } catch (const std::logic_error&) { refused = true; }
    CHECK(refused);
    EQ(guarded.fabric.windows().state(0), WindowState::input_ready);
}

void commit() {
    for (const bool lose : {false, true}) {
        System s;
        const ReplyFilter filter = [lose](auto attempt, Bytes&) { return !lose || attempt > 1; };
        auto a = s.shared.submit(std::array{read_w}, filter);
        auto b = s.shared.submit(std::array{read_x});
        auto c = s.local.submit(std::array{w, x, wait1, gemv}, filter);
        auto d = s.shared.submit(std::array{reserve});
        auto e = s.local.submit(std::array{store, wait2}, filter);
        for (auto* tx : {&a, &b, &c, &d, &e}) EQ(tx->status, Status::ok);
        CHECK(s.fabric.ddr().observe({0x1200, 8}).empty());
        EQ(s.fabric.windows().state(0), WindowState::output_ready);
        CHECK(s.mcu.events_empty());
        auto f = s.shared.submit(std::array{flush}, filter);
        EQ(f.status, Status::ok);
        CHECK(s.fabric.windows().idle());
        EQ(hex(s.fabric.ddr().observe({0x1200, 8})), "0000104100002041");
        EQ(a.ddr_read_bytes + b.ddr_read_bytes, 36u);
        EQ(f.ddr_write_bytes, 8u);
        EQ(c.data_read_bytes, 36u);
        EQ(e.data_write_bytes, 8u);
        EQ(c.macs, 6u);
        EQ(s.mcu.completed(), 6u);
        EQ(s.control.completed(), 4u);
        EQ(f.request_frames, lose ? 2u : 1u);
        EQ(f.response_frames, lose ? 2u : 1u);
        if (!lose) {
            EQ(a.elapsed, 3315u);
            EQ(b.elapsed, 3278u);
            EQ(c.elapsed, 671616u);
            EQ(d.elapsed, 3040u);
            EQ(e.elapsed, 456059u);
            EQ(f.elapsed, 3365u);
            EQ(c.request_bytes + e.request_bytes, 232u);
            EQ(c.response_bytes + e.response_bytes, 104u);
        }
    }
    System stale;
    CHECK(stale.shared.submit(std::array{read_w}).status == Status::ok);
    stale.check({w, wait1}, Status::ok);
    EQ(stale.shared.submit(std::array{Instruction{Op::reserve, {0, 1, 8}}}).status, Status::window);
    EQ(stale.shared.submit(std::array{reserve}).status, Status::ok);
    EQ(stale.shared.submit(std::array{flush}).status, Status::window);
    CHECK(stale.fabric.ddr().observe({0x1200, 8}).empty());
}
} // namespace test
