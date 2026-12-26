/* Functional multi-node replay only. Each MCU enters through fw_stream / fw_hal,
 * each controller through fw_dispatch. No transient host pointer is a device
 * address. Exported calls are local ctypes bindings for the Python test reader. */
#include "mock_windows.h"
#include <stdlib.h>

struct span {
    uint64_t address, bytes;
    uint32_t writable;
};

struct object {
    struct span extent;
    uint8_t *data, *valid;
    uint64_t seeded;
};

struct pair {
    struct fw_hal mcu;
    struct fw_endpoint controller;
    uint8_t *pools, *maps;
};

struct cluster {
    struct fabric fabric;
    struct fw_backend backend;
    struct pair *pairs;
    uint32_t nodes;
    struct object *objects;
    size_t count;
    uint64_t unseeded;
    struct span *locals;
    size_t local_count;
    /* Private local scratch for optional emulator-to-window transfers. */
    struct fw_transfer external;
    uint8_t staging[WINDOW_BYTES];
};

/* Extents have been checked for overlaps at construction. Reject even a
 * one-byte crossing between adjacent objects or into allocation padding. */
static struct object *lookup(struct cluster *c, uint64_t address, uint32_t n)
{
    size_t begin = 0, end = c->count;
    while (begin < end) {
        size_t mid = begin + (end - begin) / 2;
        struct object *o = c->objects + mid;
        if (address < o->extent.address)
            end = mid;
        else if (address - o->extent.address >= o->extent.bytes)
            begin = mid + 1;
        else
            return n && n <= o->extent.bytes - (address - o->extent.address) ? o : NULL;
    }
    return NULL;
}

static void invalidate(void *context)
{
    struct cluster *c = context;
    for (size_t j = 0; j < c->count; ++j) {
        struct object *o = &c->objects[j];
        if (o->valid)
            memset(o->valid, 0, o->extent.bytes);
    }
}

static struct fw_check move(void *context, uint64_t address, uint8_t *data, uint32_t n, int write)
{
    struct object *o = lookup(context, address, n);
    if (!o || (write && !o->extent.writable))
        return check(RANGE, (uint32_t)address);
    size_t at = address - o->extent.address;
    if (write) {
        memcpy(o->data + at, data, n);
        memset(o->valid + at, 1, n);
    } else {
        if (o->valid) {
            const uint8_t *bad = memchr(o->valid + at, 0, n);
            if (bad)
                return check(HAZARD, (uint32_t)(o->extent.address + (bad - o->valid)));
        } else if (at + n > o->seeded) {
            return check(HAZARD, (uint32_t)(at > o->seeded ? address : o->extent.address + o->seeded));
        }
        memcpy(data, o->data + at, n);
    }
    return check(OK, 0);
}

void replay_destroy(struct cluster *c)
{
    if (!c)
        return;
    for (size_t j = 0; j < c->count; ++j) {
        free(c->objects[j].data);
        free(c->objects[j].valid);
    }
    for (uint32_t j = 0; j < c->nodes; ++j) {
        free(c->pairs[j].pools);
        free(c->pairs[j].maps);
    }
    free(c->objects);
    free(c->pairs);
    free(c->fabric.w);
    free(c->locals);
    free(c);
}

/* Sorted, disjoint spans. Virtual DDR can be sparse. Bound actual storage,
 * including the per-byte validity map for writable objects, to 1 GiB. */
static int allocate_ddr(struct cluster *c, uint64_t capacity, const struct span *spans, size_t count)
{
    uint64_t last = 0, budget = UINT64_C(1) << 30;
    c->objects = calloc(count, sizeof *c->objects);
    if (!c->objects)
        return 0;
    c->count = count;
    for (size_t j = 0; j < count; ++j) {
        struct span s = spans[j];
        if (s.writable > 1 || s.address < last || !s.bytes || s.bytes > capacity ||
            s.address > capacity - s.bytes || s.bytes > budget / (1 + s.writable))
            return 0;
        last = s.address + s.bytes;
        budget -= s.bytes * (1 + s.writable);
        struct object *o = c->objects + j;
        o->extent = s;
        o->data = malloc(s.bytes);
        if (s.writable)
            o->valid = calloc(s.bytes, 1);
        else
            c->unseeded += s.bytes;
        if (!o->data || (s.writable && !o->valid))
            return 0;
    }
    return 1;
}

