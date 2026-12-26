/* Test-only suffix for the private CubeMX entry.c copy. This file never
 * supplies a chip-select protocol and cannot grant a transfer. */
#undef endpoint
#undef stream
#include "ospi.h"

extern OSPI_HandleTypeDef hospi1;
static struct fw_hal probe_hal;
static struct fw_ospi probe_port;

static enum fw_io_status no_grant(void *ctx, const struct fw_transfer *ticket)
{
    (void)ctx;
    (void)ticket;
    return FW_IO_FAILED;
}

static enum fw_io_status no_commit(void *ctx, const struct fw_transfer *ticket, int commit)
{
    (void)commit;
    return no_grant(ctx, ticket);
}

static uint32_t probe_ms(void *ctx)
{
    (void)ctx;
    return HAL_GetTick();
}

static void no_bus(void *ctx)
{
    (void)ctx;
    board_fatal(0x30fffu);
}

uint32_t siant_check_ospi(void)
{
    /* HAL_RCCEx_GetPeriphCLKFreq in H7 1.13.1 does not dispatch OSPI.
     * Derive the kernel clock from the actual selector and HCLK divisors. */
    if (__HAL_RCC_GET_OSPI_SOURCE() != RCC_OSPICLKSOURCE_D1HCLK)
        return FW_OSPI_TIMING;
    struct fw_hal_config cfg = {
        .node_id = NODE_ID, .axi = {axi, aximap, sizeof axi}, .dtcm = {dtcm, dtcmmap, sizeof dtcm},
        .axi_map_bytes = sizeof aximap, .dtcm_map_bytes = sizeof dtcmmap,
        .windows = 8, .window_bytes = 65536, .segment_bytes = 4096,
        .dma_timeout_ms = 50, .frame_timeout_ms = FRAME_TIMEOUT_MS, .cache_mode = FW_MEMORY_UNCACHED
    };
    /* Dummy fields for a bind-only dry run. All grants fail. No commands are sent. */
    struct fw_ospi_link link = {
        .device = &hospi1, .peer = {NULL, no_grant, no_grant, no_commit, probe_ms, no_bus},
        .read = {0, 8, 24, 8, 8, 8, 0}, .write = {0, 8, 24, 8, 8, 8, 0},
        .flash_id = HAL_OSPI_FLASH_ID_1, .kernel_hz = HAL_RCC_GetHCLKFreq(),
        .peer_max_hz = 65000000, .windows = 8, .window_bytes = 65536, .segment_limit = 65536,
        .axi_region_bytes = 327680, .poll_limit = 128
    };
    for (uint32_t i = 0; i < link.windows; ++i)
        link.window_base[i] = i * link.window_bytes;
    if (link.kernel_hz != 260000000 || hospi1.Init.ClockPrescaler != 4)
        return FW_OSPI_TIMING;
    return fw_ospi_bind(&probe_port, &probe_hal, &cfg, &link);
}
