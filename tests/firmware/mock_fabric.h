#ifndef SIANT_TEST_MOCK_FABRIC_H
#define SIANT_TEST_MOCK_FABRIC_H
/* Host/MPS2 test adapter, never linked into the board image. The only path between the
 * MCU and this mock DDR is a validated window lease through fw_port. */
#include "compute_internal.h"
#include "port_hal.h"
#include <string.h>

enum { DDR_BYTES = 1048576, WINDOW_BYTES = 65536, WINDOWS = 2 };
enum { PREFETCH = 0x80, RESERVE, FLUSH, DROP };
enum state { FREE, INPUT, RESERVED, OUTPUT, READING, WRITING, POISONED };

struct window {
    uint32_t generation, bytes;
    enum state state;
    uint8_t data[WINDOW_BYTES];
};

struct fabric {
    struct fw_endpoint control;
    struct window w[WINDOWS];
    uint8_t ddr[DDR_BYTES], valid[DDR_BYTES];
    uint8_t *active;
    const struct fw_transfer *lease;
    int fail_next, fail_commit;
    uint32_t now, delay_ms, submit_delay_ms, fail_submit, short_segment;
    uint32_t sent, segment, offset, drains, cancels, commits, quarantines;
    uint32_t maintenance, cache_bytes;
    enum fw_cache_op ops[4];
    uint8_t *cache_address;
    uint32_t read_bytes, write_bytes, loads, stores;
};

static struct fabric bus;
static struct fw_hal board;
static _Alignas(32) uint8_t axi[262144], dtcm[98304];
static uint8_t aximap[sizeof axi / 8], dtcmmap[sizeof dtcm / 8];

static void reset(void *context, uint32_t epoch)
{
    (void)epoch;
    struct fabric *f = context;
    memset(f->valid, 0, sizeof f->valid);
    memset(f->w, 0, sizeof f->w);
    f->read_bytes = f->write_bytes = f->loads = f->stores = 0;
    f->active = NULL;
    f->lease = NULL;
    f->fail_next = 0;
}

static uint32_t clock_ms(void *context)
{
    return ((struct fabric *)context)->now;
}

static void cache(void *context, enum fw_cache_op op, uint8_t *lines, uint32_t bytes)
{
    struct fabric *f = context;
    f->ops[f->maintenance++ % 4] = op;
    f->cache_bytes = bytes;
    f->cache_address = lines;
}

static enum fw_io_status probe(void *context, const struct fw_transfer *t)
{
    struct fabric *f = context;
    if (!t->epoch || t->epoch != f->control.epoch || t->node != 0 || t->window >= WINDOWS)
        return FW_IO_STALE;
    struct window *w = f->w + t->window;
    if (w->state != (t->load ? INPUT : RESERVED) || t->generation != w->generation || t->bytes != w->bytes)
        return FW_IO_STALE;
    return FW_IO_OK;
}

static enum fw_io_status acquire(void *context, const struct fw_transfer *t)
{
    struct fabric *f = context;
    if (probe(context, t) != FW_IO_OK)
        return FW_IO_STALE;
    if (f->lease)
        return FW_IO_BUSY;
    f->w[t->window].state = t->load ? READING : WRITING;
    f->lease = t;
    f->offset = 0;
    return FW_IO_OK;
}

static enum fw_io_status submit(void *context, const struct fw_transfer *t, uint32_t offset,
                                uint8_t *data, uint32_t n)
{
    struct fabric *f = context;
    if (t != f->lease || f->active || offset != f->offset || n > t->bytes - offset ||
        !n || f->ops[(f->maintenance - 1) % 4] != FW_BARRIER || data != f->cache_address + offset)
        return FW_IO_FAILED;
    ++f->sent;
    if (f->sent == f->fail_submit)
        return FW_IO_FAILED;
    f->now += f->submit_delay_ms;
    f->active = data;
    f->segment = n;
    return FW_IO_OK;
}

