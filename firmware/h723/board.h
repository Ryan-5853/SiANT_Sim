#ifndef SIANT_BOARD_H
#define SIANT_BOARD_H

#include <stdint.h>
#include "config.h"
#ifdef SIANT_RAM_SELFTEST
#include "ram_loop.h"
#endif

struct diagnostic {
    uint32_t magic, node_id, stage, fault, self_test, executions, link_errors;
    char build_id[65];
#ifdef SIANT_RAM_SELFTEST
    struct fw_ram_evidence ram;
#endif
};
#ifdef SIANT_RAM_SELFTEST
_Static_assert(offsetof(struct diagnostic, ram) == 96 && sizeof(struct diagnostic) == 128,
               "RAM diagnostic layout");
#endif

extern volatile struct diagnostic siant_diagnostic;
extern volatile uint32_t milliseconds;
extern volatile uint32_t io_fault;

_Noreturn void board_fatal(uint32_t reason);
void board_init(void);
int board_receive(uint8_t *byte);
void board_send(const uint8_t *bytes);

#endif
