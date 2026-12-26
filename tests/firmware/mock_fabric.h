#ifndef SIANT_TEST_MOCK_FABRIC_H
#define SIANT_TEST_MOCK_FABRIC_H
/* Host test adapter, never linked into firmware. The only path between the
 * MCU and this mock DDR is a validated window lease through fw_port. */
#include "compute_internal.h"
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
    int fail_next;
    uint32_t read_bytes, write_bytes, loads, stores;
};

static struct fabric bus;
static struct fw_compute node;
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

static struct fw_check probe(void *context, const struct fw_transfer *t)
{
    struct fabric *f = context;
    if (!t->epoch || t->epoch != f->control.epoch || t->node != 0 || t->window >= WINDOWS)
        return check(WINDOW, t->window);
    struct window *w = f->w + t->window;
    if (w->state != (t->load ? INPUT : RESERVED) || t->generation != w->generation || t->bytes != w->bytes)
        return check(WINDOW, t->window);
    return check(OK, 0);
}

static struct fw_check start(void *context, const struct fw_transfer *t, uint8_t *data)
{
    struct fabric *f = context;
    TRY(probe(f, t));
    if (f->active)
        return check(IO, 1);
    f->w[t->window].state = t->load ? READING : WRITING;
    f->active = data;
    f->lease = t;
    return check(OK, 0);
}

static struct fw_check finish(void *context, const struct fw_transfer *t, int cancel)
{
    struct fabric *f = context;
    if (f->lease != t || !f->active)
        return check(IO, 2);
    struct window *w = f->w + t->window;
    uint8_t *local = f->active;
    f->active = NULL;
    f->lease = NULL;
    if (cancel || f->fail_next) {
        w->state = POISONED;
        f->fail_next = 0;
        return check(IO, 3);
    }
    if (t->load) {
        memcpy(local, w->data, t->bytes);
        f->loads += t->bytes;
        w->state = FREE;
    } else {
        memcpy(w->data, local, t->bytes);
        f->stores += t->bytes;
        w->state = OUTPUT;
    }
    return check(OK, 0);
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

static void lab_init(void)
{
    memset(&bus, 0, sizeof bus);
    memset(&node, 0, sizeof node);
    struct fw_port port = {&bus, probe, start, finish};
    backend = (struct fw_backend){&bus, 1, WINDOWS, WINDOW_BYTES, reset, fabric_batch};
    fw_init(&bus.control, 128, (struct fw_pool){0}, (struct fw_pool){0});
    fw_compute_init(&node, 0, (struct fw_pool){axi, aximap, sizeof axi},
                    (struct fw_pool){dtcm, dtcmmap, sizeof dtcm}, port);
}

static size_t lab_frame(const uint8_t *request, size_t n, uint8_t *reply)
{
    if (n < 6)
        return 0;
    if (request[5] >= 128)
        return fw_dispatch(&bus.control, request, n, reply, &backend);
    return fw_compute_request(&node, request, n, reply);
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
    struct fw_pool *local = pool(&node.ep, address);
    if (pos >= local->bytes || n > local->bytes - pos)
        return NULL;
    for (uint32_t j = pos; j < pos + n; ++j)
        if (!(local->valid[j / 8] & (1u << (j % 8))))
            return NULL;
    return local->data + pos;
}

#endif
