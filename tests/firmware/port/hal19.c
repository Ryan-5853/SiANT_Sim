/* Only called by the isolated test model after the genuine generated main
 * has reached its success loop. No vectors, clock startup or real grants. */
#ifndef SIANT_TEST_HAL19
#error "exclusive to the HAL19 CPU test"
#endif
#include "main.h"
#include "board.h"
#include "console.h"
#include "ospi.h"

extern OSPI_HandleTypeDef hospi1;
extern MDMA_HandleTypeDef hmdma_octospi1_fifo_th;
extern UART_HandleTypeDef huart3;
volatile struct diagnostic siant_diagnostic;
static struct fw_hal node;
static struct fw_ospi port;

uint8_t lab_axi[262144] __attribute__((section(".axi_pool"), aligned(32)));
static uint8_t dtcm[98304] __attribute__((section(".dtcm_pool"), aligned(32)));
static uint8_t aximap[sizeof lab_axi / 8] __attribute__((section(".valid")));
static uint8_t dtcmmap[sizeof dtcm / 8] __attribute__((section(".valid")));
uint32_t lab_state[20], linear_config[16];
volatile uint32_t lab_args[9], lab_status;

__attribute__((noinline)) uint32_t lab_clock(void *context)
{
    (void)context;
    return HAL_GetTick();
}

__attribute__((noinline)) void lab_isolate(void *context)
{
    (void)context;
    board_fatal(0x519);
}

/* Test-only callback. Without the isolated CPU hook every check fails,
 * including the initial read-only probe. There is no physical interface. */
__attribute__((noinline)) uint32_t lab_decide(void) { return lab_status; }

static enum fw_io_status ticket(unsigned action, const struct fw_transfer *t, int commit)
{
    lab_args[0] = action;
    lab_args[1] = commit;
    lab_args[2] = t->epoch;
    lab_args[3] = t->seq;
    lab_args[4] = t->window;
    lab_args[5] = t->generation;
    lab_args[6] = t->bytes;
    lab_args[7] = t->node;
    lab_args[8] = t->load;
    lab_status = FW_IO_FAILED;
    return (enum fw_io_status)lab_decide();
}

static enum fw_io_status probe(void *context, const struct fw_transfer *t)
{
    (void)context;
    return ticket(0, t, 0);
}

static enum fw_io_status acquire(void *context, const struct fw_transfer *t)
{
    (void)context;
    enum fw_io_status status = ticket(1, t, 0);
    if (status == FW_IO_OK)
        ++lab_state[0];
    return status;
}

static enum fw_io_status release(void *context, const struct fw_transfer *t, int commit)
{
    (void)context;
    enum fw_io_status status = ticket(2, t, commit);
    ++lab_state[commit && status == FW_IO_OK ? 1 : 2];
    return status;
}

void HAL_OSPI_RxCpltCallback(OSPI_HandleTypeDef *o) { if (o == &hospi1) ++lab_state[3]; }
void HAL_OSPI_TxCpltCallback(OSPI_HandleTypeDef *o) { if (o == &hospi1) ++lab_state[4]; }
void HAL_OSPI_ErrorCallback(OSPI_HandleTypeDef *o) { if (o == &hospi1) ++lab_state[5]; }
void HAL_OSPI_AbortCpltCallback(OSPI_HandleTypeDef *o) { if (o == &hospi1) ++lab_state[6]; }

uint32_t hal_prepare(void)
{
    /* Reuse the live CubeMX handles. Never reprogram their initialization. */
    uint32_t hclk = HAL_RCC_GetHCLKFreq();
    if (__HAL_RCC_GET_OSPI_SOURCE() != RCC_OSPICLKSOURCE_D1HCLK || hclk != 260000000u ||
        hospi1.Instance != OCTOSPI1 || hospi1.hmdma != &hmdma_octospi1_fifo_th ||
        hmdma_octospi1_fifo_th.Instance != MDMA_Channel0 || hmdma_octospi1_fifo_th.Parent != &hospi1 ||
        hospi1.Init.DeviceSize != 19 || hospi1.Init.ClockPrescaler != 4 || huart3.Instance != USART3)
        return 100;

    struct fw_hal_config cfg = {
        .node_id = 0, .axi = {lab_axi, aximap, sizeof lab_axi}, .dtcm = {dtcm, dtcmmap, sizeof dtcm},
        .axi_map_bytes = sizeof aximap, .dtcm_map_bytes = sizeof dtcmmap,
        .windows = 8, .window_bytes = 65536, .segment_bytes = 4096, .cache_mode = FW_MEMORY_UNCACHED,
        .dma_timeout_ms = 50, .frame_timeout_ms = FRAME_TIMEOUT_MS
    };
    struct fw_ospi_link link = {
        .device = &hospi1, .peer = {NULL, probe, acquire, release, lab_clock, lab_isolate},
        /* Synthetic words used only by the isolated MDMA model. */
        .read = {0x5aa5, 16, 24, 8, 8, 8, 7}, .write = {0xa55a, 16, 24, 8, 8, 8, 0},
        .flash_id = HAL_OSPI_FLASH_ID_1, .kernel_hz = hclk, .peer_max_hz = 65000000,
        .windows = 8, .window_bytes = 65536, .segment_limit = 65536,
        .axi_region_bytes = 327680, .poll_limit = 128
    };
    for (unsigned i = 0; i < link.windows; ++i)
        link.window_base[i] = i << 16;
    enum fw_ospi_status status = fw_ospi_bind(&port, &node, &cfg, &link);
    if (status != FW_OSPI_BOUND)
        return status;

    linear_config[0] = port.link.device->Init.DeviceSize;
    linear_config[1] = port.link.device->Init.ClockPrescaler;
    linear_config[2] = port.link.kernel_hz;
    linear_config[3] = port.link.peer_max_hz;
    linear_config[4] = port.link.read.address_bits;
    linear_config[5] = port.link.write.address_bits;
    linear_config[6] = port.link.windows;
    linear_config[7] = port.link.window_bytes;
    for (unsigned i = 0; i < 8; ++i)
        linear_config[8+i] = port.link.window_base[i];
    board_init();
    return status;
}

_Noreturn void hal_service(void)
{
    siant_diagnostic.magic = 0x5349414e;
    siant_diagnostic.stage = 3;
    for (;;) {
        if (fw_console_poll(&node) == FW_CONSOLE_BYTE)
            continue;
        /* Same quiescence observations as ArmCluster, after HAL UART TC. */
        lab_state[7] = port.mdma_done;
        lab_state[8] = port.port_done;
        lab_state[9] = port.faults;
        lab_state[10] = node.node.ep.state;
        lab_state[11] = node.node.ep.executions;
        lab_state[12] = port.isolations;
        lab_state[13] = port.active;
        lab_state[14] = port.lease != NULL;
        lab_state[15] = node.lease != NULL;
        lab_state[16] = aximap[0] | ((uint32_t)aximap[1] << 8);
        lab_state[17] = HAL_OSPI_GetError(&hospi1);
        lab_state[18] = HAL_MDMA_GetError(&hmdma_octospi1_fifo_th);
        lab_state[19] = node.rx.used;
        for (unsigned k = 0; k < FW_QUERY_SLOTS; ++k)
            lab_state[19] += node.node.queries[k].state != 0;
    }
}
