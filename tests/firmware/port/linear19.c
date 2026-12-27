/* Dedicated test entry, never built into a board. Keep the sparse 24-bit
 * harness byte-for-byte intact. Reuse its foreground callbacks and lab_frame
 * in one translation unit, with a different initializer selected by lab.ld. */
#if !defined(SIANT_TEST_LINEAR19) || defined(SIANT_TEST_UART)
#error "requires the isolated linear 19-bit CPU fixture"
#endif
#define lab_init unused_sparse_entry
#include "lab.c"
#undef lab_init

_Static_assert(OCTOSPI1_R_BASE == 0x52005000 && MDMA_Channel0_BASE == 0x52000040, "controller pair");
_Static_assert(MDMA_REQUEST_OCTOSPI1_FIFO_TH == 22 && MDMA_PRIORITY_LOW == 0, "request and priority");
_Static_assert(OCTOSPI_DCR1_DEVSIZE_Pos == 16 && OCTOSPI_DCR1_CSHT_Pos == 8, "controller fields");

/* Report what the bound runtime actually received, independent of the
 * register readback. No physical clock source or protocol is simulated. */
volatile uint32_t linear_config[16];

uint32_t lab_init(unsigned instance, unsigned inject, unsigned segment, unsigned cached)
{
    if (instance != 1 || lab_node || lab_external_windows != 8 || segment != 4096 || cached)
        return FW_OSPI_ARGUMENT;

    controller.Instance = OCTOSPI1;
    controller.Init = (OSPI_InitTypeDef){
        .FifoThreshold = 1, .DualQuad = HAL_OSPI_DUALQUAD_DISABLE,
        .MemoryType = HAL_OSPI_MEMTYPE_MICRON, .DeviceSize = 19,
        .ChipSelectHighTime = 2, .FreeRunningClock = HAL_OSPI_FREERUNCLK_DISABLE,
        .ClockMode = HAL_OSPI_CLOCK_MODE_0, .WrapSize = HAL_OSPI_WRAP_NOT_SUPPORTED,
        .ClockPrescaler = 4, .SampleShifting = HAL_OSPI_SAMPLE_SHIFTING_NONE,
        .DelayHoldQuarterCycle = HAL_OSPI_DHQC_DISABLE,
        .DelayBlockBypass = HAL_OSPI_DELAY_BLOCK_BYPASSED
    };
    dma.Instance = MDMA_Channel0;
    dma.Init = (MDMA_InitTypeDef){
        .Request = MDMA_REQUEST_OCTOSPI1_FIFO_TH, .TransferTriggerMode = MDMA_BUFFER_TRANSFER,
        .Priority = MDMA_PRIORITY_LOW, .Endianness = MDMA_LITTLE_ENDIANNESS_PRESERVE,
        .SourceInc = MDMA_SRC_INC_BYTE, .DestinationInc = MDMA_DEST_INC_DISABLE,
        .SourceDataSize = MDMA_SRC_DATASIZE_BYTE, .DestDataSize = MDMA_DEST_DATASIZE_BYTE,
        .DataAlignment = MDMA_DATAALIGN_RIGHT, .SourceBurst = MDMA_SOURCE_BURST_SINGLE,
        .DestBurst = MDMA_DEST_BURST_SINGLE, .BufferTransferLength = 1
    };
    if (HAL_MDMA_Init(&dma) != HAL_OK || HAL_MDMA_ConfigPostRequestMask(&dma, 0, 0) != HAL_OK)
        return 100;
    __HAL_LINKDMA(&controller, hmdma, dma);
    if (HAL_OSPI_Init(&controller) != HAL_OK)
        return 101;

    struct fw_hal_config cfg = {
        .node_id = 0, .axi = {lab_axi, aximap, sizeof lab_axi}, .dtcm = {lab_dtcm, dtcmmap, sizeof lab_dtcm},
        .axi_map_bytes = sizeof aximap, .dtcm_map_bytes = sizeof dtcmmap,
        .windows = 8, .window_bytes = 65536, .segment_bytes = segment, .cache_mode = FW_MEMORY_UNCACHED,
        .dma_timeout_ms = 50, .frame_timeout_ms = 20
    };
    struct fw_ospi_link link = {
        .device = &controller, .peer = {NULL, probe, acquire, release, lab_clock, lab_isolate},
        /* Synthetic test words, never chip commands. Device and wire widths differ. */
        .read = {0x5aa5, 16, 24, 8, 8, 8, 7}, .write = {0xa55a, 16, 24, 8, 8, 8, 0},
        .flash_id = HAL_OSPI_FLASH_ID_1, .kernel_hz = 260000000, .peer_max_hz = 65000000,
        .windows = 8, .window_bytes = 65536, .segment_limit = 65536,
        .axi_region_bytes = 327680, .poll_limit = 128
    };
    for (unsigned i = 0; i < link.windows; ++i)
        link.window_base[i] = i << 16;
    switch (inject) {
    case 0: break;
    case 1: ++link.window_base[7]; break;
    case 2: --link.window_base[7]; break;
    case 3: link.read.address_bits = 16; break;
    case 4: link.write.address_bits = 19; break;
    case 5: --link.peer_max_hz; break;
    case 6: ++link.kernel_hz; break;
    case 7: controller.Instance->DCR1 ^= 1u << OCTOSPI_DCR1_DEVSIZE_Pos; break;
    case 8: controller.Instance->DCR2 ^= 1; break;
    case 9: dma.Instance->CTBR ^= 1; break;
    case 10: controller.Instance->CR |= 1u << OCTOSPI_CR_FTHRES_Pos; break;
    case 11: link.window_base[7] = 0xffff0001u; break;
    default: return FW_OSPI_ARGUMENT;
    }
    enum fw_ospi_status status = fw_ospi_bind(&port, &node, &cfg, &link);
    if (status == FW_OSPI_BOUND) {
        linear_config[0] = port.link.device->Init.DeviceSize;
        linear_config[1] = port.link.device->Init.ClockPrescaler;
        linear_config[2] = port.link.kernel_hz;
        linear_config[3] = port.link.peer_max_hz;
        linear_config[4] = port.link.read.address_bits;
        linear_config[5] = port.link.write.address_bits;
        linear_config[6] = port.link.windows;
        linear_config[7] = port.link.window_bytes;
        for (unsigned i = 0; i < 8; ++i)
            linear_config[8 + i] = port.link.window_base[i];
    }
    return status;
}
