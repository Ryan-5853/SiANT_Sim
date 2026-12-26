/* Host-only exercise of the trusted portable parser. Does not run the Arm image. */
#include "command.h"
#include "config.h"
#include <stdio.h>
#include <string.h>

static _Alignas(32) uint8_t axi[AXI_BYTES], dtcm[DTCM_BYTES];
static uint8_t axi_valid[AXI_BYTES / 8], dtcm_valid[DTCM_BYTES / 8];

int main(void)
{
    struct fw_endpoint ep;
    fw_init(&ep, NODE_ID, (struct fw_pool){axi, axi_valid, AXI_BYTES},
            (struct fw_pool){dtcm, dtcm_valid, DTCM_BYTES});
    /* IDLE probe, RESET, FILL, COPY, retry, damaged frame, retry, READY probe. */
    for (unsigned i = 0; i < 8; ++i) {
        uint8_t frame[52], reply[FW_REPLY_BYTES];
        if (fread(frame, 1, sizeof frame, stdin) != sizeof frame)
            return 1;
        size_t n = fw_request(&ep, frame, sizeof frame, reply);
        if (!n)
            putchar('-');
        for (size_t j = 0; j < n; ++j)
            printf("%02x", reply[j]);
        printf(" %lu\n", (unsigned long)ep.executions);
    }
    for (unsigned j = 0; j < 32; ++j)
        if (axi[j] != 0xa5 || dtcm[j] != 0xa5 || axi_valid[j / 8] != 0xff || dtcm_valid[j / 8] != 0xff)
            return 2;
    return ep.state != FW_READY || ep.epoch != 1 || ep.next_seq != 3 || ep.executions != 2;
}
