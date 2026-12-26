/* The byte layout is computed before touching any local or transport data. */
#include "compute_internal.h"

static struct fw_check size_of(uint32_t rows, uint32_t columns, uint32_t width, uint32_t *out)
{
    *out = rows * columns * width;
    if ((uint64_t)rows * columns > UINT32_MAX / width)
        return check(RANGE, *out);
    return check(OK, 0);
}

static int finite_bits(uint32_t bits)
{
    return (bits & 0x7f800000u) != 0x7f800000u;
}

static struct fw_check product(const struct fw_instruction *i, struct fw_layout *l)
{
    if (i->fmt != F32 && i->fmt != I8)
        return check(FORMAT, 1);
    const unsigned karg = i->op == DOT ? 3 : i->op == GEMV ? 4 : 5;
    TRY(fields(i, karg + 1, ACC));
    const uint32_t m = i->op == DOT ? 1 : i->a[3], k = i->a[karg];
    const uint32_t t = i->op == GEMM ? i->a[4] : 1;
    const unsigned width = i->fmt == I8 ? 1 : 4;
    if (!m || !t || !k)
        return check(SHAPE, !m ? 3 : !t ? 4 : karg);
    TRY(size_of(t, m, 4, &l->regions[0].bytes));
    TRY(size_of(m, k, width, &l->regions[1].bytes));
    TRY(size_of(t, k, width, &l->regions[2].bytes));
    l->reads = i->flags ? 7 : 6;
    return check(OK, 0);
}

static struct fw_check dequant(const struct fw_instruction *i, struct fw_layout *l)
{
    const int narrow = i->fmt == I8;
    if (!narrow && i->fmt != I32)
        return check(FORMAT, 1);
    TRY(fields(i, narrow ? 5 : 6, 0));
    const uint32_t r = i->a[3], c = i->a[4];
    if (!r || !c)
        return check(SHAPE, !r ? 3 : 4);
    TRY(size_of(r, c, 4, &l->regions[0].bytes));
    l->regions[1].bytes = r * c * (narrow ? 1 : 4);
    l->regions[2].bytes = (narrow ? r : c) * 4;
    l->regions[3] = (struct fw_region){i->a[5], narrow ? 0 : r * 4};
    l->inplace = narrow ? 0 : 2;
    l->reads = narrow ? 6 : 14;
    return check(OK, 0);
}

static struct fw_check attention(const struct fw_instruction *i, struct fw_layout *l)
{
    const int step = i->op == ATT_STEP;
    if (i->fmt != F32)
        return check(FORMAT, 1);
    TRY(fields(i, step ? 7 : 3, step ? FIRST : 0));
    uint32_t length = step ? i->a[4] : 1, d = step ? i->a[5] : i->a[2];
    if (!length || !d)
        return check(SHAPE, !length ? 4 : step ? 5 : 2);
    if (step && !finite_bits(i->a[6]))
        return check(SHAPE, 6);
    if (d > UINT32_MAX / 4 - 2)
        return check(RANGE, (d + 2) * 4);
    l->regions[step ? 0 : 1].bytes = (d + 2) * 4;
    l->regions[step ? 1 : 0].bytes = d * 4;
    if (step) {
        TRY(size_of(length, d, 4, &l->regions[2].bytes));
        l->regions[3].bytes = l->regions[2].bytes;
        l->reads = i->flags ? 14 : 15;
    } else {
        l->reads = 2;
    }
    return check(OK, 0);
}

static struct fw_check vector(const struct fw_instruction *i, struct fw_layout *l)
{
    const uint32_t *a = i->a;
    unsigned used, flags = 0, format = F32;
    switch (i->op) {
    case ADD: case MUL: case SCALE: used = 4; break;
    case RMSNORM: used = 6; break;
    case SOFTMAX: used = 5; break;
    case SILU: used = 3; break;
    case ROPE: used = 6; flags = INTERLEAVED; break;
    case QUANTIZE: used = 5; flags = FIXED; format = I8; break;
    case UNPACK4: used = 4; format = I4; break;
    default: return check(OPCODE, i->op);
    }
    if (i->fmt != format && !(i->op == ADD && i->fmt == I32))
        return check(FORMAT, 1);
    TRY(fields(i, used, flags));
    const int matrix = i->op != ADD && i->op != MUL && i->op != SCALE && i->op != SILU;
    const int pair = i->op == SCALE || i->op == SILU || i->op == SOFTMAX || i->op == UNPACK4;
    const unsigned axis = pair ? 2 : 3;
    uint32_t rows = matrix ? a[axis] : 1, cols = a[axis + matrix];
    if (!rows || !cols)
        return check(SHAPE, !rows ? axis : axis + matrix);
    uint32_t bytes;
    TRY(size_of(rows, cols, i->op == UNPACK4 ? 1 : 4, &bytes));
    l->regions[0].bytes = l->regions[1].bytes = bytes;
    l->regions[2].bytes = pair ? 0 : bytes;
    l->reads = pair ? 2 : 6;
    l->inplace = 2;
    switch (i->op) {
    case ADD: case MUL: l->inplace = 6; break;
    case SCALE:
        if (!finite_bits(a[3]))
            return check(SHAPE, 3);
        break;
    case RMSNORM:
        if (!finite_bits(a[5]) || !a[5] || a[5] >> 31)
            return check(SHAPE, 5);
        l->regions[2].bytes = cols * 4;
        break;
    case SOFTMAX:
        if (a[4] > cols)
            return check(SHAPE, 4);
        break;
    case ROPE:
        if (!a[5] || a[5] % 2 || a[5] > cols)
            return check(SHAPE, 5);
        l->regions[2].bytes = a[5] * 4;
        break;
    case QUANTIZE:
        l->inplace = 0;
        l->regions[0].bytes = rows * cols;
        l->regions[2].bytes = rows * 4;
        if (!i->flags) {
            l->reads = 2;
            l->writes = 5;
        }
        break;
    case UNPACK4:
        l->inplace = 0;
        l->regions[1].bytes = rows * (cols / 2 + cols % 2);
        break;
    }
    return check(OK, 0);
}

struct fw_check fw_layout(const struct fw_instruction *i, struct fw_layout *l)
{
    *l = (struct fw_layout){.writes = 1};
    for (unsigned j = 0; j < 4; ++j)
        l->regions[j].address = i->a[j];
    if (i->op >= DOT && i->op <= GEMM)
        TRY(product(i, l));
    else if (i->op == DEQUANTIZE)
        TRY(dequant(i, l));
    else if (i->op == ATT_STEP || i->op == ATT_END)
        TRY(attention(i, l));
    else
        TRY(vector(i, l));
    for (unsigned j = 0; j < 4; ++j) {
        int byte = i->op == UNPACK4 || (i->op == QUANTIZE && !j) ||
                   (i->fmt == I8 && i->op <= GEMM && j) ||
                   (i->op == DEQUANTIZE && i->fmt == I8 && j == 1);
        if (!byte && l->regions[j].bytes && l->regions[j].address % 4)
            return check(ALIGN, 4);
    }
    return check(OK, 0);
}
