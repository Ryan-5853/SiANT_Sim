#include "check.hpp"
#include "siant/memory.hpp"

#include <algorithm>
#include <random>

namespace test {
using namespace siant;
namespace {
// The reference checks one byte at a time. Future writes affect preflight
// only. They must not publish data, affect counters or bypass DMA ownership.
void validity_map(bool numeric) {
    constexpr std::uint32_t size = 257;
    Memory m({}, numeric);
    CHECK(m.allocate({axi, size}));
    CHECK(m.allocate({axi + size, 1}));
    Bytes valid(size), payload(size);
    auto apply = [&](std::uint32_t first, std::uint32_t n, int byte) {
        const Region r{axi + first, n};
        if (byte < 0) m.invalidate(r);
        else {
            CHECK(m.fill(r, static_cast<std::uint8_t>(byte)));
            std::fill_n(payload.begin() + first, n, static_cast<std::uint8_t>(byte));
        }
        std::fill_n(valid.begin() + first, n, byte >= 0);
        EQ(m.valid_bytes(), static_cast<std::size_t>(std::count(valid.begin(), valid.end(), 1)));
    };
    auto verify = [&](Region r, std::span<const Region> pending) {
        const auto before = m.valid_bytes();
        const auto result = m.readable(r, pending);
        EQ(m.valid_bytes(), before);
        for (std::uint32_t j = 0; j < r.size; ++j) {
            const auto addr = r.address + j;
            if (valid[addr - axi]) continue;
            if (std::any_of(pending.begin(), pending.end(), [addr](Region w) {
                    return w.address <= addr && std::uint64_t{w.address} + w.size > addr;
                })) continue;
            EQ(result.status, Status::hazard);
            EQ(result.detail, addr);
            return;
        }
        CHECK(result);
        if (pending.empty()) {
            const auto data = m.observe(r);
            EQ(data.size(), numeric ? r.size : 0u);
            CHECK(std::equal(data.begin(), data.end(), payload.begin() + (r.address - axi)));
        }
    };

    constexpr Region all{axi, size};
    const std::array<Region, 6> writes{{
        {axi + 16, 16}, {axi + 8, 16}, {axi, 8}, // reverse order, overlap and adjacency
        {axi + 64, 0}, {axi + 64, 192}, {axi + 256, UINT32_MAX}}};
    verify(all, writes); // first gap at 32
    apply(32, 32, 1);
    verify(all, writes);
    verify({axi + 5, 63}, writes);
    verify(all, std::span(writes).first(5)); // only the final byte is missing
    verify(all, {});
    EQ(m.readable({axi, 0}, writes).status, Status::range);
    EQ(m.readable({axi, size + 1}, writes).status, Status::range);
    EQ(m.readable({axi + size, 1}).status, Status::hazard);
    CHECK(m.lock({axi, 32}));
    EQ(m.readable(all, writes).status, Status::hazard);
    m.unlock({axi, 32});

    apply(0, size, 17);
    apply(0, size, 31);
    verify(all, {});
    CHECK(m.write(all, Bytes(size, 99)));
    std::fill(payload.begin(), payload.end(), 99);
    verify(all, {});
    apply(1, 255, -1);
    apply(1, 255, -1);
    verify(all, {});
    verify({axi + 256, 1}, {});

    std::mt19937 random(0x51a7u);
    auto subrange = [&] {
        const auto first = static_cast<std::uint32_t>(random() % size);
        return Region{axi + first, 1u + static_cast<std::uint32_t>(random() % (size - first))};
    };
    for (unsigned i = 0; i < 4096; ++i) {
        if (i % 257 == 0) {
            m.reset();
            std::fill(valid.begin(), valid.end(), 0);
            EQ(m.valid_bytes(), 0u);
            verify(all, {});
        }
        const auto change = subrange();
        apply(change.address - axi, change.size, random() % 3 ? static_cast<int>(i % 256) : -1);
        std::array<Region, 8> pending{};
        std::generate(pending.begin(), pending.end(), subrange);
        verify(subrange(), std::span(pending).first(random() % 9));
        verify(subrange(), {});
    }
}
} // namespace

void memory() {
    validity_map(false);
    validity_map(true);
    Memory m;
    for (auto last : {0x0103ffffu, 0x02017fffu}) {
        EQ(m.readable({last, 1}).status, Status::range);
        CHECK(m.allocate({last, 1}));
        EQ(m.readable({last, 1}).status, Status::hazard);
        CHECK(m.fill({last, 1}, 0xff));
        EQ(m.fill({last, 2}, 0xee).status, Status::range);
        EQ(m.fill({last, UINT32_MAX}, 1).status, Status::range);
        EQ(hex(m.observe({last, 1})), "ff");
    }
    for (auto addr : {0u, 0x03000000u, UINT32_MAX})
        EQ(m.allocate({addr, 1}).status, Status::range);
    EQ(m.allocate({axi, UINT32_MAX}).status, Status::range);
    CHECK(m.allocate({axi, 8}));
    CHECK(m.allocate({axi + 8, 8}));
    EQ(m.allocate({axi + 7, 2}).status, Status::hazard);
    EQ(m.allocate({axi + 14, 4}).status, Status::hazard);
    EQ(m.fill({axi, 9}, 1).status, Status::range);
    CHECK(m.fill({axi, 5}, 1));
    EQ(m.readable({axi, 8}).detail, axi + 5);
    EQ(m.valid_bytes(), 7u);
    m.reset();
    EQ(m.valid_bytes(), 0u);
    EQ(m.readable({axi, 5}).status, Status::hazard);
}

void isolation() {
    Memory one, two;
    for (auto* m : {&one, &two}) {
        CHECK(m->allocate({axi, 16}));
        CHECK(m->allocate({dtcm, 8}));
    }
    CHECK(one.fill({axi, 8}, 0x12));
    CHECK(two.fill({axi, 8}, 0xab));
    CHECK(one.copy(dtcm, {axi, 8}));
    CHECK(two.copy(dtcm, {axi, 8}));
    EQ(hex(one.observe({dtcm, 8})), "1212121212121212");
    EQ(hex(two.observe({dtcm, 8})), "abababababababab");
    EQ(one.copy(axi + 1, {axi, 8}).status, Status::hazard);
    EQ(one.copy(axi, {axi, 1}).status, Status::hazard);
    EQ(one.copy(dtcm, {axi + 1, 8}).detail, axi + 8);
    CHECK(one.copy(axi + 8, {dtcm, 8}));
    EQ(hex(one.observe({axi + 8, 8})), "1212121212121212");
    EQ(two.readable({axi + 8, 8}).status, Status::hazard);
}
} // namespace test
