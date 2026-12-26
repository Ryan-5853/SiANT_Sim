#include "check.hpp"
#include "siant/memory.hpp"

namespace test {
using namespace siant;
void memory() {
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