static enum fw_io_status drain(void *context, uint32_t remaining_ms, int cancel, uint32_t *actual)
{
    struct fabric *f = context;
    const struct fw_transfer *t = f->lease;
    if (!t || !f->active)
        return FW_IO_FAILED;
    ++f->drains;
    uint8_t *local = f->active;
    f->active = NULL;
    if (cancel) {
        ++f->cancels;
        return FW_IO_CANCELLED;
    }
    if (f->fail_next) {
        f->fail_next = 0;
        return FW_IO_FAILED;
    }
    if (f->delay_ms >= remaining_ms) {
        f->now += remaining_ms;
        return FW_IO_EXPIRED;
    }
    f->now += f->delay_ms;
    struct window *w = f->w + t->window;
    *actual = f->segment - (f->short_segment == f->sent);
    if (t->load) {
        memcpy(local, w->data + f->offset, *actual);
        f->loads += *actual;
    } else {
        memcpy(w->data + f->offset, local, *actual);
        f->stores += *actual;
    }
    f->offset += *actual;
    return FW_IO_OK;
}

static enum fw_io_status release(void *context, const struct fw_transfer *t, int commit)
{
    struct fabric *f = context;
    if (!t || f->lease != t || f->active)
        return FW_IO_FAILED;
    struct window *w = f->w + t->window;
    f->lease = NULL;
    if (!commit || f->fail_commit || f->offset != t->bytes || f->ops[(f->maintenance - 1) % 4] != FW_BARRIER) {
        ++f->quarantines;
        w->state = POISONED;
        return commit ? FW_IO_FAILED : FW_IO_OK;
    }
    ++f->commits;
    w->state = t->load ? FREE : OUTPUT;
    return FW_IO_OK;
}

static struct fw_check control(struct fabric *f, const struct fw_instruction *i)
{
    unsigned op = i->op;
    if (op < PREFETCH || op > DROP)
        return check(OPCODE, op);
    if (i->fmt)
        return check(FORMAT, 1);
    TRY(fields(i, op == DROP ? 2 : op == RESERVE ? 3 : 5, 0));
    uint32_t id = i->a[0], g = i->a[1], at = i->a[2], n = op == RESERVE ? at : i->a[4];
    if (op != DROP && !n)
        return check(SHAPE, op == RESERVE ? 2 : 4);
    if (id >= WINDOWS || !g)
        return check(WINDOW, id);
    struct window *w = f->w + id;
    if (op == PREFETCH || op == RESERVE) {
        if (w->state != FREE || g != w->generation + 1 || n > WINDOW_BYTES)
            return check(WINDOW, id);
    } else {
        if (w->generation != g || (op == FLUSH && (w->state != OUTPUT || n != w->bytes)) ||
            (op == DROP && w->state != INPUT && w->state != RESERVED && w->state != OUTPUT))
            return check(WINDOW, id);
    }
    if (op == PREFETCH || op == FLUSH) {
        if (i->a[3] || at >= DDR_BYTES || n > DDR_BYTES - at)
            return check(RANGE, at);
        if (op == PREFETCH)
            for (uint32_t j = at; j < at + n; ++j)
                if (!f->valid[j])
                    return check(HAZARD, j);
    }
    if (op == PREFETCH || op == RESERVE) {
        w->generation = g;
        w->bytes = n;
        w->state = op == PREFETCH ? INPUT : RESERVED;
        if (op == PREFETCH) {
            memcpy(w->data, f->ddr + at, n);
            f->read_bytes += n;
        }
    } else {
        if (op == FLUSH) {
            memcpy(f->ddr + at, w->data, n);
            memset(f->valid + at, 1, n);
            f->write_bytes += n;
        }
        w->state = FREE;
    }
    return check(OK, 0);
}

static struct fw_result fabric_batch(void *context, struct fw_endpoint *ep, const uint8_t *records,
                                     unsigned count)
{
    (void)ep;
    (void)count;
    struct fw_instruction inst = decode(records);
    struct fw_check result = control(context, &inst);
    return (struct fw_result){result.code, result.code ? 0 : UINT16_MAX, result.detail, !result.code};
}

static struct fw_backend backend;

static int lab_init(void)
{
    memset(&bus, 0, sizeof bus);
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
    fw_init(&bus.control, 128, (struct fw_pool){0}, (struct fw_pool){0});
    return fw_hal_init(&board, &config) == FW_HAL_BOUND;
}

static size_t lab_frame(const uint8_t *request, size_t n, uint8_t *reply)
{
    if (n < 6)
        return 0;
    if (request[5] >= 128)
        return fw_dispatch(&bus.control, request, n, reply, &backend);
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
        if (address >= DDR_BYTES || n > DDR_BYTES - address || memchr(bus.valid + address, 0, n))
            return NULL;
        return bus.ddr + address;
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
