#ifndef SIANT_COMPUTE_INTERNAL_H
#define SIANT_COMPUTE_INTERNAL_H
#include "compute.h"

enum fw_op {
    NOP, HALT, RESET, REPORT, WAIT, SIGNAL,
    LOAD = 0x10, STORE, COPY, FILL, LOAD_ASYNC, STORE_ASYNC,
    DOT = 0x20, GEMV, GEMM, ADD, MUL, SCALE, RMSNORM, SOFTMAX, SILU, ROPE,
    QUANTIZE, DEQUANTIZE, ATT_STEP, ATT_END, UNPACK4
};

enum fw_code { OK, VERSION, FRAME, SEQUENCE, STATE, OPCODE, FORMAT, SHAPE, RANGE,
               ALIGN, HAZARD, WINDOW, EVENT, NUMERIC, IO, TIMEOUT, PLAN };

enum { F32 = 1, I8, I32, I4, ACC = 1, FIXED = 2, INTERLEAVED = 4, FIRST = 8 };

struct fw_instruction {
    uint8_t op, fmt, flags, reserved;
    uint32_t a[7];
};

struct fw_region {
    uint32_t address, bytes;
};

/* Bit i in a mask refers to region i. An output can alias a permitted input
 * only when both extents match exactly. At most two outputs per instruction. */
struct fw_layout {
    struct fw_region regions[4];
    uint8_t reads, writes, inplace;
};

static inline struct fw_check check(unsigned code, uint32_t detail)
{
    return (struct fw_check){code, detail};
}

#define TRY(expr) do { struct fw_check c_ = (expr); if (c_.code) return c_; } while (0)

static inline uint32_t word(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static inline struct fw_instruction decode(const uint8_t *raw)
{
    struct fw_instruction inst = {raw[0], raw[1], raw[2], raw[3], {0}};
    for (unsigned i = 0; i < 7; ++i)
        inst.a[i] = word(raw + 4 + 4 * i);
    return inst;
}

static inline uint32_t offset(uint32_t address) { return address & 0xffffffu; }

/* Only for preflighted addresses. */
static inline struct fw_pool *pool(struct fw_endpoint *ep, uint32_t address)
{
    return &ep->pools[(address >> 24) - 1];
}

static inline uint8_t *data_at(struct fw_endpoint *ep, uint32_t address)
{
    return pool(ep, address)->data + offset(address);
}

static inline struct fw_check fields(const struct fw_instruction *inst, unsigned used, unsigned flags)
{
    if (inst->flags & ~flags)
        return check(FORMAT, 2);
    if (inst->reserved)
        return check(FORMAT, 3);
    for (unsigned i = used; i < 7; ++i)
        if (inst->a[i])
            return check(FORMAT, 4 + 4 * i);
    return check(OK, 0);
}

struct fw_backend fw_compute_backend(struct fw_compute *node);
struct fw_check fw_layout(const struct fw_instruction *inst, struct fw_layout *layout);
struct fw_check fw_kernel(struct fw_endpoint *ep, const struct fw_instruction *inst);
#endif
