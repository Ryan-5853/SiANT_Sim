#include "check.hpp"
#include "siant/endpoint.hpp"

namespace test {
using namespace siant;
namespace {
constexpr Instruction reset{Op::reset}, report{Op::report}, halt{Op::halt}, nop{};
constexpr Instruction fill{Op::fill, {axi, 32, 0xa5}}, copy{Op::copy, {dtcm, axi, 32}};
constexpr Route probe{}, boot{0, 1, 0}, work{0, 1, 1};

Bytes transact(Endpoint& mcu, View raw) {
    auto reception = mcu.receive(raw);
    CHECK(reception.action != Action::merged);
    auto answer = reception.reply;
    while (mcu.busy()) answer = mcu.complete();
    return answer;
}
Result send(Endpoint& mcu, Route route, std::initializer_list<Instruction> instructions) {
    return decode_response(transact(mcu, encode_request(route, instructions)), route).value();
}
void provision(Endpoint& mcu) {
    EQ(send(mcu, boot, {reset}).status, Status::ok);
    CHECK(mcu.memory().allocate({axi, 32}));
    CHECK(mcu.memory().allocate({dtcm, 32}));
}
void checksum(Bytes& bytes) {
    auto crc = crc32(View(bytes).first(bytes.size() - 4));
    for (unsigned i = 0; i < 4; ++i) bytes[bytes.size() - 4 + i] = crc >> (8 * i);
}
} // namespace

void malformed() {
    Endpoint m;
    provision(m);
    auto frame = encode_request(work, std::array{fill});
    auto wrong = frame;
    wrong[28] ^= 1;
    CHECK(transact(m, wrong).empty());
    CHECK(transact(m, View(frame).first(51)).empty());
    EQ(m.link_errors(), 2u);
    EQ(m.memory().valid_bytes(), 0u);
    EQ(m.next_seq(), 1u);
    wrong = frame;
    wrong[3] = 2;
    checksum(wrong);
    EQ(decode_response(transact(m, wrong), work).value().status, Status::version);
    wrong = frame;
    wrong[4] = 0x81;
    checksum(wrong);
    EQ(decode_response(transact(m, wrong), work).value().status, Status::frame);
    wrong = frame;
    wrong.resize(20);
    wrong[6] = 0;
    checksum(wrong);
    EQ(decode_response(transact(m, wrong), work).value().status, Status::frame);
    wrong = frame;
    wrong.resize(564);
    wrong[6] = 17;
    checksum(wrong);
    CHECK(transact(m, wrong).empty());
    EQ(send(m, {1, 1, 1}, {nop}).status, Status::frame);
    EQ(m.next_seq(), 1u);
    EQ(decode_response(transact(m, frame), work).value().status, Status::ok);
    EQ(m.completed(), 1u);
    for (auto pos : {1u, 2u, 3u, 16u, 28u}) {
        const Route route{0, 1, m.next_seq()};
        frame = encode_request(route, std::array{fill});
        frame[16 + pos] = 1;
        checksum(frame);
        auto answer = decode_response(transact(m, frame), route).value();
        EQ(answer.status, Status::format);
        EQ(answer.detail, pos);
        EQ(answer.failed, 0u);
        EQ(m.next_seq(), route.seq + 1);
    }
    EQ(m.completed(), 1u);
    const Route last{0, 1, m.next_seq()};
    auto maximum = encode_request(last, std::array<Instruction, 16>{});
    EQ(decode_response(transact(m, maximum), last).value().completed, 16u);
}

void sequence() {
    Endpoint m;
    provision(m);
    EQ(send(m, boot, {reset}).status, Status::ok);
    EQ(send(m, {0, 1, 3}, {nop}).status, Status::sequence);
    const auto raw = encode_request(work, std::array{fill});
    EQ(m.receive(raw).action, Action::dispatch);
    EQ(m.state(), State::running);
    EQ(m.receive(raw).action, Action::merged);
    EQ(m.memory().valid_bytes(), 0u);
    auto probe_raw = encode_request(probe, std::array{report});
    auto query = m.receive(probe_raw);
    EQ(query.action, Action::reply);
    EQ(decode_response(query.reply, probe).value().report[0], 2u);
    auto answer = m.complete();
    EQ(hex(transact(m, raw)), hex(answer));
    EQ(send(m, work, {nop}).status, Status::sequence);
    EQ(m.completed(), 1u);
    EQ(m.next_seq(), 2u);
    EQ(send(m, boot, {reset}).status, Status::sequence);
    EQ(send(m, {0, 1, 2}, {reset}).status, Status::sequence);
    EQ(send(m, {0, 2, 0}, {reset}).status, Status::ok);
    EQ(send(m, work, {fill}).status, Status::sequence);
    EQ(send(m, boot, {reset}).status, Status::sequence);
    EQ(m.next_seq(), 1u);
    EQ(m.memory().valid_bytes(), 0u);
}

void batch() {
    Endpoint m;
    provision(m);
    auto result = send(m, work, {fill, copy});
    EQ(result.status, Status::ok);
    EQ(result.completed, 2u);
    EQ(hex(m.memory().observe({dtcm, 32})), hex(Bytes(32, 0xa5)));
    EQ(send(m, {0, 2, 0}, {reset}).status, Status::ok);
    auto invalid = copy;
    invalid.a[2] = 33;
    result = send(m, {0, 2, 1}, {fill, invalid});
    EQ(result.status, Status::range);
    EQ(result.failed, 1u);
    EQ(result.completed, 0u);
    EQ(m.memory().valid_bytes(), 0u);
    EQ(m.completed(), 0u);
    CHECK(send(m, {0, 2, 1}, {fill, invalid}) == result);
    EQ(send(m, {0, 2, 1}, {fill}).status, Status::sequence);
    EQ(send(m, {0, 2, 2}, {copy}).status, Status::hazard);
    EQ(send(m, {0, 2, 3}, {{Op::fill, {axi, 0, 0}}}).detail, 1u);
    EQ(send(m, {0, 2, 4}, {{Op::fill, {axi, 1, 256}}}).status, Status::shape);
    EQ(send(m, {0, 2, 5}, {{Op::copy, {axi, dtcm, 0}}}).status, Status::shape);
    EQ(send(m, {0, 2, 6}, {{static_cast<Op>(0x20)}}).status, Status::opcode);
    EQ(m.memory().valid_bytes(), 0u);
    const Route route{0, 2, 7};
    const auto raw = encode_request(route, std::array{fill, copy, nop});
    EQ(m.receive(raw).action, Action::dispatch);
    CHECK(m.complete().empty());
    EQ(m.memory().valid_bytes(), 32u);
    auto failed = m.complete({Status::io, 17});
    result = decode_response(failed, route).value();
    EQ(result.status, Status::io);
    EQ(result.completed, 1u);
    EQ(result.failed, 1u);
    EQ(result.detail, 17u);
    EQ(m.state(), State::fault);
    EQ(hex(transact(m, raw)), hex(failed));
    EQ(m.memory().valid_bytes(), 32u);
    EQ(send(m, {0, 2, 8}, {report}).report[0], 4u);
    EQ(send(m, {0, 2, 9}, {nop}).status, Status::state);
    EQ(send(m, {0, 3, 0}, {reset}).status, Status::ok);
    EQ(m.state(), State::ready);
}

void control() {
    Endpoint m;
    auto info = send(m, probe, {report});
    CHECK((info.report == std::array<std::uint32_t, 5>{0, 0, 0, 262144, 98304}));
    EQ(send(m, work, {nop}).status, Status::sequence);
    provision(m);
    EQ(send(m, probe, {report}).report[2], 1u);
    EQ(send(m, work, {nop}).status, Status::ok);
    info = send(m, {0, 1, 2}, {report});
    CHECK((info.report == std::array<std::uint32_t, 5>{1, 1, 3, 262144, 98304}));
    EQ(send(m, {0, 1, 3}, {nop, report}).failed, 1u);
    EQ(send(m, {0, 1, 4}, {halt, nop}).status, Status::state);
    EQ(send(m, {0, 1, 5}, {reset, nop}).status, Status::state);
    EQ(send(m, {0, 1, 6}, {fill, halt}).completed, 2u);
    EQ(m.state(), State::halted);
    EQ(send(m, {0, 1, 7}, {fill}).status, Status::state);
    EQ(send(m, {0, 1, 8}, {report}).report[0], 3u);
    EQ(m.state(), State::halted);
    EQ(m.memory().valid_bytes(), 32u);
    EQ(send(m, {0, 2, 0}, {{Op::reset, {1}}}).status, Status::format);
    EQ(m.epoch(), 1u);
    EQ(send(m, {0, 2, 0}, {reset}).status, Status::ok);
    EQ(m.state(), State::ready);
    EQ(m.memory().valid_bytes(), 0u);
    EQ(m.completed(), 0u);
    EQ(m.next_seq(), 1u);
    CHECK(!m.busy());
}
} // namespace test
