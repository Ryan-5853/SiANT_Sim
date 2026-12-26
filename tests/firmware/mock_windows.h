#ifndef SIANT_TEST_MOCK_WINDOWS_H
#define SIANT_TEST_MOCK_WINDOWS_H
/* Host/MPS2 test adapter, never linked into the board image. The only path between the
 * MCU and this mock DDR is a validated window lease through fw_port. */
#include "compute_internal.h"
#include "port_hal.h"
#include <string.h>

enum { WINDOW_BYTES = 65536 };
enum { PREFETCH = 0x80, RESERVE, FLUSH, DROP };
enum state { FREE, INPUT, RESERVED, OUTPUT, READING, WRITING, POISONED };

struct window {
    uint32_t generation, bytes;
    enum state state;
    uint8_t owner;
    uint8_t data[WINDOW_BYTES];
};

struct fabric {
    uint32_t epoch, windows, window_bytes;
    struct window *w;
    void *storage;
    void (*invalidate)(void *);
    struct fw_check (*move)(void *, uint64_t, uint8_t *, uint32_t, int);
    uint8_t *active;
    const struct fw_transfer *lease;
    int fail_next, fail_commit;
    uint32_t now, delay_ms, submit_delay_ms, fail_submit, short_segment;
    uint32_t sent, segment, offset, drains, cancels, commits, quarantines;
    uint32_t maintenance, cache_bytes;
    enum fw_cache_op ops[4];
    uint8_t *cache_address;
    uint64_t read_bytes, write_bytes, loads, stores;
};

static void reset(void *context, uint32_t epoch)
{
    struct fabric *f = context;
    if (epoch <= f->epoch)
        return; /* More than one control queue may join the same epoch. */
    f->epoch = epoch;
    f->invalidate(f->storage);
    memset(f->w, 0, f->windows * sizeof *f->w);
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
    if (!t->epoch || t->epoch != f->epoch || t->window >= f->windows)
        return FW_IO_STALE;
    struct window *w = f->w + t->window;
    if (t->node != w->owner || w->state != (t->load ? INPUT : RESERVED) || t->generation != w->generation || t->bytes != w->bytes)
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

static struct fw_check control(struct fabric *f, const struct fw_endpoint *ep,
                                const struct fw_instruction *i)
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
    uint8_t owner = ep->node_id - 128;
    if (!f->epoch || ep->epoch != f->epoch || owner >= 32 || id >= f->windows || !g)
        return check(WINDOW, id);
    struct window *w = f->w + id;
    if (op == PREFETCH || op == RESERVE) {
        if (w->state != FREE || g != w->generation + 1 || n > f->window_bytes)
            return check(WINDOW, id);
    } else {
        if (w->owner != owner || w->generation != g || (op == FLUSH && (w->state != OUTPUT || n != w->bytes)) ||
            (op == DROP && w->state != INPUT && w->state != RESERVED && w->state != OUTPUT))
            return check(WINDOW, id);
    }
    if (op == PREFETCH || op == FLUSH) {
        uint64_t address = (uint64_t)i->a[3] << 32 | at;
        TRY(f->move(f->storage, address, w->data, n, op == FLUSH));
    }
    if (op == PREFETCH || op == RESERVE) {
        w->owner = owner;
        w->generation = g;
        w->bytes = n;
        w->state = op == PREFETCH ? INPUT : RESERVED;
        if (op == PREFETCH)
            f->read_bytes += n;
    } else {
        if (op == FLUSH)
            f->write_bytes += n;
        w->state = FREE;
    }
    return check(OK, 0);
}

static struct fw_result fabric_batch(void *context, struct fw_endpoint *ep, const uint8_t *records,
                                     unsigned count)
{
    (void)count;
    struct fw_instruction inst = decode(records);
    struct fw_check result = control(context, ep, &inst);
    return (struct fw_result){result.code, result.code ? 0 : UINT16_MAX, result.detail, !result.code};
}

#endif
