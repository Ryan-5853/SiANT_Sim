/* SiANT ISA v0.1 command subset. No heap, packed structs or host dependencies. */
#include "command.h"

enum opcode { NOP = 0, HALT, RESET, REPORT, COPY = 0x12, FILL = 0x13 };
enum error { OK, VERSION, FRAME, SEQUENCE, STATE, OPCODE, FORMAT, SHAPE, RANGE, HAZARD = 10 };
enum { NO_INDEX = 0xffff };

struct operation {
    uint32_t dst, src, bytes;
    uint8_t op, value;
};

static uint32_t read32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void write32(uint8_t *p, uint32_t x)
{
    for (size_t i = 0; i < 4; ++i)
        p[i] = (uint8_t)(x >> (8 * i));
}

static void copy_bytes(uint8_t *to, const uint8_t *from, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        to[i] = from[i];
}

static void fill_bytes(uint8_t *to, uint8_t value, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        to[i] = value;
}

uint32_t fw_crc32(const uint8_t *data, size_t length)
{
    uint32_t crc = UINT32_MAX;
    for (size_t i = 0; i < length; ++i) {
        crc ^= data[i];
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ ((crc & 1u) ? UINT32_C(0xedb88320) : 0u);
    }
    return ~crc;
}

static void invalidate(struct fw_endpoint *ep)
{
    for (unsigned i = 0; i < 2; ++i)
        fill_bytes(ep->pools[i].valid, 0, ep->pools[i].bytes / 8);
}

void fw_init(struct fw_endpoint *ep, uint8_t node_id, struct fw_pool axi, struct fw_pool dtcm)
{
    ep->pools[0] = axi;
    ep->pools[1] = dtcm;
    ep->node_id = node_id;
    ep->epoch = ep->next_seq = ep->executions = ep->link_errors = 0;
    ep->state = FW_IDLE;
    ep->previous_size = 0;
    invalidate(ep);
}

static uint32_t offset(uint32_t addr) { return addr & 0x00ffffffu; }

static int contains(const struct fw_endpoint *ep, uint32_t addr, uint32_t length)
{
    uint32_t id = addr >> 24;
    if (id != 1 && id != 2)
        return 0;
    uint32_t size = ep->pools[id - 1].bytes;
    return offset(addr) < size && length <= size - offset(addr);
}

/* Only after contains(). Every valid local interval stays in one pool. */
static struct fw_pool *pool(struct fw_endpoint *ep, uint32_t addr)
{
    return &ep->pools[(addr >> 24) - 1];
}

static void mark(struct fw_pool *p, uint32_t start, uint32_t n)
{
    for (uint32_t i = start; i < start + n; ++i)
        p->valid[i / 8] |= (uint8_t)(1u << (i % 8));
}

/* Overlay prior validated destinations without copying the bitmap or mutating SRAM. */
static uint32_t first_unwritten(const struct fw_pool *src, const struct operation *plan, unsigned index)
{
    uint32_t pos = plan[index].src, end = pos + plan[index].bytes;
    while (pos < end) {
        uint32_t bit = offset(pos);
        if (src->valid[bit / 8] & (1u << (bit % 8))) {
            ++pos;
            continue;
        }
        uint32_t next = pos;
        for (unsigned i = 0; i < index; ++i) {
            uint32_t stop = plan[i].dst + plan[i].bytes;
            if (plan[i].dst <= pos && stop > next)
                next = stop;
        }
        if (next == pos)
            return pos;
        pos = next;
    }
    return 0;
}

static enum error validate(struct fw_endpoint *ep, const uint8_t *p,
                           struct operation *plan, unsigned index, unsigned count, uint32_t *detail)
{
    struct operation *op = plan + index;
    op->op = p[0];
    op->dst = op->src = op->bytes = 0;
    if (op->op > REPORT && op->op != FILL && op->op != COPY) {
        *detail = op->op;
        return OPCODE;
    }
    for (unsigned i = 1; i < 4; ++i) {
        if (p[i]) {
            *detail = i;
            return FORMAT;
        }
    }
    for (unsigned i = op->op <= REPORT ? 4 : 16; i < 32; i += 4) {
        if (read32(p + i)) {
            *detail = i;
            return FORMAT;
        }
    }
    if (op->op <= REPORT) {
        if (((op->op == REPORT || op->op == RESET) && count != 1) ||
            (op->op == HALT && index + 1 != count)) {
            *detail = ep->state;
            return STATE;
        }
        return OK;
    }

    op->dst = read32(p + 4);
    uint32_t a1 = read32(p + 8), a2 = read32(p + 12);
    op->bytes = op->op == FILL ? a1 : a2;
    if (!op->bytes || (op->op == FILL && a2 > 255)) {
        *detail = op->op == FILL && !op->bytes ? 1 : 2;
        return SHAPE;
    }
    if (!contains(ep, op->dst, op->bytes)) {
        *detail = op->dst;
        return RANGE;
    }
    if (op->op == FILL) {
        op->value = (uint8_t)a2;
        return OK;
    }
    op->src = a1;
    if (!contains(ep, op->src, op->bytes)) {
        *detail = op->src;
        return RANGE;
    }
    if (op->dst < op->src + op->bytes && op->src < op->dst + op->bytes) {
        *detail = op->dst > op->src ? op->dst : op->src;
        return HAZARD;
    }
    *detail = first_unwritten(pool(ep, op->src), plan, index);
    return *detail ? HAZARD : OK;
}

