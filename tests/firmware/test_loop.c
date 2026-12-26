#include "ram_loop.h"
#include <stdio.h>
#include <string.h>

static struct fw_hal board;
static _Alignas(32) uint8_t axi[128], dtcm[64];
static uint8_t am[16], dm[8];

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "%d: %s\n", __LINE__, #expr); return 1; } } while (0)

int main(void)
{
    struct fw_ram_evidence e;
    struct fw_pool a = {axi, am, sizeof axi}, d = {dtcm, dm, sizeof dtcm};
    for (unsigned id = 0; id < 32; ++id) {
        memset(axi, 0x7f, sizeof axi);
        memset(dtcm, 0x7f, sizeof dtcm);
        memset(am, 0xff, sizeof am);
        memset(dm, 0xff, sizeof dm);
        CHECK(fw_ram_selftest(&board, (uint8_t)id, a, d, &e) == FW_RAM_OK);
        CHECK(!e.error && e.received == 36 && e.transmitted == 8 && e.segments == 8);
        CHECK(e.replayed && e.commits == 3 && e.result_bits[0] == 0x41100000 && e.result_bits[1] == 0x41200000);
        for (unsigned i = 0; i < sizeof board; ++i)
            CHECK(!((uint8_t *)&board)[i]);
        for (unsigned i = 0; i < sizeof axi; ++i)
            CHECK(axi[i] == (i < 96 ? 0 : 0x7f));
        for (unsigned i = 0; i < sizeof dtcm; ++i)
            CHECK(dtcm[i] == (i < 32 ? 0 : 0x7f));
        for (unsigned i = 0; i < sizeof am; ++i)
            CHECK(!am[i]);
        for (unsigned i = 0; i < sizeof dm; ++i)
            CHECK(!dm[i]);
    }
    a.bytes = 64;
    CHECK(fw_ram_selftest(&board, 0, a, d, &e) == FW_RAM_POOL && e.error == FW_RAM_POOL);
    a.bytes = 96;
    CHECK(fw_ram_selftest(&board, 32, a, d, &e) == FW_RAM_BIND && e.error == FW_RAM_BIND);
    CHECK(fw_ram_selftest(&board, 0, a, d, &e) == FW_RAM_OK);
    d.data = axi;
    CHECK(fw_ram_selftest(&board, 0, a, d, &e) == FW_RAM_BIND);
    return 0;
}
