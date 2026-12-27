#include "kernel_fixture.hpp"

namespace test {
namespace {
void initial_zero() {
    constexpr auto d = dtcm, w = axi, x = axi + 32;
    KernelFixture f;
    const std::array rows{
        Instruction{Op::dot, {d, w, x, 2}, 1},
        Instruction{Op::gemv, {d, w, x, 1, 2}, 1},
        Instruction{Op::gemm, {d, w, x, 1, 1, 2}, 1}
    };
    for (auto op : rows) {
        auto check = [&](float initial, bool acc, float expected) {
            f.floats(d, {initial});
            op.flags = acc ? 1 : 0;
            const auto tx = f.send({op});
            EQ(tx.macs, 2u);
            EQ(bits(read_f32(f.mem.observe({d, 4}), 0)), bits(expected));
        };
        // No ACC starts at +0, even when the prior destination was -0.
        // ACC really reads that sign. A final blanket zero fix would be wrong.
        f.floats(w, {-0.0f, -0.0f});
        f.floats(x, {1, 1});
        check(-0.0f, false, 0.0f);
        check(-0.0f, true, -0.0f);
        check(0.0f, true, 0.0f);
        const auto smallest = std::numeric_limits<float>::denorm_min();
        f.floats(w, {-smallest, -smallest});
        f.floats(x, {0.5f, 0.25f});
        check(-0.0f, false, 0.0f);
        check(-0.0f, true, -0.0f);
        f.floats(x, {1, 0.25f});
        check(-0.0f, false, -smallest);
        f.floats(x, {1, -1});
        check(-0.0f, true, 0.0f);
    }
}
} // namespace

void gemm() {
    initial_zero();
    constexpr auto d = dtcm, w = axi, x = axi + 32;
    const Instruction whole{Op::gemm, {d, w, x, 2, 2, 3}, 1};
    for (bool numeric : {true, false}) {
        KernelFixture f(numeric);
        f.floats(w, {1, 2, 3, -1, 0, 4});
        f.floats(x, {2, -1, 3, 0, 2, 1});
        auto tx = f.send({whole});
        EQ(tx.macs, 12u);
        EQ(cycles(whole, {}), 52u + 48u + 4u);
        CHECK(f.mem.readable({d, 16}));
        if (numeric) f.expect(d, {9, 10, 7, 4});
        // Pack each K slice separately, preserving both token and row strides.
        f.floats(w, {1, 2, -1, 0, 3, 4});
        f.floats(x, {2, -1, 0, 2, 3, 1});
        auto split = f.send({{Op::gemm, {d, w, x, 2, 2, 2}, 1},
                             {Op::gemm, {d, w + 16, x + 16, 2, 2, 1}, 1, 1}});
        EQ(split.macs, 12u);
        if (numeric) f.expect(d, {9, 10, 7, 4});
        f.send({{Op::gemm, {d + 16, w, x, 2, 1, 2}, 1, 1}}, Status::hazard);
        f.send({{Op::gemm, {w, w, x, 2, 1, 2}, 1}}, Status::hazard);
        f.send({{Op::gemm, {d, w, x, 2, 0, 1}, 1}}, Status::shape);
        f.send({{Op::gemm, {d, w, x, 2, UINT32_MAX, 1}, 2}}, Status::range);
        f.send({{Op::gemm, {d, w, x, 2, 1, UINT32_MAX}, 2}}, Status::range);
    }
    KernelFixture q;
    CHECK(q.mem.write({w+1, 6}, Bytes{1, 2, 3, 255, 0, 4}));
    CHECK(q.mem.write({x+3, 6}, Bytes{2, 255, 3, 0, 2, 1}));
    q.send({{Op::gemm, {d, w+1, x+3, 2, 2, 3}, 2}});
    auto sums = q.mem.observe({d, 16});
    const std::array expected{9, 10, 7, 4};
    for (unsigned i = 0; i < expected.size(); ++i) EQ(read_i32(sums, i), expected[i]);

    q.floats(x + 32, {2, .5f});
    const Instruction decode{Op::dequantize, {d, w+1, x + 32, 2, 3}, 2};
    q.send({decode});
    q.expect(d, {2, 4, 6, -.5f, 0, 2});
    EQ(cycles(decode, {}), 76u);
    q.send({{Op::dequantize, {d, w+1, x + 32, 2, 3, x}, 2}}, Status::format);
    q.send({{Op::dequantize, {w, w+1, x + 32, 2, 3}, 2}}, Status::hazard);
    CHECK(q.mem.write({w+5, 1}, Bytes{128}));
    auto bad = q.send({decode}, Status::numeric);
    EQ(bad.reply->detail, 4u);
    EQ(q.mcu.state(), State::fault);
    CHECK(!q.mem.readable({d, 24}));
}
} // namespace test