static void execute(struct fw_endpoint *ep, const struct operation *plan, unsigned count)
{
    ep->state = FW_RUNNING;
    for (unsigned i = 0; i < count; ++i) {
        const struct operation *op = plan + i;
        if (op->op == FILL || op->op == COPY) {
            struct fw_pool *dst = pool(ep, op->dst);
            uint8_t *p = dst->data + offset(op->dst);
            if (op->op == FILL)
                fill_bytes(p, op->value, op->bytes);
            else
                copy_bytes(p, pool(ep, op->src)->data + offset(op->src), op->bytes);
            mark(dst, offset(op->dst), op->bytes);
        }
        ++ep->executions;
    }
    ep->state = plan[count - 1].op == HALT ? FW_HALTED : FW_READY;
}

static size_t respond(struct fw_endpoint *ep, const uint8_t *request, uint8_t *out,
                      enum error code, unsigned index, uint32_t detail, unsigned completed,
                      const struct fw_backend *backend)
{
    copy_bytes(out, request, 16);
    out[2] = 0;
    out[3] = 1;
    out[4] = code == OK ? 0x81 : 0xff;
    out[6] = 1;
    out[7] = 0;
    write32(out + 16, (uint32_t)code | ((uint32_t)index << 16));
    write32(out + 20, completed);
    write32(out + 24, detail);
    fill_bytes(out + 28, 0, 20);
    if (code == OK && request[16] == REPORT) {
        write32(out + 28, ep->state);
        write32(out + 32, ep->epoch);
        write32(out + 36, ep->next_seq);
        write32(out + 40, backend ? backend->resource_a : ep->pools[0].bytes);
        write32(out + 44, backend ? backend->resource_b : ep->pools[1].bytes);
    }
    write32(out + 48, fw_crc32(out, 48));
    return FW_REPLY_BYTES;
}

size_t fw_dispatch(struct fw_endpoint *ep, const uint8_t *data, size_t length,
                   uint8_t out[FW_REPLY_BYTES], const struct fw_backend *backend)
{
    if (length < 20 || length > FW_REQUEST_BYTES || data[0] != 0x53 || data[1] != 0x41) {
        ++ep->link_errors;
        return 0;
    }
    unsigned count = data[6] | (unsigned)data[7] << 8;
    if (length != 20u + 32u * count || read32(data + length - 4) != fw_crc32(data, length - 4)) {
        ++ep->link_errors;
        return 0;
    }
    if (data[2] != 0 || data[3] != 1)
        return respond(ep, data, out, VERSION, NO_INDEX, 1, 0, backend);
    if (!count || (backend && count > backend->max_records) || data[4] != 1 || data[5] != ep->node_id)
        return respond(ep, data, out, FRAME, NO_INDEX, count, 0, backend);

    uint32_t epoch = read32(data + 8), seq = read32(data + 12);
    int report = count == 1 && data[16] == REPORT;
    int reset = count == 1 && data[16] == RESET;
    int probe = report && !epoch && !seq;
    if (ep->previous_size && epoch == ep->epoch && seq == read32(ep->previous + 12)) {
        size_t i = 0;
        if (ep->previous_size == length)
            while (i < length && ep->previous[i] == data[i])
                ++i;
        if (i != length)
            return respond(ep, data, out, SEQUENCE, NO_INDEX, ep->next_seq, 0, backend);
        copy_bytes(out, ep->reply, FW_REPLY_BYTES);
        return FW_REPLY_BYTES;
    }

    if (!probe && (reset ? (epoch <= ep->epoch || seq != 0) :
                   (!epoch || epoch != ep->epoch || seq != ep->next_seq || seq == UINT32_MAX)))
        return respond(ep, data, out, SEQUENCE, NO_INDEX, ep->next_seq, 0, backend);

    struct operation plan[FW_MAX_RECORDS];
    enum error code = OK;
    uint32_t detail = 0;
    unsigned failed = NO_INDEX, completed = 0;
    if (!reset && !report && ep->state != FW_READY) {
        code = STATE;
        detail = ep->state;
    } else if (backend && !reset && !report) {
        struct fw_result result = backend->batch(backend->context, ep, data + 16, count);
        code = (enum error)result.code;
        detail = result.detail;
        failed = result.index;
        completed = result.completed;
    } else {
        for (unsigned i = 0; i < count; ++i) {
            code = validate(ep, data + 16 + 32 * i, plan, i, count, &detail);
            if (code != OK) {
                failed = i;
                break;
            }
        }
    }

    if (probe || (reset && code != OK))
        return respond(ep, data, out, code, failed, detail, code == OK ? 1 : 0, backend);
    if (reset) {
        invalidate(ep);
        ep->executions = ep->link_errors = 0;
        ep->epoch = epoch;
        if (backend && backend->reset)
            backend->reset(backend->context, epoch);
        ep->state = FW_READY;
    } else if (code == OK && !report && !backend) {
        execute(ep, plan, count);
    }
    ep->next_seq = seq + 1;
    ep->previous_size = length;
    copy_bytes(ep->previous, data, length);
    respond(ep, data, out, code, failed, detail, code == OK ? count : completed, backend);
    copy_bytes(ep->reply, out, FW_REPLY_BYTES);
    return FW_REPLY_BYTES;
}


size_t fw_request(struct fw_endpoint *ep, const uint8_t *data, size_t length,
                  uint8_t out[FW_REPLY_BYTES])
{
    return fw_dispatch(ep, data, length, out, NULL);
}
