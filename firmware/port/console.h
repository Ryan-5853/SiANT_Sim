#ifndef SIANT_COMPUTE_CONSOLE_H
#define SIANT_COMPUTE_CONSOLE_H

#include "port_hal.h"

/* Foreground step for a successfully bound runtime and initialized board.h.
 * The caller owns the command link, invokes this even during silence and
 * supplies the same monotonic millisecond clock as its DMA deadlines. */
enum fw_console_step { FW_CONSOLE_IDLE, FW_CONSOLE_BYTE, FW_CONSOLE_REPLY };

enum fw_console_step fw_console_poll(struct fw_hal *node);
#endif
