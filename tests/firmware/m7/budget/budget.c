/* Link-only reservation test. No executable reset vector, board driver, DDR,
 * testing windows or semihosting. Use only public SDK headers and the native
 * board's generated resource constants, not the library implementation. */
#include "port_hal.h"
#include "board.h"

#define REGION(name) __attribute__((section(name), aligned(32), used))
uint8_t axi[AXI_BYTES] REGION(".axi_pool");
uint8_t dtcm[DTCM_BYTES] REGION(".dtcm_pool");
uint8_t aximap[AXI_BYTES / 8] REGION(".valid");
uint8_t dtcmmap[DTCM_BYTES / 8] REGION(".valid");
uint8_t rx[RX_BYTES] REGION(".dma_rx");
uint8_t tx[TX_BYTES] REGION(".dma_tx");
struct diagnostic diagnostic REGION(".diagnostic");

struct application {
    struct fw_hal runtime;
    uint8_t response[FW_REPLY_BYTES];
} application;

_Static_assert(FW_MAX_RECORDS == 16 && FW_EVENT_SLOTS == 8 && FW_QUERY_SLOTS == 16,
               "manifest capability mismatch");
