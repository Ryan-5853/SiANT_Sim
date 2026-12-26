/* Isolated CPU measurements. The scalar reference, input/setup, cache state
 * declarations and result verification all live outside the timed bracket. */
#include "bench.h"
#include "dot.h"
#include <string.h>

#define COUNT(a) (sizeof(a) / sizeof((a)[0]))
static const uint32_t lengths[] = {5, 32, 129};
static const uint32_t volumes[] = {32, 128, 512, 1024, 4096, 8192};
static const struct variant { uint8_t op, fmt; } variants[] = {
    {DOT, F32}, {DOT, I8}, {GEMV, F32}, {GEMV, I8}, {GEMM, F32}, {GEMM, I8},
    {ADD, F32}, {ADD, I32}, {MUL, F32}, {SCALE, F32}, {RMSNORM, F32}, {SOFTMAX, F32},
    {SILU, F32}, {ROPE, F32}, {QUANTIZE, I8}, {DEQUANTIZE, I8}, {DEQUANTIZE, I32},
    {ATT_STEP, F32}, {ATT_END, F32}, {UNPACK4, I4}
};

enum {
    AXI_ADDR = 0x01000000, DTCM_ADDR = 0x02000000, SLOT = FW_BENCH_POOL_BYTES / 4,
    MEMORY_CASES = 2 * 3 * COUNT(volumes), VARIANTS = 2 * COUNT(variants) + 1,
    PREPARED = 0x53414231
};

unsigned fw_bench_count(void)
{
    return 2 + MEMORY_CASES + 3 * COUNT(lengths) * VARIANTS;
}

static void traffic(struct fw_bench_case *spec, uint32_t address, uint32_t n)
{
    if (address >> 24 == 1)
        spec->axi_bytes += n;
    else
        spec->dtcm_bytes += n;
}

/* Synthetic-v0.1 reference features, independent of sample readings. */
static int instruction_case(struct fw_bench *b, unsigned index)
{
    struct fw_bench_case *s = &b->spec;
    struct fw_instruction *i = &s->inst;
    unsigned group = index / VARIANTS;
    unsigned placement = group / COUNT(lengths);
    uint32_t n = lengths[group % COUNT(lengths)];
    unsigned kind = index % VARIANTS;
    struct variant variant = kind == VARIANTS - 1 ? (struct variant){DOT, I8} : variants[kind / 2];
    s->scope = kind == VARIANTS - 1 ? FW_DSP : kind % 2 ? FW_DISPATCH : FW_KERNEL;
    i->op = variant.op;
    i->fmt = variant.fmt;
    /* AXI, DTCM, then mixed placement (destination and secondary input
     * in DTCM, primary and fourth inputs in AXI). */
    uint32_t p = placement ? DTCM_ADDR : AXI_ADDR;
    uint32_t q = placement == 1 ? DTCM_ADDR : AXI_ADDR;
    uint32_t *a = i->a;
    a[0] = p;
    a[1] = q + SLOT;
    a[2] = p + 2 * SLOT;
    uint32_t base = 0;
    switch (i->op) {
    case DOT: case GEMV: case GEMM: {
        uint32_t rows = i->op == DOT ? 1 : 4;
        uint32_t cols = i->op == GEMM ? 2 : 1;
        a[3] = i->op == DOT ? n : rows;
        a[4] = i->op == DOT ? 0 : i->op == GEMV ? n : cols;
        a[5] = i->op == GEMM ? n : 0;
        base = rows * cols * n * (i->fmt == I8 ? 2 : 3);
        break;
    }
    case ADD: case MUL: a[3] = n; base = 2 * n; break;
    case SCALE: a[2] = n; a[3] = 0x3f000000; base = 2 * n; break;
    case SILU: a[2] = n; base = 40 * n; break;
    case RMSNORM: a[3] = 2; a[4] = n; a[5] = 0x35800000; base = 10 * n + 48; break;
    case SOFTMAX: a[2] = 2; a[3] = n; a[4] = n - 1; base = 80 * (n - 1) + 2 * n; break;
    case ROPE: a[3] = 2; a[4] = n; a[5] = n & ~1u; base = 16 * (n / 2); break;
    case QUANTIZE: a[3] = 2; a[4] = n; base = 20 * n; break;
    case DEQUANTIZE:
        a[3] = 2; a[4] = n; a[5] = i->fmt == I8 ? 0 : q + 3 * SLOT;
        base = 8 * n;
        break;
    case ATT_STEP:
        i->flags = FIRST;
        a[3] = q + 3 * SLOT; a[4] = 3; a[5] = n; a[6] = 0x3e000000;
        base = 3 * (8 * n + 80);
        break;
    case ATT_END: a[2] = n; base = 2 * n; break;
    case UNPACK4: a[2] = 2; a[3] = n; base = 6 * n; break;
    default: return 0;
    }
    s->arithmetic_base_cycles = base;
    if (fw_layout(i, &b->layout).code)
        return 0;
    uint32_t result_bytes = 0;
    for (unsigned j = 0; j < 4; ++j) {
        struct fw_region r = b->layout.regions[j];
        if (!r.bytes)
            continue;
        if (r.bytes > SLOT || !(r.address >> 24) || r.address >> 24 > 2 ||
            offset(r.address) != j * SLOT)
            return 0;
        if (b->layout.reads & (1u << j))
            traffic(s, r.address, i->op == SOFTMAX ? 16 * (n - 1) : r.bytes);
        if (b->layout.writes & (1u << j)) {
            result_bytes += r.bytes;
            traffic(s, r.address, r.bytes);
        }
    }
    if (i->op == RMSNORM || i->op == QUANTIZE)
        traffic(s, a[1], 8 * n);
    if (i->op == SOFTMAX)
        traffic(s, a[0], 16 * (n - 1));
    return result_bytes && result_bytes <= sizeof b->expected;
}

