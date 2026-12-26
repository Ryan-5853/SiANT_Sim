#include "kernel_fixture.hpp"
#include "siant/kernel.hpp"

namespace test {
namespace {
constexpr auto x = axi, y = axi + 128, d = dtcm, s = dtcm + 128;
constexpr auto inf = std::numeric_limits<float>::infinity();
} // namespace

void vector_ops() {
    KernelFixture f;
    f.floats(x, {2, -3});
    f.floats(y, {-1, 4});
    f.send({{Op::add, {d, x, y, 2}, 1},
            {Op::mul, {d + 8, x, y, 2}, 1},
            {Op::scale, {x, x, 2, bits(-.5f)}, 1}});
    f.expect(d, {1, 1, -2, -12});
    f.expect(x, {-1, 1.5f});
    f.send({{Op::add, {y, x, y, 2}, 1}});
    f.expect(y, {-2, 5.5f});
    f.floats(x, {-1, 0, 1, -1000, 1000});
    f.send({{Op::silu, {x, x, 5}, 1}});
    f.expect(x, {-.26894142f, 0, .73105858f, 0, 1000});
    EQ(cycles({Op::silu, {x, x, 5}, 1}, {}), 252u);
    EQ(cycles({Op::add, {d, x, y, 2}, 1}, {}), 70u);
    f.send({{Op::add, {x + 4, x, y, 2}, 1}}, Status::hazard);
    f.send({{Op::scale, {x, x, 2, bits(inf)}, 1}}, Status::shape);
    f.send({{Op::mul, {x, x, y, 1}, 3}}, Status::format);
    f.send({{Op::mul, {x, x, y, 0}, 1}}, Status::shape);
    f.send({{Op::mul, {x, x, y, UINT32_MAX}, 1}}, Status::range);
    f.send({{Op::mul, {x, x + 1, y, 1}, 1}}, Status::align);
    f.send({{Op::mul, {d, x, y, 1, 1}, 1}}, Status::format);
    f.send({{Op::scale, {x, x, 2, bits(1)}, 1, 1}}, Status::format);

    CHECK(f.mem.write({x, 4}, i32_bytes(-3)));
    CHECK(f.mem.write({y, 4}, i32_bytes(5)));
    f.send({{Op::add, {x, x, y, 1}, 3}});
    EQ(read_i32(f.mem.observe({x, 4}), 0), 2);
    CHECK(f.mem.write({y, 4}, i32_bytes(INT32_MAX)));
    f.send({{Op::add, {x, x, y, 1}, 3}}, Status::numeric);
    CHECK(!f.mem.readable({x, 4}));
    EQ(f.mcu.state(), State::fault);
    KernelFixture bad;
    bad.floats(x, {1, inf});
    auto err = bad.send({{Op::scale, {d, x, 2, bits(0)}, 1}}, Status::numeric);
    EQ(err.reply->detail, 1u);
    CHECK(!bad.mem.readable({d, 4}));
}

void norm() {
    KernelFixture f;
    f.floats(x, {3, 4, 0, 0});
    f.floats(y, {1, 1});
    const Instruction rms{Op::rmsnorm, {x, x, y, 2, 2, bits(1)}, 1};
    f.send({rms});
    f.expect(x, {.81649658f, 1.08866211f, 0, 0});
    EQ(cycles(rms, {}), 52u + 68u);
    f.send({{Op::rmsnorm, {x, x, y, 2, 2, bits(-1)}, 1}}, Status::shape);
    f.send({{Op::rmsnorm, {y, x, y, 2, 2, bits(1)}, 1}}, Status::hazard);
    f.send({{Op::rmsnorm, {x, x, y, UINT32_MAX, UINT32_MAX, bits(1)}, 1}}, Status::range);

    f.floats(x, {1, 2, 3, 4, 9, 8});
    f.floats(y, {0, 1, 0, 1});
    f.send({{Op::rope, {d, x, y, 1, 6, 4}, 1},
            {Op::rope, {x, x, y, 1, 6, 4}, 1, 4}});
    f.expect(d, {-3, -4, 1, 2, 9, 8});
    f.expect(x, {-2, 1, -4, 3, 9, 8});
    f.floats(y, {1, 0, 1, 0});
    f.send({{Op::rope, {x, x, y, 1, 6, 4}, 1}});
    f.expect(x, {-2, 1, -4, 3, 9, 8});
    for (auto r : {0u, 3u, 8u})
        f.send({{Op::rope, {d, x, y, 1, 6, r}, 1}}, Status::shape);
    f.send({{Op::rope, {y, x, y, 1, 6, 4}, 1}}, Status::hazard);

    // Neither preflight nor execution may read the uninitialized mask.
    for (bool numeric : {true, false}) {
        KernelFixture g(numeric);
        g.floats(x, {1000, 1000});
        g.floats(x + 12, {0, 0});
        const Instruction soft{Op::softmax, {x, x, 2, 3, 2}, 1};
        g.send({{Op::softmax, {d, x, 2, 3, 3}, 1}}, Status::hazard);
        g.send({{Op::softmax, {d, x, 2, 3, 4}, 1}}, Status::shape);
        g.send({soft, {Op::softmax, {d, y, 1, 3, 0}, 1}});
        CHECK(g.mem.readable({x, 24}));
        CHECK(g.mem.readable({d, 12}));
        if (numeric) {
            g.expect(x, {.5f, .5f, 0, .5f, .5f, 0});
            g.expect(d, {0, 0, 0});
        }
        g.send({{Op::softmax, {d, x, 1, 3, 1}, 1}});
        if (numeric) g.expect(d, {1, 0, 0});
        EQ(cycles(soft, {}), 218u);
        Kernel k;
        CHECK(kernel_layout(soft, k));
        EQ(k.bytes[1], 32u);
        EQ(k.bytes[0], 56u);
    }
}

void quantize() {
    const Instruction dynamic{Op::quantize, {d+1, x, s, 2, 4}, 2};
    const Instruction fixed{Op::quantize, {d, x, s, 1, 6}, 2, 2};
    for (bool numeric : {true, false}) {
        KernelFixture f(numeric);
        f.floats(x, {-127, 0, 63, 127, 0, 0, 0, 0});
        f.send({fixed}, Status::hazard);
        f.send({dynamic, {Op::dequantize, {y, d+1, s, 2, 4}, 2}});
        if (numeric) {
            f.expect(s, {1, 1});
            f.expect(y, {-127, 0, 63, 127, 0, 0, 0, 0});
        }
        f.floats(x, {-200, -2.5f, -1.5f, .5f, 1.5f, 200});
        f.send({fixed});
        if (numeric) {
            f.expect(s, {1});
            const Bytes expected{129, 254, 254, 0, 2, 127};
            auto codes = f.mem.observe({d, 6});
            CHECK(std::equal(codes.begin(), codes.end(), expected.begin(), expected.end()));
        }
        f.send({{Op::quantize, {x, x, s, 1, 2}, 2}}, Status::hazard);
        f.send({{Op::quantize, {d, x, x, 1, 2}, 2, 2}}, Status::hazard);
        f.send({{Op::quantize, {d, x, d, 1, 2}, 2}}, Status::hazard);
        CHECK(f.mem.write({x, 4}, Bytes{0x79, 0x0f, 0x32, 0x05}));
        f.send({{Op::unpack4, {d, x, 2, 3}, 4}});
        if (numeric) {
            const Bytes expected{249, 7, 255, 2, 3, 5};
            auto codes = f.mem.observe({d, 6});
            CHECK(std::equal(codes.begin(), codes.end(), expected.begin(), expected.end()));
        }
    }
    KernelFixture small;
    small.floats(s, {std::numeric_limits<float>::denorm_min()});
    small.floats(x, {127, -12, 1, -1, 0, 0});
    small.send({fixed});
    EQ(small.mem.observe({d, 6})[0], 127u);
    EQ(small.mem.observe({d, 6})[1], 129u);
    small.floats(x, {std::numeric_limits<float>::denorm_min(), 0, 0, 0, 0, 0, 0, 0});
    small.send({dynamic}, Status::numeric);
    CHECK(!small.mem.readable({s, 4}));
    CHECK(!small.mem.readable({d + 1, 1}));
    for (auto scale : {0.0f, -1.0f, inf}) {
        KernelFixture f;
        f.floats(s, {scale});
        f.floats(x, {0, 0, 0, 0, 0, 0});
        f.send({fixed}, Status::numeric);
        CHECK(f.mem.readable({s, 4}));
    }
    for (auto invalid : {Bytes{0x79, 0x1f}, Bytes{0x78, 0x0f}}) {
        KernelFixture f;
        CHECK(f.mem.write({x, 2}, invalid));
        f.send({{Op::unpack4, {d, x, 1, 3}, 4}}, Status::numeric);
        CHECK(!f.mem.readable({d, 1}));
    }
    // Multiple rows and a three-element tail after a full interpreter block.
    KernelFixture wide;
    Bytes packed(3 * 34), decoded(3 * 67);
    for (unsigned row = 0; row < 3; ++row) for (unsigned j = 0; j < 67; ++j) {
        const auto code = static_cast<std::uint8_t>(int((7 * row + j) % 15) - 7);
        decoded[row * 67 + j] = code;
        packed[row * 34 + j / 2] |= (code & 15) << (4 * (j % 2));
    }
    CHECK(wide.mem.write({x, 102}, packed));
    wide.send({{Op::unpack4, {d, x, 3, 67}, 4}});
    const auto bytes = wide.mem.observe({d, 201});
    CHECK(std::equal(bytes.begin(), bytes.end(), decoded.begin(), decoded.end()));
    packed[100] = static_cast<std::uint8_t>((packed[100] & 15) | 0x80);
    CHECK(wide.mem.write({x, 102}, packed));
    auto failed = wide.send({{Op::unpack4, {d, x, 3, 67}, 4}}, Status::numeric);
    EQ(failed.reply->detail, 199u);
    CHECK(!wide.mem.readable({d, 1}));
    CHECK(!wide.mem.readable({d + 200, 1}));
}
} // namespace test
