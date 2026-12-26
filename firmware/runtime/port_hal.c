/* Single-lease, single-channel adapter for the portable compute engine.
 * A successful transfer always means every segment, both completion sources,
 * cache handoff and ticket commit have finished. */
#include "port_hal.h"
#include "compute_internal.h"

static struct fw_check status(enum fw_io_status io, const struct fw_transfer *t)
{
    switch (io) {
    case FW_IO_OK: return check(OK, 0);
    case FW_IO_STALE: return check(WINDOW, t->window);
    case FW_IO_EXPIRED: return check(TIMEOUT, t->seq);
    default: return check(IO, io);
    }
}

static struct fw_check probe(void *context, const struct fw_transfer *t)
{
    const struct fw_hal *h = context;
    const struct fw_hal_config *c = &h->config;
    if (t->node != c->node_id || !t->epoch || t->epoch != h->node.ep.epoch ||
        !t->seq || t->seq != h->node.ep.next_seq || t->load > 1 || t->window >= c->windows ||
        !t->generation || !t->bytes || t->bytes > c->window_bytes)
        return check(WINDOW, t->window);
    return status(c->ops.probe(c->ops.context, t), t);
}

static uint32_t remaining(const struct fw_hal *h)
{
    const struct fw_hal_config *c = &h->config;
    uint32_t elapsed = c->ops.clock_ms(c->ops.context) - h->started_ms;
    return elapsed < c->dma_timeout_ms ? c->dma_timeout_ms - elapsed : 0;
}

static void handoff(struct fw_hal *h, int to_dma)
{
    const struct fw_hal_config *c = &h->config;
    const struct fw_transfer *t = h->lease;
    uint32_t span = (t->bytes + 31u) & ~31u;
    if (c->cache_mode == FW_MEMORY_WRITE_BACK && (to_dma || t->load)) {
        enum fw_cache_op op = !to_dma ? FW_INVALIDATE : t->load ? FW_CLEAN_INVALIDATE : FW_CLEAN;
        c->ops.cache(c->ops.context, op, h->local, span);
    }
    c->ops.cache(c->ops.context, FW_BARRIER, h->local, span);
}

static enum fw_io_status submit(struct fw_hal *h)
{
    const struct fw_hal_config *c = &h->config;
    if (!remaining(h))
        return FW_IO_EXPIRED;
    h->segment = h->lease->bytes - h->offset;
    if (h->segment > c->segment_bytes)
        h->segment = c->segment_bytes;
    return c->ops.submit(c->ops.context, h->lease, h->offset, h->local + h->offset, h->segment);
}

static struct fw_check release(struct fw_hal *h, enum fw_io_status result)
{
    const struct fw_hal_ops *ops = &h->config.ops;
    const struct fw_transfer *t = h->lease;
    handoff(h, 0);
    if (result == FW_IO_OK && !remaining(h))
        result = FW_IO_EXPIRED;
    enum fw_io_status closed = ops->release(ops->context, t, result == FW_IO_OK);
    h->lease = NULL;
    h->local = NULL;
    return status(result == FW_IO_OK ? closed : result, t);
}

static struct fw_check start(void *context, const struct fw_transfer *t, uint8_t *data)
{
    struct fw_hal *h = context;
    const struct fw_hal_config *c = &h->config;
    if (h->lease)
        return check(IO, FW_IO_BUSY);
    TRY(probe(h, t));
    uintptr_t at = (uintptr_t)data, first = (uintptr_t)c->axi.data;
    if (at % 32 || at < first || at - first > c->axi.bytes || t->bytes > c->axi.bytes - (at - first))
        return check(IO, FW_IO_ADDRESS);
    h->started_ms = c->ops.clock_ms(c->ops.context);
    TRY(status(c->ops.acquire(c->ops.context, t), t));
    h->lease = t;
    h->local = data;
    h->offset = 0;
    handoff(h, 1);
    enum fw_io_status io = submit(h);
    return io == FW_IO_OK ? check(OK, 0) : release(h, io);
}

