#ifndef SIANT_TEST_MOCK_FABRIC_H
#define SIANT_TEST_MOCK_FABRIC_H
#include "mock_windows.h"

enum { DDR_BYTES = 1048576, WINDOWS = 2 };

static struct window lab_windows[WINDOWS];
static uint8_t lab_ddr[DDR_BYTES], lab_valid[DDR_BYTES];
static struct fw_endpoint lab_control;
static struct fabric bus;
static struct fw_hal board;
static _Alignas(32) uint8_t axi[262144], dtcm[98304];
static uint8_t aximap[sizeof axi / 8], dtcmmap[sizeof dtcm / 8];

static void lab_clear(void *context)
{
    (void)context;
    memset(lab_valid, 0, sizeof lab_valid);
}

static struct fw_check lab_move(void *context, uint64_t at, uint8_t *data, uint32_t n, int write)
{
    (void)context;
    if (at >= DDR_BYTES || n > DDR_BYTES - at)
        return check(RANGE, (uint32_t)at);
    if (write) {
        memcpy(lab_ddr + at, data, n);
        memset(lab_valid + at, 1, n);
    } else {
        const uint8_t *hole = memchr(lab_valid + at, 0, n);
        if (hole)
            return check(HAZARD, (uint32_t)(hole - lab_valid));
        memcpy(data, lab_ddr + at, n);
    }
    return check(OK, 0);
}

static struct fw_backend backend;

static int lab_init(void)
{
    memset(lab_windows, 0, sizeof lab_windows);
    lab_clear(NULL);
    bus = (struct fabric){.w = lab_windows, .windows = WINDOWS, .window_bytes = WINDOW_BYTES,
                          .invalidate = lab_clear, .move = lab_move};
    memset(&board, 0, sizeof board);
    const struct fw_hal_config config = {
        .node_id = 0,
        .axi = {axi, aximap, sizeof axi}, .dtcm = {dtcm, dtcmmap, sizeof dtcm},
        .axi_map_bytes = sizeof aximap, .dtcm_map_bytes = sizeof dtcmmap,
        .windows = WINDOWS, .window_bytes = WINDOW_BYTES, .segment_bytes = 4096,
        .dma_timeout_ms = 20, .frame_timeout_ms = 10, .cache_mode = FW_MEMORY_WRITE_BACK,
        .ops = {&bus, clock_ms, probe, acquire, submit, drain, release, cache}
    };
    backend = (struct fw_backend){&bus, 1, WINDOWS, WINDOW_BYTES, reset, fabric_batch};
    fw_init(&lab_control, 128, (struct fw_pool){0}, (struct fw_pool){0});
    return fw_hal_init(&board, &config) == FW_HAL_BOUND;
}

static size_t lab_frame(const uint8_t *request, size_t n, uint8_t *reply)
{
    if (n < 6)
        return 0;
    if (request[5] >= 128)
        return fw_dispatch(&lab_control, request, n, reply, &backend);
#ifdef SIANT_LAB_STREAM
    for (size_t i = 0; i < n; ++i) {
        fw_stream_push(&board.rx, request[i], bus.now);
        size_t got = fw_hal_take(&board, reply);
        if (got)
            return got;
    }
    return 0;
#else
    return fw_compute_request(&board.node, request, n, reply);
#endif
}

static const uint8_t *observe(char kind, uint32_t address, uint32_t n)
{
    if (!n)
        return NULL;
    if (kind == 'R') {
        if (address >= DDR_BYTES || n > DDR_BYTES - address || memchr(lab_valid + address, 0, n))
            return NULL;
        return lab_ddr + address;
    }
    uint32_t pos = offset(address);
    if (address >> 24 != 1 && address >> 24 != 2)
        return NULL;
    struct fw_pool *local = pool(&board.node.ep, address);
    if (pos >= local->bytes || n > local->bytes - pos)
        return NULL;
    for (uint32_t j = pos; j < pos + n; ++j)
        if (!(local->valid[j / 8] & (1u << (j % 8))))
            return NULL;
    return local->data + pos;
}

#endif
