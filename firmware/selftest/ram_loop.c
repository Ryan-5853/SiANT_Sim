/* Closed boot-time RAM loop. No wire address, hardware opcode or external IO.
 * Only the three known window leases below can be served. */
#include "ram_loop.h"
#include <string.h>

enum { X = 0x01000000, Y = X + 32, D = X + 64, S = 0x02000000, SEGMENT = 7 };
enum { EMPTY, INPUT, RESERVED, OUTPUT, BUSY, FAILED };

struct loop {
    uint8_t w[2][32], state[2], node;
    uint8_t *local;
    const struct fw_transfer *lease;
    uint32_t now, offset, size, barriers;
    volatile struct fw_ram_evidence *e;
};

static uint32_t clock_ms(void *context)
{
    return ((struct loop *)context)->now;
}

static void sync_memory(void *context, enum fw_cache_op op, uint8_t *p, uint32_t n)
{
    /* Both endpoints are CPU memory accesses and this image disables caches.
     * Verify the adapter's two ownership barriers per window. */
    if (op == FW_BARRIER && (uintptr_t)p % 32 == 0 && n == 32)
        ((struct loop *)context)->barriers++;
}

static enum fw_io_status probe(void *context, const struct fw_transfer *t)
{
    struct loop *l = context;
    if (t->node != l->node || t->epoch != 1 || t->window > 1)
        return FW_IO_STALE;
    if (t->load && t->seq == 1 && t->generation == 1 && l->state[t->window] == INPUT &&
        t->bytes == (t->window ? 12u : 24u))
        return FW_IO_OK;
    if (!t->load && t->seq == 2 && t->generation == 2 && t->window == 0 &&
        l->state[0] == RESERVED && t->bytes == 8)
        return FW_IO_OK;
    return FW_IO_STALE;
}

static enum fw_io_status acquire(void *context, const struct fw_transfer *t)
{
    struct loop *l = context;
    if (l->lease || probe(context, t) != FW_IO_OK)
        return FW_IO_STALE;
    l->lease = t;
    l->state[t->window] = BUSY;
    l->offset = 0;
    return FW_IO_OK;
}

static enum fw_io_status submit(void *context, const struct fw_transfer *t, uint32_t offset,
                                uint8_t *local, uint32_t bytes)
{
    struct loop *l = context;
    if (l->lease != t || l->local || !bytes || bytes > SEGMENT || offset != l->offset ||
        offset >= t->bytes || bytes > t->bytes - offset || !(l->barriers & 1))
        return FW_IO_FAILED;
    l->local = local;
    l->size = bytes;
    return FW_IO_OK;
}

static enum fw_io_status drain(void *context, uint32_t budget, int cancel, uint32_t *actual)
{
    struct loop *l = context;
    const struct fw_transfer *t = l->lease;
    uint8_t *local = l->local;
    l->local = NULL;
    if (cancel || !budget || !local || !t)
        return FW_IO_CANCELLED;
    uint8_t *slot = l->w[t->window] + l->offset;
    if (t->load) {
        memcpy(local, slot, l->size);
        l->e->received += l->size;
    } else {
        memcpy(slot, local, l->size);
        l->e->transmitted += l->size;
    }
    l->offset += l->size;
    *actual = l->size;
    l->e->segments++;
    l->now++; /* Logical test tick, never a hardware performance measurement. */
    return FW_IO_OK;
}

static enum fw_io_status release(void *context, const struct fw_transfer *t, int commit)
{
    struct loop *l = context;
    if (l->lease != t || l->local)
        return FW_IO_FAILED;
    l->lease = NULL;
    if (!commit || l->offset != t->bytes || l->barriers != 2 * (l->e->commits + 1)) {
        l->state[t->window] = FAILED;
        return FW_IO_FAILED;
    }
    l->state[t->window] = t->load ? EMPTY : OUTPUT;
    l->e->commits++;
    return FW_IO_OK;
}

