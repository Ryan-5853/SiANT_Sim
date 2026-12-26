/* Test-only C fixture. No startup vector or physical peer defaults.
 * Each dummy command and aperture is local to the CPU model. */
#include "ospi.h"
#include <string.h>

#ifdef SIANT_TEST_UART
#include "console.h"
#include "board.h"
volatile struct diagnostic siant_diagnostic;
#else
#define FRAME_TIMEOUT_MS 10u
#endif

static OSPI_HandleTypeDef controller;
static MDMA_HandleTypeDef dma;
static struct fw_hal node;
static struct fw_ospi port;
uint32_t SystemCoreClock = 520000000;
uint32_t lab_ms, lab_state[20], lab_fault, lab_node, lab_external_windows;
volatile uint32_t lab_args[9], lab_status;
uint8_t lab_request[FW_REQUEST_BYTES], lab_reply[FW_REPLY_BYTES];
uint8_t lab_axi[262144] __attribute__((section(".axi"), aligned(32)));
_Alignas(32) uint8_t lab_dtcm[98304];
static uint8_t aximap[sizeof lab_axi / 8] __attribute__((section(".maps")));
static uint8_t dtcmmap[sizeof lab_dtcm / 8] __attribute__((section(".maps")));

#ifdef SIANT_TEST_UART
uint32_t HAL_GetTick(void) { return lab_ms + milliseconds; }
#else
uint32_t HAL_GetTick(void) { return lab_ms; }
#endif
__attribute__((noinline)) uint32_t lab_clock(void *context)
{
    (void)context;
#ifdef SIANT_TEST_UART
    return HAL_GetTick();
#else
    return *(volatile uint32_t *)&lab_ms;
#endif
}

/* The CPU model supplies an immediate return code at this breakpoint. The
 * initial failure value makes an absent external peer fail closed. */
__attribute__((noinline)) uint32_t lab_decide(void)
{
    return lab_status;
}

static enum fw_io_status external(uint32_t action, const struct fw_transfer *t, uint32_t commit)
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

struct grant {
    uint32_t epoch, generation, bytes, load, ready;
};
static struct grant grants[2];

void lab_ticket(uint32_t window, uint32_t generation, uint32_t n, uint32_t load)
{
    if (window < 2)
        grants[window] = (struct grant){node.node.ep.epoch, generation, n, load, 1};
}

static enum fw_io_status probe(void *context, const struct fw_transfer *t)
{
    (void)context;
    if (lab_external_windows)
        return external(0, t, 0);
    if (t->window > 1 || t->node != 0)
        return FW_IO_STALE;
    const struct grant *g = grants + t->window;
    return g->ready == 1 && g->epoch == t->epoch && g->generation == t->generation &&
           g->bytes == t->bytes && g->load == t->load ? FW_IO_OK : FW_IO_STALE;
}

static enum fw_io_status acquire(void *context, const struct fw_transfer *t)
{
    if (lab_external_windows) {
        enum fw_io_status s = external(1, t, 0);
        if (!s)
            ++lab_state[0];
        return s;
    }
    if (probe(context, t) != FW_IO_OK)
        return FW_IO_STALE;
    if (lab_fault == 1)
        return FW_IO_BUSY;
    grants[t->window].ready = 2;
    ++lab_state[0];
    return FW_IO_OK;
}

static enum fw_io_status release(void *context, const struct fw_transfer *t, int commit)
{
    (void)context;
    if (lab_external_windows) {
        enum fw_io_status s = external(2, t, commit);
        ++lab_state[commit && !s ? 1 : 2];
        return s;
    }
    if (grants[t->window].ready != 2)
        return FW_IO_FAILED;
    grants[t->window].ready = 0;
    if (!commit || lab_fault == 2) {
        ++lab_state[2];
        return commit ? FW_IO_FAILED : FW_IO_OK;
    }
    ++lab_state[1];
    return FW_IO_OK;
}

__attribute__((noinline)) void lab_isolate(void *context)
{
    (void)context;
    for (;;) { __DSB(); }
}