static struct fw_check finish(void *context, const struct fw_transfer *t, int cancel)
{
    struct fw_hal *h = context;
    const struct fw_hal_ops *ops = &h->config.ops;
    if (!h->lease)
        return check(IO, FW_IO_BUSY);
    if (t != h->lease)
        cancel = 1;
    for (;;) {
        uint32_t actual = 0, budget = remaining(h);
        enum fw_io_status io = ops->drain(ops->context, budget, cancel || !budget, &actual);
        if (cancel)
            io = FW_IO_CANCELLED;
        else if (!budget || !remaining(h))
            io = FW_IO_EXPIRED;
        else if (io == FW_IO_OK && actual != h->segment)
            io = FW_IO_SHORT;
        if (io != FW_IO_OK)
            return release(h, io);
        h->offset += actual;
        if (h->offset == t->bytes)
            return release(h, FW_IO_OK);
        io = submit(h);
        if (io != FW_IO_OK)
            return release(h, io);
    }
}

static int valid_pool(struct fw_pool p, size_t map_bytes)
{
    return p.data && p.valid && (uintptr_t)p.data % 32 == 0 && p.bytes % 32 == 0 &&
           p.bytes && p.bytes <= (1u << 24) && map_bytes >= p.bytes / 8;
}

struct span {
    uintptr_t begin;
    size_t bytes;
};

static int disjoint(const struct fw_hal *h, const struct fw_hal_config *c)
{
    const struct span parts[] = {
        {(uintptr_t)h, sizeof *h}, {(uintptr_t)c->axi.data, c->axi.bytes},
        {(uintptr_t)c->dtcm.data, c->dtcm.bytes}, {(uintptr_t)c->axi.valid, c->axi.bytes / 8},
        {(uintptr_t)c->dtcm.valid, c->dtcm.bytes / 8}
    };
    for (unsigned i = 0; i < sizeof parts / sizeof parts[0]; ++i) {
        if (parts[i].bytes > UINTPTR_MAX - parts[i].begin)
            return 0;
        for (unsigned j = 0; j < i; ++j)
            if (parts[i].begin < parts[j].begin + parts[j].bytes &&
                parts[j].begin < parts[i].begin + parts[i].bytes)
                return 0;
    }
    return 1;
}

enum fw_hal_bind fw_hal_init(struct fw_hal *h, const struct fw_hal_config *c)
{
    if (!h || !c)
        return FW_HAL_ARGUMENT;
    if (c->node_id > 31)
        return FW_HAL_NODE;
    if (!valid_pool(c->axi, c->axi_map_bytes) || !valid_pool(c->dtcm, c->dtcm_map_bytes))
        return FW_HAL_POOL;
    if (!disjoint(h, c))
        return FW_HAL_ALIAS;
    if (!c->windows || !c->window_bytes || c->window_bytes > c->axi.bytes ||
        !c->segment_bytes || c->segment_bytes > c->window_bytes)
        return FW_HAL_WINDOW;
    if (!c->dma_timeout_ms || c->dma_timeout_ms > INT32_MAX ||
        !c->frame_timeout_ms || c->frame_timeout_ms > INT32_MAX)
        return FW_HAL_TIMEOUT;
    if (!c->ops.cache || (c->cache_mode != FW_MEMORY_UNCACHED && c->cache_mode != FW_MEMORY_WRITE_BACK))
        return FW_HAL_CACHE;
    if (!c->ops.clock_ms || !c->ops.probe || !c->ops.acquire ||
        !c->ops.submit || !c->ops.drain || !c->ops.release)
        return FW_HAL_DRIVER;
    h->config = *c;
    h->rx.used = 0;
    h->lease = NULL;
    h->local = NULL;
    struct fw_port port = {h, probe, start, finish};
    fw_compute_init(&h->node, (uint8_t)h->config.node_id, h->config.axi, h->config.dtcm, port);
    return FW_HAL_BOUND;
}

size_t fw_hal_take(struct fw_hal *h, uint8_t out[FW_REPLY_BYTES])
{
    const struct fw_hal_config *c = &h->config;
    struct fw_backend backend = fw_compute_backend(&h->node);
    return fw_stream_dispatch(&h->rx, &h->node.ep, c->ops.clock_ms(c->ops.context),
                              c->frame_timeout_ms, out, &backend);
}
