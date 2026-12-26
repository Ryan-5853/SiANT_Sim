/* Functional MCU engine. No DDR addresses or pointers outside the two local
 * pools enter its instruction interface. The port owns the window protocol. */
#include "compute_internal.h"
#include <string.h>

struct event {
    struct fw_region line;
    unsigned origin; /* instruction index + 1; zero denotes an empty slot */
};

struct preflight {
    struct fw_region writes[2 * FW_MAX_RECORDS];
    uint32_t windows[FW_MAX_RECORDS];
    unsigned written, used;
    struct event events[FW_EVENT_SLOTS];
    struct fw_query queries[FW_QUERY_SLOTS];
};

static int overlap(struct fw_region x, struct fw_region y)
{
    return x.bytes && y.bytes && x.address < y.address + y.bytes && y.address < x.address + x.bytes;
}

static struct fw_check conflict(struct fw_region x, struct fw_region y)
{
    return check(HAZARD, x.address > y.address ? x.address : y.address);
}

static int same(struct fw_region x, struct fw_region y)
{
    return x.address == y.address && x.bytes == y.bytes;
}

static struct fw_check accessible(struct fw_endpoint *ep, const struct preflight *p,
                                  struct fw_region r, int write, int owns)
{
    uint32_t id = r.address >> 24, pos = offset(r.address);
    if (id < 1 || id > 2 || pos >= ep->pools[id - 1].bytes || r.bytes > ep->pools[id - 1].bytes - pos)
        return check(RANGE, r.address);
    for (unsigned j = 0; j < FW_QUERY_SLOTS; ++j) {
        const struct fw_query *q = p->queries + j;
        if (!q->state)
            continue;
        struct fw_region state = {q->state, 4 * (q->dimension + 2)};
        struct fw_region query = {q->query, 4 * q->dimension};
        if (overlap(state, r) && !(owns && same(state, r)))
            return conflict(state, r);
        if (write && overlap(query, r))
            return conflict(query, r);
    }
    for (unsigned j = 0; j < FW_EVENT_SLOTS; ++j)
        if (p->events[j].origin && overlap(p->events[j].line, r))
            return conflict(p->events[j].line, r);
    return check(OK, 0);
}

static struct fw_check readable(struct fw_endpoint *ep, const struct preflight *p, struct fw_region r)
{
    const uint8_t *valid = pool(ep, r.address)->valid;
    uint32_t pos = r.address, end = r.address + r.bytes;
    while (pos < end) {
        uint32_t bit = offset(pos);
        if (valid[bit / 8] & (1u << (bit % 8))) {
            ++pos;
            continue;
        }
        uint32_t stop = pos;
        for (unsigned j = 0; j < p->written; ++j) {
            struct fw_region w = p->writes[j];
            if (w.address <= pos && w.address + w.bytes > stop)
                stop = w.address + w.bytes;
        }
        if (stop == pos)
            return check(HAZARD, pos);
        pos = stop;
    }
    return check(OK, 0);
}

static void validity(struct fw_endpoint *ep, struct fw_region r, int good)
{
    uint8_t *map = pool(ep, r.address)->valid;
    uint32_t pos = offset(r.address);
    for (uint32_t n = pos; n < pos + r.bytes; ++n) {
        uint8_t mask = (uint8_t)(1u << (n % 8));
        if (good)
            map[n / 8] |= mask;
        else
            map[n / 8] &= (uint8_t)~mask;
    }
}

static struct fw_check query_change(struct fw_query *queries, const struct fw_instruction *i, int commit)
{
    if (i->op != ATT_STEP && i->op != ATT_END)
        return check(OK, 0);
    const uint32_t *a = i->a;
    int step = i->op == ATT_STEP, first = step && i->flags;
    uint32_t address = a[step ? 0 : 1], dim = a[step ? 5 : 2];
    struct fw_query *active = NULL, *empty = NULL;
    for (unsigned j = 0; j < FW_QUERY_SLOTS; ++j) {
        if (!queries[j].state)
            empty = queries + j;
        else if (queries[j].state == address)
            active = queries + j;
    }
    if (first) {
        if (active)
            return check(HAZARD, address);
        if (!empty)
            return check(RANGE, address);
        if (commit)
            *empty = (struct fw_query){address, a[1], dim, a[6]};
    } else {
        if (!active || active->dimension != dim ||
            (step && (active->query != a[1] || active->alpha != a[6])))
            return check(HAZARD, address);
        if (commit && !step)
            *active = (struct fw_query){0};
    }
    return check(OK, 0);
}