void HAL_OSPI_RxCpltCallback(OSPI_HandleTypeDef *o) { if (o == &controller) ++lab_state[3]; }
void HAL_OSPI_TxCpltCallback(OSPI_HandleTypeDef *o) { if (o == &controller) ++lab_state[4]; }
void HAL_OSPI_ErrorCallback(OSPI_HandleTypeDef *o) { if (o == &controller) ++lab_state[5]; }
void HAL_OSPI_AbortCpltCallback(OSPI_HandleTypeDef *o) { if (o == &controller) ++lab_state[6]; }

uint32_t lab_frame(uint32_t bytes)
{
    if (bytes > sizeof lab_request)
        return 0;
    size_t length = 0;
    for (uint32_t i = 0; i < bytes; ++i) {
        fw_stream_push(&node.rx, lab_request[i], lab_ms);
        length = fw_hal_take(&node, lab_reply);
        if (length)
            break;
    }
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
    lab_state[17] = HAL_OSPI_GetError(&controller);
    lab_state[18] = HAL_MDMA_GetError(&dma);
    lab_state[19] = node.rx.used;
    for (unsigned k = 0; k < FW_QUERY_SLOTS; ++k)
        lab_state[19] += node.node.queries[k].state != 0;
    return (uint32_t)length;
}

#ifdef SIANT_TEST_UART
/* No startup vectors. A harness invokes this after clocks, device and runtime
 * setup, only in a private synthetic MMIO model. */
_Noreturn void lab_service(void)
{
    siant_diagnostic.magic = 0x5349414e;
    siant_diagnostic.node_id = lab_node;
    siant_diagnostic.stage = 3;
    for (;;) {
        if (fw_console_poll(&node) != FW_CONSOLE_BYTE)
            (void)lab_frame(0); /* snapshot only, do not feed additional bytes */
    }
}
#endif