struct cluster *replay_create(uint32_t nodes, uint32_t axi, uint32_t dtcm, uint32_t windows,
                              uint32_t window_bytes, uint64_t capacity, const struct span *ddr,
                              size_t count, const struct span *locals, size_t local_count)
{
    if (!nodes || nodes > 32 || !windows || windows > 64 || !window_bytes || window_bytes > WINDOW_BYTES ||
        !axi || !dtcm || (axi | dtcm) % 32 || axi > 262144 || dtcm > 98304 || !count ||
        count > 65536 || !ddr || local_count > 4096 || (local_count && !locals))
        return NULL;
    struct cluster *c = calloc(1, sizeof *c);
    if (!c)
        return NULL;
    if (local_count) {
        c->locals = calloc(local_count, sizeof *c->locals);
        if (!c->locals)
            goto fail;
        c->local_count = local_count;
        uint64_t end = 0;
        for (size_t j = 0; j < local_count; ++j) {
            struct span s = locals[j];
            uint64_t id = s.address >> 24, size = id == 1 ? axi : id == 2 ? dtcm : 0;
            if (s.address < end || !s.bytes || s.bytes > size || offset((uint32_t)s.address) > size - s.bytes)
                goto fail;
            end = s.address + s.bytes;
            c->locals[j] = s;
        }
    }
    if (!allocate_ddr(c, capacity, ddr, count))
        goto fail;
    c->fabric = (struct fabric){.windows = windows, .window_bytes = window_bytes,
                                .storage = c, .invalidate = invalidate, .move = move};
    c->fabric.w = calloc(windows, sizeof *c->fabric.w);
    c->pairs = calloc(nodes, sizeof *c->pairs);
    if (!c->fabric.w || !c->pairs)
        goto fail;
    c->nodes = nodes;
    c->backend = (struct fw_backend){&c->fabric, 1, windows, window_bytes, reset, fabric_batch};
    for (uint32_t node = 0; node < nodes; ++node) {
        struct pair *p = c->pairs + node;
        p->pools = aligned_alloc(32, axi + dtcm);
        p->maps = calloc((axi + dtcm) / 8, 1);
        if (!p->pools || !p->maps)
            goto fail;
        const struct fw_hal_config config = {
            .node_id = node,
            .axi = {p->pools, p->maps, axi}, .dtcm = {p->pools + axi, p->maps + axi / 8, dtcm},
            .axi_map_bytes = axi / 8, .dtcm_map_bytes = dtcm / 8,
            .windows = windows, .window_bytes = window_bytes,
            .segment_bytes = window_bytes < 4096 ? window_bytes : 4096,
            .dma_timeout_ms = 20, .frame_timeout_ms = 10, .cache_mode = FW_MEMORY_WRITE_BACK,
            .ops = {&c->fabric, clock_ms, probe, acquire, submit, drain, release, cache}
        };
        if (fw_hal_init(&p->mcu, &config) != FW_HAL_BOUND)
            goto fail;
        fw_init(&p->controller, 128 + node, (struct fw_pool){0}, (struct fw_pool){0});
    }
    return c;
fail:
    replay_destroy(c);
    return NULL;
}

static int joined(const struct cluster *c)
{
    if (!c->fabric.epoch)
        return 0;
    for (uint32_t j = 0; j < c->nodes; ++j)
        if (c->pairs[j].controller.epoch != c->fabric.epoch ||
            c->pairs[j].mcu.node.ep.epoch != c->fabric.epoch)
            return 0;
    return 1;
}

/* W loads the initial image once, in ascending chunks per read-only object.
 * Mutable state can only originate from STORE followed by FLUSH. */
int replay_seed(struct cluster *c, uint64_t address, const uint8_t *data, uint32_t n)
{
    if (!c || !data || n > WINDOW_BYTES || !joined(c))
        return 0;
    struct object *o = lookup(c, address, n);
    if (!o || o->extent.writable || address - o->extent.address != o->seeded)
        return 0;
    memcpy(o->data + o->seeded, data, n);
    o->seeded += n;
    c->unseeded -= n;
    return 1;
}

int replay_idle(const struct cluster *c)
{
    if (!c || c->unseeded || !joined(c) || c->fabric.active || c->fabric.lease)
        return 0;
    for (uint32_t j = 0; j < c->fabric.windows; ++j)
        if (c->fabric.w[j].state != FREE)
            return 0;
    for (uint32_t j = 0; j < c->nodes; ++j) {
        const struct fw_hal *h = &c->pairs[j].mcu;
        if (h->rx.used || h->lease || h->node.ep.state == FW_FAULT)
            return 0;
        for (unsigned k = 0; k < FW_QUERY_SLOTS; ++k)
            if (h->node.queries[k].state)
                return 0;
    }
    return 1;
}

int replay_observe(struct cluster *c, uint64_t address, uint8_t *data, uint32_t n)
{
    if (!data || n > WINDOW_BYTES || !replay_idle(c))
        return 0;
    struct object *o = lookup(c, address, n);
    return o && o->extent.writable && !move(c, address, data, n, 0).code;
}

static int mapped(const struct cluster *c, uint32_t address, uint32_t bytes)
{
    for (size_t j = 0; j < c->local_count; ++j) {
        struct span s = c->locals[j];
        if (address < s.address)
            break;
        if (bytes <= s.bytes && address - s.address <= s.bytes - bytes)
            return 1;
    }
    return 0;
}

/* Optional independent plan audit, never substituted for MCU preflight. */
static int fits(const struct cluster *c, struct fw_instruction inst)
{
    const uint32_t *a = inst.a;
    switch (inst.op) {
    case FILL: return mapped(c, a[0], a[1]);
    case COPY: return mapped(c, a[0], a[2]) && mapped(c, a[1], a[2]);
    case LOAD: case LOAD_ASYNC: case STORE: case STORE_ASYNC:
        return mapped(c, a[0], a[3]);
    default:
        if (inst.op >= DOT) {
            struct fw_layout l;
            if (!fw_layout(&inst, &l).code)
                for (unsigned j = 0; j < 4; ++j)
                    if (l.regions[j].bytes && !mapped(c, l.regions[j].address, l.regions[j].bytes))
                        return 0;
        }
        return 1;
    }
}