static void le32(uint8_t *p, uint32_t value)
{
    for (unsigned j = 0; j < 4; ++j)
        p[j] = (uint8_t)(value >> (8 * j));
}

static void make_frame(struct fw_bench *b, struct fw_instruction i)
{
    uint8_t *r = b->request;
    unsigned count = i.op == NOP && b->nops ? b->nops : 1;
    b->request_bytes = 20 + 32 * count;
    memset(r, 0, b->request_bytes);
    r[0] = 'S'; r[1] = 'A'; r[3] = 1; r[4] = 1; r[6] = (uint8_t)count;
    le32(r + 8, i.op == RESET ? b->node.ep.epoch + 1 : b->node.ep.epoch);
    le32(r + 12, i.op == RESET ? 0 : b->node.ep.next_seq);
    r[16] = i.op; r[17] = i.fmt; r[18] = i.flags;
    for (unsigned j = 0; j < 7; ++j)
        le32(r + 20 + 4 * j, i.a[j]);
    le32(r + b->request_bytes - 4, fw_crc32(r, b->request_bytes - 4));
}

static int dispatch(void *context)
{
    struct fw_bench *b = context;
    b->received = fw_compute_request(&b->node, b->request, b->request_bytes, b->reply);
    return 1;
}

static int accepted(const struct fw_bench *b)
{
    const uint8_t *r = b->reply;
    return b->received == FW_REPLY_BYTES && r[4] == 0x81 && word(r + 16) == 0xffff0000u &&
           word(r + 20) == b->request[6] && word(r + 48) == fw_crc32(r, 48) &&
           !memcmp(r + 8, b->request + 8, 8);
}

static int reset_node(struct fw_bench *b)
{
    make_frame(b, (struct fw_instruction){.op = RESET});
    dispatch(b);
    if (!accepted(b))
        return 0;
    /* The benchmark owns the preloaded local scratch. No DMA or hidden
     * runtime allocation is used by the timed instructions. */
    for (unsigned k = 0; k < 2; ++k)
        memset(b->node.ep.pools[k].valid, 0xff, FW_BENCH_POOL_BYTES / 8);
    return 1;
}

static int prelude(struct fw_bench *b)
{
    const struct fw_instruction *i = &b->spec.inst;
    if ((i->op == ATT_STEP || i->op == ATT_END) && !reset_node(b))
        return 0;
    if (i->op == ATT_END) {
        struct fw_instruction open = {ATT_STEP, F32, FIRST, 0,
            {i->a[1], i->a[0] + 2 * SLOT, i->a[1] + 2 * SLOT, i->a[1] + 2 * SLOT,
             1, i->a[2], 0x3e000000}};
        make_frame(b, open);
        dispatch(b);
        if (!accepted(b))
            return 0;
    }
    for (unsigned j = 0; j < 4; ++j)
        if (b->layout.writes & (1u << j)) {
            struct fw_region r = b->layout.regions[j];
            memset(data_at(&b->node.ep, r.address), 0xc7, r.bytes);
        }
    make_frame(b, *i);
    return 1;
}