static struct fw_check validate_kernel(struct fw_endpoint *ep, struct preflight *p,
                                       const struct fw_instruction *i)
{
    struct fw_layout l;
    TRY(fw_layout(i, &l));
    TRY(query_change(p->queries, i, 0));
    for (unsigned j = 0; j < 4; ++j) {
        if (!l.regions[j].bytes)
            continue;
        int owns = (i->op == ATT_STEP && j == 0) || (i->op == ATT_END && j == 1);
        TRY(accessible(ep, p, l.regions[j], l.writes & (1u << j), owns));
    }
    if (i->op == DEQUANTIZE)
        for (unsigned j = 1; j < 4; ++j)
            if (l.regions[j].bytes)
                TRY(readable(ep, p, l.regions[j]));
    for (unsigned j = 0; j < 4; ++j) {
        struct fw_region r = l.regions[j];
        if (!r.bytes)
            continue;
        for (unsigned k = 0; k < j; ++k) {
            struct fw_region other = l.regions[k];
            if (!overlap(r, other) || (!k && same(r, other) && (l.inplace & (1u << j))))
                continue;
            if (i->op == QUANTIZE || (l.writes & ((1u << j) | (1u << k))))
                return conflict(r, other);
        }
        if (!(l.reads & (1u << j)) || i->op == DEQUANTIZE || (!j && i->op <= GEMM))
            continue;
        if (i->op == SOFTMAX && j == 1) {
            r.bytes = i->a[4] * 4;
            for (uint32_t row = 0; r.bytes && row < i->a[2]; ++row) {
                TRY(readable(ep, p, r));
                r.address += 4 * i->a[3];
            }
        } else {
            TRY(readable(ep, p, r));
        }
    }
    if (i->op <= GEMM && i->flags)
        TRY(readable(ep, p, l.regions[0]));
    TRY(query_change(p->queries, i, 1));
    for (unsigned j = 0; j < 4; ++j)
        if (l.writes & (1u << j))
            p->writes[p->written++] = l.regions[j];
    return check(OK, 0);
}

static int transfer(unsigned op)
{
    return op == LOAD || op == STORE || op == LOAD_ASYNC || op == STORE_ASYNC;
}

static struct fw_transfer ticket(const struct fw_endpoint *ep, const struct fw_instruction *i)
{
    return (struct fw_transfer){ep->epoch, ep->next_seq, i->a[1], i->a[2], i->a[3],
                                ep->node_id, i->op == LOAD || i->op == LOAD_ASYNC};
}

static struct fw_check validate(struct fw_compute *node, struct preflight *p, const struct fw_instruction *i,
                                unsigned index, unsigned count)
{
    struct fw_endpoint *ep = &node->ep;
    const uint32_t *a = i->a;
    unsigned op = i->op;
    int dma = transfer(op), async = op == LOAD_ASYNC || op == STORE_ASYNC;
    if (op >= DOT)
        return validate_kernel(ep, p, i);
    if (op > SIGNAL && op != COPY && op != FILL && !dma)
        return check(OPCODE, op);
    if (dma && (!node->port.probe || !node->port.start || !node->port.finish))
        return check(OPCODE, op);
    if (i->fmt)
        return check(FORMAT, 1);
    unsigned used = dma ? (async ? 5 : 4) : op <= REPORT ? 0 : op <= SIGNAL ? 1 : 3;
    TRY(fields(i, used, 0));
    if (op == RESET || op == REPORT || (op == HALT && index + 1 != count))
        return check(STATE, ep->state);
    if (dma && !a[3])
        return check(SHAPE, 3);
    if (op == WAIT || op == SIGNAL || async) {
        unsigned slot = a[async ? 4 : 0];
        if (!slot || slot > FW_EVENT_SLOTS)
            return check(EVENT, slot);
        struct event *event = &p->events[slot - 1];
        if (!!event->origin != (op == WAIT))
            return check(EVENT, slot);
        *event = (struct event){.origin = op == WAIT ? 0 : index + 1};
    }
    if (op == FILL || op == COPY) {
        struct fw_region dst = {a[0], op == FILL ? a[1] : a[2]};
        if (!dst.bytes || (op == FILL && a[2] > 255))
            return check(SHAPE, op == FILL && !a[1] ? 1 : 2);
        TRY(accessible(ep, p, dst, 1, 0));
        if (op == COPY) {
            struct fw_region src = {a[1], a[2]};
            TRY(accessible(ep, p, src, 0, 0));
            if (overlap(dst, src))
                return conflict(dst, src);
            TRY(readable(ep, p, src));
        }
        p->writes[p->written++] = dst;
    } else if (dma) {
        struct fw_transfer t = ticket(ep, i);
        struct fw_region local = {a[0], a[3]};
        if (a[0] >> 24 != 1)
            return check(RANGE, a[0]);
        if (a[0] % 32)
            return check(ALIGN, 32);
        TRY(accessible(ep, p, local, t.load, 0));
        struct fw_region line = {a[0], (a[3] + 31u) & ~31u};
        if (line.bytes > ep->pools[0].bytes - offset(a[0]))
            return check(RANGE, a[0]);
        if (!t.load)
            TRY(readable(ep, p, local));
        TRY(node->port.probe(node->port.context, &t));
        for (unsigned j = 0; j < p->used; ++j)
            if (p->windows[j] == t.window)
                return check(WINDOW, t.window);
        p->windows[p->used++] = t.window;
        if (t.load)
            p->writes[p->written++] = local;
        if (async)
            p->events[a[4] - 1].line = line;
    }
    return check(OK, 0);
}