/* Structural and optional local-plan checks shared with the CPU model. */
int replay_validate(const struct cluster *c, const uint8_t *request, size_t n)
{
    if (!c || c->fabric.lease || !request || n < 52 || n > FW_REQUEST_BYTES ||
        n != 20 + 32u * (request[6] | (unsigned)request[7] << 8) ||
        word(request + n - 4) != fw_crc32(request, n - 4))
        return -1;
    uint8_t node = request[5] & 0x7f;
    if (node >= c->nodes || request[0] != 'S' || request[1] != 'A')
        return -1;
    if (request[16] == RESET) {
        if (word(request + 8) < c->fabric.epoch)
            return -2;
    } else if (request[16] != REPORT && (c->unseeded || !joined(c))) {
        return -2;
    }
    if (request[5] < 128 && c->local_count)
        for (size_t j = 0; j < request[6]; ++j)
            if (!fits(c, decode(request + 16 + 32 * j)))
                return -100 - (int)j;
    return 0;
}

/* A negative result denotes an input/plan error. Zero denotes a drop. */
int replay_frame(struct cluster *c, const uint8_t *request, size_t n, uint8_t *reply)
{
    if (!reply)
        return -1;
    int status = replay_validate(c, request, n);
    if (status)
        return status;
    struct pair *p = c->pairs + (request[5] & 0x7fu);
    if (request[5] >= 128)
        return (int)fw_dispatch(&p->controller, request, n, reply, &c->backend);
    for (size_t j = 0; j < n; ++j) {
        fw_stream_push(&p->mcu.rx, request[j], c->fabric.now);
        size_t got = fw_hal_take(&p->mcu, reply);
        if (got)
            return j + 1 == n ? (int)got : -1;
    }
    return 0;
}

void replay_stats(const struct cluster *c, uint64_t out[6])
{
    const struct fabric *f = &c->fabric;
    out[0] = f->read_bytes;
    out[1] = f->write_bytes;
    out[2] = f->loads;
    out[3] = f->stores;
    out[4] = f->commits;
    out[5] = f->drains;
}

/* Test-only peer callbacks for the external Cortex-M model. The arguments
 * mirror fw_ospi_peer calls in the current process. No new device command,
 * serialized protocol or emulated MCU pointer crosses the boundary. */
int replay_ticket(struct cluster *c, uint32_t action, uint32_t commit, uint32_t epoch,
                  uint32_t seq, uint32_t window, uint32_t generation, uint32_t bytes,
                  uint32_t node, uint32_t load)
{
    if (!c || !joined(c) || c->unseeded || node >= c->nodes || load > 1 || !seq || !bytes ||
        bytes > WINDOW_BYTES || commit > (uint32_t)(action == 2))
        return FW_IO_STALE;
    struct fw_transfer t = {epoch, seq, window, generation, bytes, (uint8_t)node, (uint8_t)load};
    struct fabric *f = &c->fabric;
    if (!action)
        return probe(f, &t);
    if (action == 1) {
        if (f->lease || f->active)
            return FW_IO_BUSY;
        c->external = t;
        enum fw_io_status result = acquire(f, &c->external);
        if (!result)
            cache(f, FW_BARRIER, c->staging, t.bytes);
        return result;
    }
    const struct fw_transfer *a = f->lease;
    if (action != 2 || a != &c->external || t.epoch != a->epoch || t.seq != a->seq ||
        t.window != a->window || t.generation != a->generation || t.bytes != a->bytes ||
        t.node != a->node || t.load != a->load)
        return FW_IO_STALE;
    cache(f, FW_BARRIER, c->staging, t.bytes);
    return release(f, a, (int)commit);
}

/* Submit only the portion requested by the actual modeled MDMA registers.
 * DATA is the current segment, never DDR or a pointer to the model's AXI. */
int replay_segment(struct cluster *c, uint32_t node, uint32_t window, uint32_t load,
                   uint32_t offset, uint8_t *data, uint32_t bytes)
{
    if (!c || !data || !bytes)
        return FW_IO_ADDRESS;
    struct fabric *f = &c->fabric;
    const struct fw_transfer *t = f->lease;
    if (t != &c->external || node != t->node || window != t->window || load != t->load ||
        offset != f->offset || offset >= t->bytes || bytes > t->bytes - offset)
        return FW_IO_STALE;
    uint8_t *local = c->staging + offset;
    if (!load)
        memcpy(local, data, bytes);
    enum fw_io_status result = submit(f, t, offset, local, bytes);
    if (result)
        return result;
    uint32_t moved = 0;
    result = drain(f, 1, 0, &moved);
    if (result)
        return result;
    if (moved != bytes)
        return FW_IO_SHORT;
    if (load)
        memcpy(data, local, bytes);
    return FW_IO_OK;
}
