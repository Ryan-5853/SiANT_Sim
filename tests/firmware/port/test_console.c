/* No UART, HAL, simulator, or model files required. */
#include "console.h"
#include "board.h"
#include "mock_fabric.h"
#include <setjmp.h>
#include <stdio.h>

volatile struct diagnostic siant_diagnostic;
volatile uint32_t io_fault, milliseconds;
static unsigned fault_at, received, delivered, reason;
static uint8_t input, replies[4][FW_REPLY_BYTES];
static int available;
static jmp_buf failure;

#define REQUIRE(condition) do { if (!(condition)) return __LINE__; } while (0)

_Noreturn void board_fatal(uint32_t value)
{
    reason = value;
    longjmp(failure, 1);
}

int board_receive(uint8_t *byte)
{
    ++received;
    if (fault_at == 2)
        io_fault = 2;
    if (!available)
        return 0;
    *byte = input;
    available = 0;
    return 1;
}

void board_send(const uint8_t *data)
{
    if (delivered < 4)
        memcpy(replies[delivered], data, FW_REPLY_BYTES);
    ++delivered;
    if (fault_at == 4)
        io_fault = 4;
}

static uint32_t ticking(void *context)
{
    if (fault_at == 3)
        io_fault = 3;
    return clock_ms(context);
}

static void put32(uint8_t *p, uint32_t x)
{
    for (unsigned j = 0; j < 4; ++j)
        p[j] = (uint8_t)(x >> (8 * j));
}

static void packet(uint8_t data[52], uint8_t seq, uint8_t op)
{
    memset(data, 0, 52);
    data[0] = 'S'; data[1] = 'A'; data[3] = data[4] = data[6] = data[8] = 1;
    data[12] = seq;
    data[16] = op;
    if (op == FILL) {
        put32(data + 20, 0x01000000);
        put32(data + 24, 4);
        put32(data + 28, 0xa5);
    }
    put32(data + 48, fw_crc32(data, 48));
}

static int run(void)
{
    uint8_t init[52], fill[52], answer[52];
    packet(init, 0, RESET);
    packet(fill, 1, FILL);
    REQUIRE(lab_init());
    REQUIRE(lab_frame(init, 52, answer) == 52);
    REQUIRE(lab_init());
    REQUIRE(fw_console_poll(&board) == FW_CONSOLE_IDLE);
    for (unsigned j = 0; j < 52; ++j) {
        available = 1;
        input = init[j];
        REQUIRE(fw_console_poll(&board) == (j == 51 ? FW_CONSOLE_REPLY : FW_CONSOLE_BYTE));
    }
    REQUIRE(delivered == 1 && !memcmp(answer, replies[0], 52));

    /* A truncated 16-record envelope hides two complete frames until timeout. */
    const uint8_t prefix[8] = {'S', 'A', 0, 1, 1, 0, 16, 0};
    bus.now = UINT32_MAX - 4;
    for (unsigned j = 0; j < 8; ++j)
        fw_stream_push(&board.rx, prefix[j], bus.now);
    for (unsigned k = 0; k < 2; ++k)
        for (unsigned j = 0; j < 52; ++j)
            fw_stream_push(&board.rx, fill[j], bus.now + 1);
    bus.now += 9;
    REQUIRE(fw_console_poll(&board) == FW_CONSOLE_IDLE);
    ++bus.now;
    REQUIRE(fw_console_poll(&board) == FW_CONSOLE_REPLY);
    REQUIRE(delivered == 3 && !memcmp(replies[1], replies[2], 52));
    REQUIRE(word(replies[1] + 16) == 0xffff0000u && !board.rx.used);
    REQUIRE(siant_diagnostic.link_errors == 1 && siant_diagnostic.executions == 1);
    REQUIRE(observe('L', 0x01000000, 4) == axi && word(axi) == 0xa5a5a5a5u);

    for (fault_at = 1; fault_at <= 4; ++fault_at) {
        REQUIRE(lab_init());
        io_fault = fault_at == 1;
        board.config.ops.clock_ms = ticking;
        received = delivered = reason = 0;
        available = fault_at == 2;
        if (fault_at == 4)
            for (unsigned j = 0; j < 52; ++j)
                fw_stream_push(&board.rx, init[j], 0);
        if (!setjmp(failure)) {
            (void)fw_console_poll(&board);
            return __LINE__;
        }
        REQUIRE(reason == fault_at && received == (fault_at != 1));
        REQUIRE(delivered == (fault_at == 4) && !board.rx.used);
    }
    return 0;
}

int main(void)
{
    int line = run();
    if (line)
        fprintf(stderr, "console check failed at line %d\n", line);
    return line != 0;
}