static int outputs(struct fw_bench *b, int capture)
{
    size_t at = 0;
    for (unsigned j = 0; j < 4; ++j) {
        if (!(b->layout.writes & (1u << j)))
            continue;
        struct fw_region r = b->layout.regions[j];
        uint8_t *actual = data_at(&b->node.ep, r.address);
        if (capture)
            memcpy(b->expected + at, actual, r.bytes);
        else if (memcmp(b->expected + at, actual, r.bytes))
            return 0;
        at += r.bytes;
    }
    if (capture)
        b->signature = fw_crc32(b->expected, at);
    return 1;
}

static void inputs(struct fw_bench *b)
{
    /* Nonzero finite, exactly representable powers-of-two fractions. The
     * read-only vector inputs are separate from every overwritten output. */
    for (unsigned k = 0; k < 2; ++k) {
        uint8_t *p = b->node.ep.pools[k].data;
        for (unsigned j = 0; j < FW_BENCH_POOL_BYTES; j += 4)
            le32(p + j, 0x3d800000u + (((j / 4) % 17) << 19));
    }
    struct fw_instruction *i = &b->spec.inst;
    for (unsigned j = 1; j < 4; ++j) {
        struct fw_region r = b->layout.regions[j];
        if (!r.bytes)
            continue;
        uint8_t *p = data_at(&b->node.ep, r.address);
        if (i->op == UNPACK4) {
            for (uint32_t k = 0; k < r.bytes; ++k)
                p[k] = (uint8_t)(k % 7 + 1);
        } else if (i->fmt == I8 && (i->op <= GEMM || (i->op == DEQUANTIZE && j == 1))) {
            for (uint32_t k = 0; k < r.bytes; ++k)
                p[k] = (uint8_t)((k * j) % 17 - 8);
        } else if (i->fmt == I32 && (i->op == ADD || j == 1)) {
            for (uint32_t k = 0; k < r.bytes; k += 4)
                le32(p + k, (k / 4) % 17 - 8);
        }
    }
}

static int no_work(void *context)
{
    (void)context;
    return 1;
}

static int kernel(void *context)
{
    struct fw_bench *b = context;
    return fw_kernel(&b->node.ep, &b->spec.inst).code == OK;
}

static int prototype(void *context)
{
    struct fw_bench *b = context;
    const uint32_t *a = b->spec.inst.a;
    struct fw_endpoint *ep = &b->node.ep;
    struct fw_dot_result r = fw_bench_dot(data_at(ep, a[1]), data_at(ep, a[2]), a[3], 0);
    if (r.status)
        return 0;
    le32(data_at(ep, a[0]), (uint32_t)r.value);
    return 1;
}

static uint8_t *memory(struct fw_bench *b)
{
    return b->node.ep.pools[!b->spec.axi_bytes].data;
}

static uint32_t volume(struct fw_bench *b)
{
    uint32_t size = b->spec.axi_bytes + b->spec.dtcm_bytes;
    return b->spec.access == FW_COPY ? size / 2 : size;
}

static int transfer(void *context)
{
    struct fw_bench *b = context;
    uint8_t *p = memory(b);
    uint32_t size = volume(b);
    switch (b->spec.access) {
    case FW_READ: {
        uint32_t sum = 0;
        for (uint32_t j = 0; j < size; j += 4)
            sum += word(p + j);
        b->read_sum = sum;
        break;
    }
    case FW_WRITE: memset(p, 0xa5, size); break;
    case FW_COPY: memcpy(p, p + FW_BENCH_POOL_BYTES / 2, size); break;
    default: return 0;
    }
    return 1;
}

