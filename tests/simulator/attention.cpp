#include "kernel_fixture.hpp"

namespace test {
void attention() {
    constexpr auto q = axi, k = axi + 64, v = axi + 128, a = dtcm, d = dtcm + 128;
    const Instruction whole{Op::att_step, {a, q, k, v, 2, 2, bits(1)}, 1, 8};
    const Instruction first{Op::att_step, {a, q, k, v, 1, 2, bits(1)}, 1, 8};
    const Instruction last{Op::att_step, {a, q, k+8, v+8, 1, 2, bits(1)}, 1};
    const Instruction end{Op::att_end, {d, a, 2}, 1};
    EQ(cycles(whole, {}), 244u);
    for (bool numeric : {true, false}) {
        KernelFixture f(numeric);
        f.floats(q, {1, 0});
        f.floats(k, {0, 0, std::log(3.f), 0});
        f.floats(v, {2, 4, 6, 0});
        auto together = f.send({whole, end});
        EQ(together.macs, 8u);
        CHECK(f.mcu.attention_empty());
        CHECK(f.mem.readable({d, 8}));
        Bytes result;
        if (numeric) {
            f.expect(d, {5, 1});
            auto r = f.mem.observe({d, 8});
            result.assign(r.begin(), r.end());
        }
        // Ended state, even with initialized bytes, is not a live query.
        f.send({last}, Status::hazard);
        f.send({end}, Status::hazard);
        f.send({first, first}, Status::hazard);
        CHECK(f.mcu.attention_empty());
        f.send({first});
        CHECK(!f.mcu.attention_empty());
        if (numeric) f.expect(a, {0, 1, 2, 4});
        f.send({first}, Status::hazard);
        f.send({{Op::fill, {q, 1, 0}}}, Status::hazard);
        f.send({{Op::copy, {d, a, 4}}}, Status::hazard);
        f.send({{Op::att_step, {a, q, k, v, 1, 1, bits(1)}, 1}}, Status::hazard);
        f.send({{Op::att_step, {a, v, k, v, 1, 2, bits(1)}, 1}}, Status::hazard);
        f.send({{Op::att_step, {a, q, k, v, 1, 2, bits(.5f)}, 1}}, Status::hazard);
        f.send({{Op::att_end, {a+4, a, 2}, 1}}, Status::hazard);
        f.send({{Op::att_end, {d, a, 1}, 1}}, Status::hazard);
        f.send({last, end});
        CHECK(f.mcu.attention_empty());
        if (numeric) {
            auto r = f.mem.observe({d, 8});
            CHECK(std::equal(r.begin(), r.end(), result.begin(), result.end()));
        }
        f.send({{Op::att_step, {a, q, k, v, 0, 2, bits(1)}, 1, 8}}, Status::shape);
        f.send({{Op::att_step, {a, q, k, v, 1, 2, bits(1)}, 1, 1}}, Status::format);
        f.send({{Op::att_step, {a, q, k, v, 1, UINT32_MAX, bits(1)}, 1, 8}}, Status::range);
        f.send({first});
        EQ(f.link.reset(2).status, Status::ok);
        CHECK(f.mcu.attention_empty());
        f.send({last}, Status::hazard);
    }
    KernelFixture f;
    f.floats(q, {1, 0});
    f.floats(k, {0, 0});
    f.floats(v, {1, std::numeric_limits<float>::quiet_NaN()});
    auto tx = f.send({first}, Status::numeric);
    EQ(tx.reply->detail, 1u);
    CHECK(!f.mem.readable({a, 4}));
}
} // namespace test
