#include "board.h"
#include "stream.h"

#define REGION(name) __attribute__((section(name), aligned(32)))
static uint8_t axi[AXI_BYTES] REGION(".axi_pool");
static uint8_t dtcm[DTCM_BYTES] REGION(".dtcm_pool");
static uint8_t aximap[AXI_BYTES / 8] REGION(".valid");
static uint8_t dtcmmap[DTCM_BYTES / 8] REGION(".valid");
#ifdef SIANT_RAM_SELFTEST
/* The boot-only compute engine is cleared before the command-only service. */
static struct fw_hal bootstrap;
#define endpoint bootstrap.node.ep
#define stream bootstrap.rx
#else
static struct fw_endpoint endpoint;
static struct fw_stream stream;
#endif
static uint8_t reply[FW_REPLY_BYTES];
static volatile uint32_t data_check = 0x5aa55aa5u;

volatile struct diagnostic siant_diagnostic REGION(".diagnostic");
const char siant_identity[] __attribute__((section(".identity"), used)) = BUILD_ID;

int main(void)
{
    siant_diagnostic.magic = 0x5349414eu;
    siant_diagnostic.node_id = NODE_ID;
    siant_diagnostic.stage = 1;
    for (unsigned i = 0; i < sizeof siant_identity; ++i)
        siant_diagnostic.build_id[i] = siant_identity[i];
    if (data_check != 0x5aa55aa5u ||
        fw_crc32((const uint8_t *)"123456789", 9) != 0xcbf43926u)
        board_fatal(14);
    siant_diagnostic.self_test = 1; /* initialized data and CRC */
#ifdef SIANT_RAM_SELFTEST
    enum fw_ram_error failure = fw_ram_selftest(&bootstrap, NODE_ID,
        (struct fw_pool){axi, aximap, sizeof axi}, (struct fw_pool){dtcm, dtcmmap, sizeof dtcm},
        &siant_diagnostic.ram);
    if (failure != FW_RAM_OK)
        board_fatal(0x20000u | (uint32_t)failure);
    siant_diagnostic.self_test = 3; /* RAM loop and readback also completed */
#endif
    fw_init(&endpoint, NODE_ID, (struct fw_pool){axi, aximap, sizeof axi},
            (struct fw_pool){dtcm, dtcmmap, sizeof dtcm});
    board_init();
    siant_diagnostic.stage = 3;
    for (;;) {
        if (io_fault)
            board_fatal(io_fault);
        uint8_t byte;
        if (board_receive(&byte))
            fw_stream_push(&stream, byte, milliseconds);
        while (fw_stream_take(&stream, &endpoint, milliseconds, FRAME_TIMEOUT_MS, reply)) {
            siant_diagnostic.executions = endpoint.executions;
            if (io_fault)
                board_fatal(io_fault);
            board_send(reply);
        }
        siant_diagnostic.link_errors = endpoint.link_errors;
    }
}