static int memory_result(struct fw_bench *b)
{
    uint8_t *p = memory(b);
    uint32_t size = volume(b);
    if (b->spec.access == FW_READ)
        return b->read_sum == b->signature;
    if (b->spec.access == FW_COPY)
        return !memcmp(p, p + FW_BENCH_POOL_BYTES / 2, size);
    for (unsigned j = 0; j < size; ++j)
        if (p[j] != 0xa5)
            return 0;
    return 1;
}

static void memory_case(struct fw_bench *b, unsigned index)
{
    struct fw_bench_case *s = &b->spec;
    s->scope = FW_TRAFFIC;
    s->access = FW_READ + index % 3;
    uint32_t size = volumes[(index / 3) % COUNT(volumes)];
    traffic(s, index < MEMORY_CASES / 2 ? AXI_ADDR : DTCM_ADDR, size * (s->access == FW_COPY ? 2 : 1));
    uint8_t *p = memory(b);
    for (uint32_t j = 0; j < size; ++j)
        p[j + FW_BENCH_POOL_BYTES / 2] = p[j] = (uint8_t)(j + 3);
    if (s->access == FW_READ) {
        for (uint32_t j = 0; j < size; ++j)
            b->signature += (uint32_t)p[j] << ((j % 4) * 8);
    } else {
        if (s->access == FW_WRITE)
            memset(p, 0xa5, size);
        b->signature = fw_crc32(p, size);
    }
}

static int clear_of(const void *left, size_t a, const void *right, size_t b)
{
    uintptr_t x = (uintptr_t)left, y = (uintptr_t)right;
    return x < y ? y - x >= a : x - y >= b;
}

int fw_bench_prepare(struct fw_bench *b, struct fw_bench_pool *axi,
                     struct fw_bench_pool *dtcm, unsigned index)
{
    if (!b || !axi || !dtcm || index >= fw_bench_count() ||
        !clear_of(axi, sizeof *axi, dtcm, sizeof *dtcm) ||
        !clear_of(b, sizeof *b, axi, sizeof *axi) || !clear_of(b, sizeof *b, dtcm, sizeof *dtcm))
        return 0;
    memset(b, 0, sizeof *b);
    fw_compute_init(&b->node, 0, (struct fw_pool){axi->data, axi->map, sizeof axi->data},
                    (struct fw_pool){dtcm->data, dtcm->map, sizeof dtcm->data}, (struct fw_port){0});
    if (index < 2) {
        b->spec.scope = index ? FW_DISPATCH : FW_EMPTY;
        if (!reset_node(b))
            return 0;
    } else if (index < 2 + MEMORY_CASES) {
        memory_case(b, index - 2);
    } else {
        if (!instruction_case(b, index - 2 - MEMORY_CASES) || !reset_node(b))
            return 0;
        inputs(b);
        if (!prelude(b) || !dispatch(b) || !accepted(b) || !outputs(b, 1))
            return 0;
    }
    b->prepared = PREPARED;
    return 1;
}

int fw_bench_prepare_nops(struct fw_bench *b, struct fw_bench_pool *axi,
                          struct fw_bench_pool *dtcm, unsigned count)
{
    if (!count || count > FW_MAX_RECORDS || !fw_bench_prepare(b, axi, dtcm, 1))
        return 0;
    b->nops = count;
    return 1;
}

enum fw_sample_status fw_bench_run(struct fw_bench *b, const struct fw_counter *counter,
                                   struct fw_sample *sample)
{
    static int (*const actions[])(void *) = {no_work, dispatch, kernel, prototype, transfer};
    if (!b || b->prepared != PREPARED || b->nops > FW_MAX_RECORDS || !sample || (unsigned)b->spec.scope >= COUNT(actions))
        return FW_SAMPLE_ARGUMENT;
    enum fw_bench_scope scope = b->spec.scope;
    if (scope == FW_TRAFFIC) {
        if (b->spec.access == FW_READ)
            b->read_sum = 0;
        else
            memset(memory(b), 0, volume(b));
    } else if (scope != FW_EMPTY && !prelude(b)) {
        return FW_SAMPLE_TASK;
    }
    enum fw_sample_status status = fw_measure(counter, actions[scope], b, sample);
    if (status)
        return status;
    int valid = scope == FW_TRAFFIC ? memory_result(b) :
                (scope != FW_DISPATCH || accepted(b)) && outputs(b, 0);
    return valid ? FW_SAMPLE_OK : FW_SAMPLE_TASK;
}