uint32_t lab_init(unsigned instance, unsigned inject, unsigned segment, unsigned cached)
{
#ifdef SIANT_TEST_UART
    board_init();
#endif
    controller.Instance = instance == 1 ? OCTOSPI1 : OCTOSPI2;
    controller.Init = (OSPI_InitTypeDef){
        .FifoThreshold = 1, .DualQuad = HAL_OSPI_DUALQUAD_DISABLE,
        .MemoryType = HAL_OSPI_MEMTYPE_MICRON, .DeviceSize = 24,
        .ChipSelectHighTime = 3, .FreeRunningClock = HAL_OSPI_FREERUNCLK_DISABLE,
        .ClockMode = HAL_OSPI_CLOCK_MODE_0, .WrapSize = HAL_OSPI_WRAP_NOT_SUPPORTED,
        .ClockPrescaler = 4, .SampleShifting = HAL_OSPI_SAMPLE_SHIFTING_NONE,
        .DelayHoldQuarterCycle = HAL_OSPI_DHQC_DISABLE,
        .DelayBlockBypass = HAL_OSPI_DELAY_BLOCK_BYPASSED,
    };
    dma.Instance = instance == 1 ? MDMA_Channel0 : MDMA_Channel15;
    dma.Init = (MDMA_InitTypeDef){
        .Request = instance == 1 ? MDMA_REQUEST_OCTOSPI1_FIFO_TH : MDMA_REQUEST_OCTOSPI2_FIFO_TH,
        .TransferTriggerMode = MDMA_BUFFER_TRANSFER, .Priority = MDMA_PRIORITY_HIGH,
        .Endianness = MDMA_LITTLE_ENDIANNESS_PRESERVE,
        .SourceInc = MDMA_SRC_INC_DISABLE, .DestinationInc = MDMA_DEST_INC_BYTE,
        .SourceDataSize = MDMA_SRC_DATASIZE_BYTE, .DestDataSize = MDMA_DEST_DATASIZE_BYTE,
        .DataAlignment = MDMA_DATAALIGN_RIGHT,
        .SourceBurst = MDMA_SOURCE_BURST_SINGLE, .DestBurst = MDMA_DEST_BURST_SINGLE,
        .BufferTransferLength = 1,
    };
    if (HAL_OSPI_Init(&controller) != HAL_OK || HAL_MDMA_Init(&dma) != HAL_OK)
        return 100;
    __HAL_LINKDMA(&controller, hmdma, dma);
    struct fw_hal_config config = {
        .node_id = lab_node, .axi = {lab_axi, aximap, sizeof lab_axi}, .dtcm = {lab_dtcm, dtcmmap, sizeof lab_dtcm},
        .axi_map_bytes = sizeof aximap, .dtcm_map_bytes = sizeof dtcmmap,
        .windows = lab_external_windows ? lab_external_windows : 2, .window_bytes = 65536, .segment_bytes = segment,
        .dma_timeout_ms = 50, .frame_timeout_ms = FRAME_TIMEOUT_MS,
        .cache_mode = cached ? FW_MEMORY_WRITE_BACK : FW_MEMORY_UNCACHED
    };
    struct fw_ospi_link link = {
        .device = &controller,
        .peer = {NULL, probe, acquire, release, lab_clock, lab_isolate},
        .read = {0x5aa5, 16, 24, 8, 8, 8, 7}, .write = {0xa55a, 16, 24, 8, 8, 8, 0},
        .flash_id = HAL_OSPI_FLASH_ID_1, .kernel_hz = 120000000, .peer_max_hz = 30000000,
        .windows = lab_external_windows ? lab_external_windows : 2, .window_bytes = 65536, .segment_limit = 65536,
        .window_base = {0x120000, 0x240000, 0x360000, 0x480000, 0x5a0000, 0x6c0000, 0x7e0000, 0x900000},
        .axi_region_bytes = 327680, .poll_limit = 128
    };
    switch (inject) {
    case 1: link.peer.acquire = NULL; break;
    case 2: link.peer.isolate = NULL; break;
    case 3: link.window_base[1] = 0x12ffff; break;
    case 4: link.window_base[1] = 0xff0001; break;
    case 5: link.read.address_bits = 16; break;
    case 6: link.read.instruction_bits = 8; break;
    case 7: link.write.data_lines = 3; break;
    case 8: link.read.dummy_cycles = 32; break;
    case 9: link.segment_limit = 0; break;
    case 10: link.kernel_hz = 0; break;
    case 11: link.peer_max_hz -= 1; break;
    case 12: controller.Init.FifoThreshold = 2; break;
    case 13: controller.Init.MemoryType = HAL_OSPI_MEMTYPE_HYPERBUS; break;
    case 14: controller.Instance->CR &= ~OCTOSPI_CR_EN; break;
    case 15: dma.Init.Request = MDMA_REQUEST_OCTOSPI1_TC; break;
    case 16: dma.Init.SourceDataSize = MDMA_SRC_DATASIZE_WORD; break;
    case 17: dma.Instance->CTBR ^= 1; break;
    case 18: dma.Instance->CCR |= MDMA_CCR_EN; break;
    case 19: dma.Parent = NULL; break;
    case 20: dma.Instance->CLAR = 1; break;
    case 21: link.axi_region_bytes = 131072; break;
    case 22: config.axi.valid = lab_axi; break;
    case 23: config.axi.data = lab_dtcm; break;
    case 24: config.node_id = 32; break;
    case 25: config.dma_timeout_ms = 0; break;
    case 26: link.write.instruction_lines = 1; link.write.address_lines = 4; break;
    case 27: link.window_base[1] = 0xff0000; break;
    case 28: link.poll_limit = 0; break;
    case 29: controller.Instance->CR |= OCTOSPI_CR_FMODE; break;
    case 30: controller.Instance->DCR1 ^= (1u << OCTOSPI_DCR1_CSHT_Pos); break;
    case 31: controller.Instance->TCR ^= OCTOSPI_TCR_DHQC; break;
    case 32: controller.Instance->DCR1 ^= OCTOSPI_DCR1_CKMODE; break;
    }
    return fw_ospi_bind(&port, &node, &config, &link);
}
