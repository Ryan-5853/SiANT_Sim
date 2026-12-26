#pragma once

#include "check.hpp"
#include "siant/dot.hpp"
#include "siant/runtime.hpp"

#include <bit>
#include <cmath>
#include <initializer_list>
#include <limits>

namespace test {
using namespace siant;

inline std::uint32_t bits(float v) { return std::bit_cast<std::uint32_t>(v); }

struct KernelFixture {
    Fabric fabric;
    Endpoint mcu;
    Runtime link;
    Memory& mem;
    explicit KernelFixture(bool numeric = true)
        : fabric({}, numeric), mcu(fabric.windows(), 0, {}, numeric),
          link(mcu, {}, {}), mem(mcu.memory()) {
        EQ(link.reset(1).status, Status::ok);
        CHECK(mem.allocate({axi, 4096}, 32));
        CHECK(mem.allocate({dtcm, 4096}, 4));
    }
    void floats(std::uint32_t address, std::initializer_list<float> numbers) {
        for (float value : numbers) {
            CHECK(mem.write({address, 4}, f32_bytes(value)));
            address += 4;
        }
    }
    void expect(std::uint32_t address, std::initializer_list<float> reference) {
        for (float value : reference) {
            auto bytes = mem.observe({address, 4});
            EQ(bytes.size(), 4u);
            auto got = read_f32(bytes, 0);
            CHECK(std::abs(got - value) <= 1e-5f + 1e-4f * std::abs(value));
            address += 4;
        }
    }
    Transaction send(std::initializer_list<Instruction> batch, Status expected = Status::ok) {
        auto tx = link.submit(std::span(batch.begin(), batch.size()));
        EQ(tx.status, expected);
        CHECK(tx.reply);
        return tx;
    }
};
} // namespace test