struct pending {
    struct fw_transfer t;
    struct fw_region local;
    unsigned index, event;
    int active;
};

static struct fw_check complete(struct fw_compute *node, struct pending *pending, int cancel)
{
    struct fw_check result = node->port.finish(node->port.context, &pending->t, cancel);
    if (pending->t.load)
        validity(&node->ep, pending->local, !result.code && !cancel);
    pending->active = 0;
    return result;
}

static struct fw_check local_op(struct fw_compute *node, const struct fw_instruction *i)
{
    struct fw_endpoint *ep = &node->ep;
    if (i->op == COPY || i->op == FILL) {
        struct fw_region dst = {i->a[0], i->a[i->op == COPY ? 2 : 1]};
        uint8_t *out = data_at(ep, dst.address);
        if (i->op == COPY)
            memcpy(out, data_at(ep, i->a[1]), dst.bytes);
        else
            memset(out, (int)i->a[2], dst.bytes);
        validity(ep, dst, 1);
    } else if (i->op >= DOT) {
        struct fw_layout l;
        TRY(fw_layout(i, &l));
        struct fw_check result = fw_kernel(ep, i);
        for (unsigned j = 0; j < 4; ++j)
            if (l.writes & (1u << j))
                validity(ep, l.regions[j], result.code == OK);
        if (result.code)
            return result;
        TRY(query_change(node->queries, i, 1));
    }
    return check(OK, 0);
}

static struct fw_result execute(struct fw_compute *node, const uint8_t *raw, unsigned count)
{
    struct fw_endpoint *ep = &node->ep;
    struct pending pending = {0};
    ep->state = FW_RUNNING;
    for (unsigned j = 0; j < count; ++j) {
        struct fw_instruction i = decode(raw + 32 * j);
        int dma = transfer(i.op);
        struct fw_check result = {OK, 0};
        /* A completed async DMA releases the channel. Its local cache lines
         * stay inaccessible until WAIT, as proved by the earlier validation. */
        if (pending.active && (dma || (i.op == WAIT && pending.event == i.a[0]))) {
            result = complete(node, &pending, 0);
            if (result.code) {
                ep->state = FW_FAULT;
                return (struct fw_result){result.code, pending.index, result.detail, pending.index};
            }
        }
        if (dma) {
            pending.t = ticket(ep, &i);
            pending.local = (struct fw_region){i.a[0], i.a[3]};
            pending.index = j;
            pending.event = i.a[4];
            result = node->port.start(node->port.context, &pending.t, data_at(ep, i.a[0]));
            if (result.code && pending.t.load)
                validity(ep, pending.local, 0);
            if (!result.code) {
                pending.active = 1;
                if (!pending.event)
                    result = complete(node, &pending, 0);
            }
        } else {
            result = local_op(node, &i);
        }
        if (result.code) {
            unsigned completed = pending.active ? pending.index : j;
            if (pending.active)
                (void)complete(node, &pending, 1);
            ep->state = FW_FAULT;
            return (struct fw_result){result.code, j, result.detail, completed};
        }
        ep->executions++;
        if (i.op == HALT)
            ep->state = FW_HALTED;
    }
    if (ep->state == FW_RUNNING)
        ep->state = FW_READY;
    return (struct fw_result){OK, UINT16_MAX, 0, count};
}

static struct fw_result batch(void *context, struct fw_endpoint *ep, const uint8_t *raw, unsigned count)
{
    struct fw_compute *node = context;
    struct preflight p = {0};
    (void)ep;
    memcpy(p.queries, node->queries, sizeof p.queries);
    for (unsigned j = 0; j < count; ++j) {
        struct fw_instruction i = decode(raw + 32 * j);
        struct fw_check result = validate(node, &p, &i, j, count);
        if (result.code)
            return (struct fw_result){result.code, j, result.detail, 0};
    }
    for (unsigned j = 0; j < FW_EVENT_SLOTS; ++j)
        if (p.events[j].origin)
            return (struct fw_result){EVENT, p.events[j].origin - 1, j + 1, 0};
    return execute(node, raw, count);
}

static void clear_queries(void *context, uint32_t epoch)
{
    struct fw_compute *node = context;
    (void)epoch;
    memset(node->queries, 0, sizeof node->queries);
}

void fw_compute_init(struct fw_compute *node, uint8_t node_id, struct fw_pool axi,
                     struct fw_pool dtcm, struct fw_port port)
{
    fw_init(&node->ep, node_id, axi, dtcm);
    node->port = port;
    clear_queries(node, 0);
}

struct fw_backend fw_compute_backend(struct fw_compute *node)
{
    return (struct fw_backend){node, FW_MAX_RECORDS, node->ep.pools[0].bytes, node->ep.pools[1].bytes,
                               clear_queries, batch};
}

size_t fw_compute_request(struct fw_compute *node, const uint8_t *data, size_t length,
                          uint8_t reply[FW_REPLY_BYTES])
{
    struct fw_backend backend = fw_compute_backend(node);
    return fw_dispatch(&node->ep, data, length, reply, &backend);
}