static uint32_t get(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put(uint8_t *p, uint32_t value)
{
    for (unsigned i = 0; i < 4; ++i)
        p[i] = (uint8_t)(value >> (8 * i));
}

static void op(uint8_t *p, uint8_t code, uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e)
{
    memset(p, 0, 32);
    p[0] = code;
    put(p + 4, a); put(p + 8, b); put(p + 12, c); put(p + 16, d); put(p + 20, e);
}

static int exchange(struct fw_hal *h, uint8_t *p, unsigned count, uint32_t seq)
{
    uint8_t reply[FW_REPLY_BYTES];
    const size_t length = 20 + count * 32;
    uint32_t now = clock_ms(h->config.ops.context);
    p[0] = 0x53; p[1] = 0x41; p[2] = 0; p[3] = p[4] = 1;
    p[5] = h->node.ep.node_id; p[6] = (uint8_t)count; p[7] = 0;
    put(p + 8, 1); put(p + 12, seq);
    put(p + length - 4, fw_crc32(p, length - 4));
    for (size_t j = 0; j < length; ++j) {
        fw_stream_push(&h->rx, p[j], now);
        if (fw_hal_take(h, reply) != (j + 1 == length ? FW_REPLY_BYTES : 0u))
            return 0;
    }
    if (get(reply) != get(p) || reply[4] != 0x81 || reply[5] != p[5] || reply[6] != 1 || reply[7] ||
        get(reply + 8) != 1 || get(reply + 12) != seq || get(reply + 16) != 0xffff0000u ||
        get(reply + 20) != count || get(reply + 48) != fw_crc32(reply, 48))
        return 0;
    for (unsigned i = 24; i < 48; ++i)
        if (reply[i])
            return 0;
    return 1;
}

static int clean_tail(const uint8_t *p, unsigned start)
{
    for (unsigned j = start; j < 32; ++j)
        if (p[j] != 0xa5)
            return 0;
    return 1;
}

static enum fw_ram_error exercise(struct fw_hal *h, struct loop *l)
{
    uint8_t frame[20 + 4 * 32];
    uint8_t *r = frame + 16;
    const struct fw_pool *axi = &h->config.axi, *dtcm = &h->config.dtcm;
    volatile struct fw_ram_evidence *e = l->e;
    memset(axi->data, 0xa5, 96);
    memset(dtcm->data, 0xa5, 32);
    op(r, 2, 0, 0, 0, 0, 0);
    if (!exchange(h, frame, 1, 0))
        return FW_RAM_RESET;
    /* ISA 7.2 GEMV with compact offsets 0, 32 and 64. */
    op(r, 0x14, X, 0, 1, 24, 1);
    op(r + 32, 0x10, Y, 1, 1, 12, 0);
    op(r + 64, 4, 1, 0, 0, 0, 0);
    op(r + 96, 0x21, D, X, Y, 2, 3);
    r[97] = 1; /* F32 */
    if (!exchange(h, frame, 4, 1) || e->received != 36 || e->commits != 2 ||
        l->state[0] != EMPTY || l->state[1] != EMPTY)
        return FW_RAM_GEMV;
    if (!exchange(h, frame, 4, 1) || h->node.ep.executions != 4 || e->segments != 6)
        return FW_RAM_REPLAY;
    e->replayed = 1;
    if (!clean_tail(axi->data, 24) || !clean_tail(axi->data + 32, 12) || !clean_tail(axi->data + 64, 8))
        return FW_RAM_TAIL;
    l->state[0] = RESERVED;
    memset(l->w[0], 0xa5, 32);
    op(r, 0x15, D, 0, 2, 8, 2);
    op(r + 32, 4, 2, 0, 0, 0, 0);
    if (!exchange(h, frame, 2, 2) || l->state[0] != OUTPUT || e->transmitted != 8 ||
        e->segments != 8 || e->commits != 3 || !clean_tail(l->w[0], 8))
        return FW_RAM_STORE;
    /* Observe the committed loopback slot, not external DDR. */
    e->result_bits[0] = get(l->w[0]);
    e->result_bits[1] = get(l->w[0] + 4);
    if (e->result_bits[0] != 0x41100000 || e->result_bits[1] != 0x41200000)
        return FW_RAM_READBACK;
    op(r, 0x12, S, D, 8, 0, 0);
    if (!exchange(h, frame, 1, 3) || memcmp(dtcm->data, l->w[0], 8) || !clean_tail(dtcm->data, 8))
        return FW_RAM_COPY;
    return FW_RAM_OK;
}

enum fw_ram_error fw_ram_selftest(struct fw_hal *h, uint8_t node_id, struct fw_pool axi,
                                  struct fw_pool dtcm, volatile struct fw_ram_evidence *e)
{
    *e = (struct fw_ram_evidence){0};
    if (axi.bytes < 96 || dtcm.bytes < 32)
        return e->error = FW_RAM_POOL;
    struct loop l = {.node = node_id, .e = e, .state = {INPUT, INPUT}};
    static const uint32_t weights[] = {0x3f800000, 0x40000000, 0x40400000, 0xbf800000, 0, 0x40800000};
    static const uint32_t input[] = {0x40000000, 0xbf800000, 0x40400000};
    for (unsigned i = 0; i < 6; ++i)
        put(l.w[0] + i * 4, weights[i]);
    for (unsigned i = 0; i < 3; ++i)
        put(l.w[1] + i * 4, input[i]);
    const struct fw_hal_config c = {
        .node_id = node_id, .axi = axi, .dtcm = dtcm,
        .axi_map_bytes = axi.bytes / 8, .dtcm_map_bytes = dtcm.bytes / 8,
        .windows = 2, .window_bytes = 32, .segment_bytes = SEGMENT,
        .dma_timeout_ms = 16, .frame_timeout_ms = 16, .cache_mode = FW_MEMORY_UNCACHED,
        .ops = {&l, clock_ms, probe, acquire, submit, drain, release, sync_memory}
    };
    if (fw_hal_init(h, &c) != FW_HAL_BOUND)
        return e->error = FW_RAM_BIND;
    enum fw_ram_error result = exercise(h, &l);
    memset(axi.data, 0, 96);
    memset(dtcm.data, 0, 32);
    memset(axi.valid, 0, axi.bytes / 8);
    memset(dtcm.valid, 0, dtcm.bytes / 8);
    memset(h, 0, sizeof *h);
    e->error = result;
    return result;
}
