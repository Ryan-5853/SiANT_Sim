/* Optional command connector for data/inference builds. Keep the command-only
 * image and the portable SDK independent of this board-specific entry. */
#include "console.h"
#include "board.h"

static void check_link(void)
{
    uint32_t reason = io_fault;
    if (reason)
        board_fatal(reason);
}

enum fw_console_step fw_console_poll(struct fw_hal *h)
{
    uint8_t byte, reply[FW_REPLY_BYTES];
    enum fw_console_step step = FW_CONSOLE_IDLE;
    check_link();
    int received = board_receive(&byte);
    check_link();
    if (received) {
        const struct fw_hal_ops *ops = &h->config.ops;
        fw_stream_push(&h->rx, byte, ops->clock_ms(ops->context));
        step = FW_CONSOLE_BYTE;
    }
    /* A discarded prefix may uncover multiple complete frames. Never read
     * another byte while a complete frame remains in the bounded parser. */
    for (;;) {
        check_link();
        size_t n = fw_hal_take(h, reply);
        siant_diagnostic.executions = h->node.ep.executions;
        siant_diagnostic.link_errors = h->node.ep.link_errors;
        check_link();
        if (!n)
            return step;
        board_send(reply);
        step = FW_CONSOLE_REPLY;
    }
}
