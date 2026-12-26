#include "check.hpp"
#include "siant/runtime.hpp"

namespace test {
using namespace siant;
namespace {
constexpr std::array fill{Instruction{Op::fill, {axi, 32, 0xa5}}};
constexpr std::array query{Instruction{Op::report}};

Transaction run(Endpoint& mcu, Policy policy = {}, ReplyFilter fault = {}) {
    Runtime runtime(mcu, {}, policy);
    CHECK(runtime.probe().status == Status::ok);
    EQ(runtime.reset(1).status, Status::ok);
    CHECK(mcu.memory().allocate({axi, 32}));
    return runtime.submit(fill, fault);
}

std::vector<int> contention(bool reverse) {
    Clock clock;
    Resource shared;
    std::vector<int> order;
    auto submit = [&](std::uint8_t id) {
        shared.request(clock, {id, 1, 0}, 205000,
            [&, id](Slot slot) {
                EQ(slot.ready, 0u);
                EQ(slot.start, id * 205000u);
                EQ(clock.now(), slot.start);
                order.push_back(id);
            },
            [&, id](Slot slot) {
                EQ(slot.end, (id + 1) * 205000u);
                EQ(clock.now(), slot.end);
                order.push_back(10 + id);
            });
    };
    submit(reverse ? 1 : 0);
    submit(reverse ? 0 : 1);
    clock.run();
    EQ(clock.now(), 410000u);
    return order;
}

void response_validation() {
    constexpr Route route{0, 1, 1};
    const auto verify = [route](Result result, const auto& program) {
        return verify_reply(encode_response(route, result), route, program, {});
    };
    Result ok{Status::ok, no_index, 1};
    CHECK(verify(ok, fill));
    ok.completed = 2;
    CHECK(!verify(ok, fill));
    ok.completed = 1;
    ok.report[3] = 1;
    CHECK(!verify(ok, fill));
    CHECK(!verify({Status::range, 1, 0}, fill));
    CHECK(!verify({Status::range, 0, 1}, fill));
    CHECK(!verify({Status::range, no_index, 1}, fill));
    CHECK(verify({Status::range, 0, 0}, fill));
    Result info{Status::ok, no_index, 1, 0, {1, 1, 2, 262144, 98304}};
    CHECK(verify(info, query));
    for (unsigned i = 0; i < 5; ++i) {
        auto bad = info;
        bad.report[i] += 16;
        CHECK(!verify(bad, query));
    }
    info.report[2] = 0;
    CHECK(!verify_reply(encode_response({}, info), {}, query, {}));
}
} // namespace

void clock() {
    EQ(duration_ns(520, 3'000'000), 173334u);
    EQ(duration_ns(84, 520'000'000), 162u);
    EQ(duration_ns(UINT64_MAX, 1'000'000'000), UINT64_MAX);
    for (auto op : {0, 1, 2}) {
        bool error = false;
        try {
            if (op == 0) (void)plus_ns(UINT64_MAX, 1);
            if (op == 1) (void)duration_ns(UINT64_MAX, 1);
            if (op == 2) (void)duration_ns(1, 0);
        } catch (const std::exception&) { error = true; }
        CHECK(error);
    }
    CHECK((contention(false) == std::vector<int>{0, 10, 1, 11}));
    CHECK(contention(true) == contention(false));
    Clock q;
    std::vector<int> order;
    auto timer = q.post(7, Phase::timeout, {}, [&] { order.push_back(99); });
    q.post(7, Phase::arrive, {}, [&] { order.push_back(2); timer.cancel(); });
    q.post(7, Phase::complete, {1}, [&] { order.push_back(1); });
    q.post(7, Phase::arbitrate, {}, [&] { order.push_back(3); });
    q.post(1234, Phase::timeout, {}, [&] { order.push_back(4); }).cancel();
    q.run();
    CHECK((order == std::vector<int>{1, 2, 3}));
    EQ(q.now(), 7u);
    EQ(cycles(fill[0], {}), 84u);
    EQ(cycles({Op::copy, {axi, axi + 32, 32}}, {}), 116u);
    EQ(cycles({Op::copy, {axi, dtcm, 33}}, {}), 94u);
    EQ(cycles({Op::copy, {dtcm, dtcm + 32, 32}}, {}), 84u);
    Endpoint mcu;
    auto tx = run(mcu, {346830, 0, true});
    EQ(tx.elapsed, 346830u);
    EQ(tx.status, Status::ok);
    EQ(tx.request_frames, 1u);
    EQ(tx.events.size(), 6u);
    EQ(tx.events[0].time_ns, 0u);
    EQ(tx.events[1].time_ns, 173334u);
    EQ(tx.events[2].valid_bytes, 0u);
    EQ(tx.events[3].valid_bytes, 32u);
    EQ(tx.events[3].time_ns, 173496u);
    EQ(tx.events[4].time_ns, 173496u);
    EQ(tx.events[5].time_ns, 346830u);
}

void retry() {
    response_validation();
    Endpoint a;
    auto once = run(a, {400000, 2}, [](auto frame, Bytes&) { return frame != 1; });
    EQ(once.status, Status::ok);
    EQ(once.elapsed, 746668u);
    EQ(once.instructions, 1u);
    EQ(once.request_bytes, 104u);
    EQ(once.response_bytes, 104u);
    EQ(a.completed(), 1u);
    EQ(a.next_seq(), 2u);
    Endpoint b;
    auto lost = run(b, {400000, 2}, [](auto, Bytes&) { return false; });
    EQ(lost.status, Status::timeout);
    EQ(lost.elapsed, 1200000u);
    EQ(lost.request_frames, 3u);
    EQ(lost.response_frames, 3u);
    EQ(lost.request_bytes, 156u);
    EQ(lost.response_bytes, 156u);
    CHECK(!lost.reply);
    CHECK(lost.response.empty());
    EQ(b.completed(), 1u);
    Endpoint c;
    auto corrupt = run(c, {400000, 1}, [](auto frame, Bytes& reply) {
        if (frame == 1) reply = encode_response({0, 1, 1}, {Status::ok, no_index, 2});
        return true;
    });
    EQ(corrupt.status, Status::ok);
    EQ(corrupt.request_frames, 2u);
    EQ(c.completed(), 1u);
    Endpoint d;
    auto late = run(d, {346829, 0});
    EQ(late.status, Status::timeout);
    EQ(late.elapsed, 346829u);
    CHECK(!late.reply);
    EQ(d.completed(), 1u);

    // The original reply wins 1 ns after retry transmission starts. Finish
    // draining both physical frames before permitting sequence 2.
    Endpoint e;
    Runtime runtime(e, {}, {346829, 1});
    EQ(runtime.reset(1).status, Status::ok);
    CHECK(e.memory().allocate({axi, 32}));
    auto early = runtime.submit(fill);
    EQ(early.status, Status::ok);
    EQ(early.reply_ns.value(), 346830u);
    EQ(early.elapsed, 693497u);
    EQ(early.request_bytes, 104u);
    EQ(early.response_bytes, 104u);
    EQ(early.instructions, 1u);
    EQ(early.events.back().type, "response_duplicate");
    EQ(early.events.back().attempt, 2u);
    EQ(e.completed(), 1u);
    CHECK(!e.busy());
    auto next = runtime.submit(std::array{Instruction{Op::nop}});
    EQ(next.status, Status::ok);
    EQ(next.route.seq, 2u);
    EQ(next.elapsed, 346768u);
}
} // namespace test
