#ifndef SIANT_RAM_LOOP_H
#define SIANT_RAM_LOOP_H
#include "port_hal.h"

enum fw_ram_error {
    FW_RAM_OK, FW_RAM_POOL, FW_RAM_BIND, FW_RAM_RESET, FW_RAM_GEMV, FW_RAM_REPLAY,
    FW_RAM_TAIL, FW_RAM_STORE, FW_RAM_READBACK, FW_RAM_COPY
};

struct fw_ram_evidence {
    uint32_t error, received, transmitted, segments, commits, replayed;
    uint32_t result_bits[2];
};

/* For a cold-start check only, before any receiver or external data channel
 * is enabled. Workspace and both validity maps are cleared after the test.
 * The two result words survive in the caller's diagnostic area. */
enum fw_ram_error fw_ram_selftest(struct fw_hal *workspace, uint8_t node_id, struct fw_pool axi,
                                  struct fw_pool dtcm, volatile struct fw_ram_evidence *evidence);
#endif
