#include "check.hpp"
#include "siant/dot.hpp"
#include "siant/runtime.hpp"

#include <limits>

namespace test {
using namespace siant;

void quantized() {
    Memory m;
    CHECK(m.allocate({axi, 128}));
    CHECK(m.allocate({dtcm, 32}));
    // OPERATORS §8.1 uses a four-element prefix and one signed tail.
    CHECK(m.write({axi, 5}, Bytes{254, 3, 4, 251, 6}));
    CHECK(m.write({axi + 8, 5}, Bytes{7, 248, 9, 10, 245}));
    DotLayout dot;
    CHECK(dot_layout({Op::dot, {dtcm, axi, axi + 8, 4}, 2}, dot));
    CHECK(execute_dot(dot, m));
    EQ(read_i32(m.observe({dtcm, 4}), 0), -52);
    CHECK(dot_layout({Op::dot, {dtcm, axi + 4, axi + 12, 1}, 2, 1}, dot));
    CHECK(execute_dot(dot, m));
    EQ(read_i32(m.observe({dtcm, 4}), 0), -118);
    CHECK(m.write({dtcm, 4}, i32_bytes(INT32_MIN)));
    EQ(execute_dot(dot, m).status, Status::numeric);
    EQ(m.readable({dtcm, 4}).status, Status::hazard);
    CHECK(m.write({axi + 3, 1}, Bytes{0x80}));
    CHECK(dot_layout({Op::dot, {dtcm, axi, axi + 8, 5}, 2}, dot));
    auto bad = execute_dot(dot, m);
    EQ(bad.status, Status::numeric);
    EQ(bad.detail, 3u);
    EQ(dot_layout({Op::dot, {dtcm + 1, axi, axi + 8, 5}, 2}, dot).status, Status::align);
    EQ(cycles({Op::gemv, {dtcm, axi, axi + 65536, 16, 4096}, 2}, {}), 131124u);

    for (const auto dest : {dtcm, axi + 64}) {
        const std::array<int, 4> input{4, -8, 2, 6};
        for (unsigned i = 0; i < input.size(); ++i)
            CHECK(m.write({dtcm + 4 * i, 4}, i32_bytes(input[i])));
        CHECK(m.write({axi + 16, 4}, f32_bytes(0.5f)));
        CHECK(m.write({axi + 20, 4}, f32_bytes(0.25f)));
        CHECK(m.write({axi + 24, 4}, f32_bytes(2)));
        CHECK(m.write({axi + 28, 4}, f32_bytes(4)));
        DequantLayout d;
        const Instruction dequant{Op::dequantize, {dest, dtcm, axi + 16, 2, 2, axi + 24}, 3};
        CHECK(dequant_layout(dequant, d));
        CHECK(execute_dequant(d, m));
        const auto output = m.observe(d.dest);
        const std::array<float, 4> expected{4, -4, 4, 6};
        for (unsigned i = 0; i < expected.size(); ++i) EQ(read_f32(output, i), expected[i]);
        d.dest.address = dtcm + 4;
        EQ(check_dequant(d, m).status, Status::hazard);
        d.dest.address = axi + 16;
        EQ(check_dequant(d, m).status, Status::hazard);
        d.dest.address = dest;
        CHECK(m.write({axi + 20, 4}, f32_bytes(0)));
        EQ(execute_dequant(d, m).status, Status::numeric);
        CHECK(m.observe(d.dest).empty());
    }
    DequantLayout d;
    EQ(dequant_layout({Op::dequantize, {axi, dtcm, axi, 1, 0, axi}, 3}, d).status, Status::shape);
    EQ(dequant_layout({Op::dequantize, {axi, dtcm, axi, 1, UINT32_MAX, axi}, 3}, d).status,
       Status::range);
    EQ(dequant_layout({Op::dequantize, {axi, dtcm, axi, 1, 4, axi + 1}, 3}, d).status,
       Status::align);
    EQ(dequant_layout({Op::dequantize, {axi, dtcm, axi, 1, 4, axi}, 1}, d).status, Status::format);
    m.reset();
    EQ(m.valid_bytes(), 0u);
}
} // namespace test
