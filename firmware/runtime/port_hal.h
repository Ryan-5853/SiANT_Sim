#ifndef SIANT_PORT_HAL_H
#define SIANT_PORT_HAL_H

#include "compute.h"
#include "stream.h"

/* Portability boundary only: the platform owns the peripheral configuration,
 * physical exchange protocol, ticket authority, quiescence and clocks.
 * These are C callbacks, not opcodes. No platform defaults are provided. */
enum fw_hal_bind {
    FW_HAL_BOUND, FW_HAL_ARGUMENT, FW_HAL_NODE, FW_HAL_POOL, FW_HAL_ALIAS,
    FW_HAL_WINDOW, FW_HAL_TIMEOUT, FW_HAL_CACHE, FW_HAL_DRIVER
};
enum fw_cache_mode { FW_MEMORY_UNCACHED = 1, FW_MEMORY_WRITE_BACK };
enum fw_cache_op { FW_CLEAN, FW_CLEAN_INVALIDATE, FW_INVALIDATE, FW_BARRIER };
enum fw_io_status {
    FW_IO_OK, FW_IO_STALE, FW_IO_EXPIRED, FW_IO_FAILED, FW_IO_SHORT,
    FW_IO_CANCELLED, FW_IO_BUSY, FW_IO_ADDRESS
};

struct fw_hal_ops {
    void *context;
    uint32_t (*clock_ms)(void *);
    /* probe is read-only. acquire rechecks and obtains exclusive ownership.
     * Both are nonblocking. On error neither may leave a lease outstanding. */
    enum fw_io_status (*probe)(void *, const struct fw_transfer *);
    enum fw_io_status (*acquire)(void *, const struct fw_transfer *);
    /* Nonblocking submit with exact payload bytes, not the rounded cache range.
     * A failed submit must not leave an active transaction. Each successful one
     * receives one drain. On every return path, including cancellation/timeout,
     * drain must have stopped both DMA and the peripheral before yielding the
     * buffer. If that cannot be guaranteed the platform must stay isolated. */
    enum fw_io_status (*submit)(void *, const struct fw_transfer *, uint32_t offset,
                                uint8_t *local, uint32_t bytes);
    enum fw_io_status (*drain)(void *, uint32_t remaining_ms, int cancel, uint32_t *transferred);
    /* Release or quarantine a whole lease only after cache handoff. Failed
     * commits must quarantine it. This operation is local and nonblocking. */
    enum fw_io_status (*release)(void *, const struct fw_transfer *, int commit);
    /* Even noncached memory requires an ordering/completion barrier. */
    void (*cache)(void *, enum fw_cache_op, uint8_t *lines, uint32_t bytes);
};

struct fw_hal_config {
    uint32_t node_id;
    struct fw_pool axi, dtcm;
    size_t axi_map_bytes, dtcm_map_bytes;
    uint32_t windows, window_bytes, segment_bytes;
    uint32_t dma_timeout_ms, frame_timeout_ms;
    enum fw_cache_mode cache_mode;
    struct fw_hal_ops ops;
};

struct fw_hal {
    struct fw_compute node;
    struct fw_stream rx;
    struct fw_hal_config config;
    const struct fw_transfer *lease;
    uint8_t *local;
    uint32_t started_ms, offset, segment;
};

/* Initialize fresh or externally quiesced storage. Do not move or copy a live
 * instance. Pools, bitmaps and ops.context must outlive the instance. The
 * caller verifies actual linker mapping, DMA reachability and MPU attributes. */
enum fw_hal_bind fw_hal_init(struct fw_hal *h, const struct fw_hal_config *config);

/* Call fw_stream_push on h->rx with each byte's arrival time; call fw_hal_take
 * until zero after each byte and periodically during silence, in a single
 * execution context. Processing may block in the platform drain callback. */
size_t fw_hal_take(struct fw_hal *h, uint8_t out[FW_REPLY_BYTES]);

#endif
