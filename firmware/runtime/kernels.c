/* Scalar device kernels. Arithmetic is rounded at each binary32 operation.
 * The caller validates all ranges and invalidates every output on error.
 * No heap, stack tensor, host memory or implicit inter-node transfers. */
#include "compute_internal.h"
#include <float.h>
#include <math.h>
#include <string.h>

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24 && FLT_MAX_EXP == 128,
               "requires binary32 float");
_Static_assert(INT32_MIN == -2147483647 - 1, "requires two's complement");
#ifdef __FAST_MATH__
#error finite checks require strict floating-point arithmetic
#endif

static float bits_float(uint32_t raw)
{
    float value;
    memcpy(&value, &raw, sizeof value);
    return value;
}

static float f32(const uint8_t *p, uint32_t index)
{
    return bits_float(word(p + 4 * index));
}

static int32_t i32(const uint8_t *p, uint32_t index)
{
    uint32_t raw = word(p + 4 * index);
    int32_t value;
    memcpy(&value, &raw, sizeof value);
    return value;
}

static int i8(uint8_t raw) { return raw < 128 ? (int)raw : (int)raw - 256; }

static void put_word(uint8_t *p, uint32_t index, uint32_t raw)
{
    for (uint32_t j = 0; j < 4; ++j)
        p[4 * index + j] = (uint8_t)(raw >> (8 * j));
}

static void put(uint8_t *p, uint32_t index, float value)
{
    uint32_t raw;
    memcpy(&raw, &value, sizeof raw);
    put_word(p, index, raw);
}

static struct fw_check bad(uint32_t index) { return check(NUMERIC, index); }

static struct fw_check product(struct fw_endpoint *ep, const struct fw_instruction *i)
{
    const uint32_t *a = i->a;
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *w = data_at(ep, a[1]), *x = data_at(ep, a[2]);
    uint32_t m = i->op == DOT ? 1 : a[3], t = i->op == GEMM ? a[4] : 1;
    uint32_t k = a[i->op == DOT ? 3 : i->op == GEMV ? 4 : 5];
    for (uint32_t row = 0; row < t * m; ++row) {
        uint32_t wb = row % m * k, xb = row / m * k;
        if (i->fmt == I8) {
            int64_t sum = i->flags ? i32(d, row) : 0;
            for (uint32_t j = 0; j < k; ++j) {
                int u = i8(w[wb + j]), v = i8(x[xb + j]);
                if (u == -128 || v == -128)
                    return bad((u == -128 ? wb : xb) + j);
                sum += u * v;
                if (sum > INT32_MAX || sum < INT32_MIN)
                    return bad(row);
            }
            put_word(d, row, (uint32_t)sum);
        } else {
            float sum = i->flags ? f32(d, row) : 0.0f;
            if (!isfinite(sum))
                return bad(row);
            for (uint32_t j = 0; j < k; ++j) {
                float u = f32(w, wb + j), v = f32(x, xb + j);
                if (!isfinite(u) || !isfinite(v))
                    return bad((!isfinite(u) ? wb : xb) + j);
                float term = u * v;
                sum += term;
                if (!isfinite(sum))
                    return bad(row);
            }
            put(d, row, sum);
        }
    }
    return check(OK, 0);
}

static struct fw_check dequantize(struct fw_endpoint *ep, const struct fw_instruction *i)
{
    const uint32_t *a = i->a;
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *x = data_at(ep, a[1]), *s = data_at(ep, a[2]);
    const int narrow = i->fmt == I8;
    const uint8_t *u = narrow ? NULL : data_at(ep, a[5]);
    for (uint32_t n = 0; n < a[3] * a[4]; ++n) {
        float scale = f32(s, narrow ? n / a[4] : n % a[4]);
        float activation = narrow ? 1.0f : f32(u, n / a[4]);
        int32_t raw = narrow ? i8(x[n]) : i32(x, n);
        float value = ((float)raw * scale) * activation;
        if ((narrow && raw == -128) || !(scale > 0) || !(activation > 0) ||
            !isfinite(scale) || !isfinite(activation) || !isfinite(value))
            return bad(n);
        put(d, n, value);
    }
    return check(OK, 0);
}

static int nearest_code(float value, float scale)
{
    /* Compare in binary64 before division to avoid overflow at tiny scales. */
    if (fabs((double)value) >= 127.0 * scale)
        return value < 0 ? -127 : 127;
    float ratio = fabsf(value) / scale;
    int base = (int)ratio;
    float fraction = ratio - (float)base;
    if (fraction > 0.5f || (fraction == 0.5f && (base & 1)))
        ++base;
    return value < 0 ? -base : base;
}

static struct fw_check quantize(struct fw_endpoint *ep, const struct fw_instruction *i)
{
    const uint32_t *a = i->a;
    uint8_t *d = data_at(ep, a[0]), *s = data_at(ep, a[2]);
    const uint8_t *x = data_at(ep, a[1]);
    for (uint32_t row = 0; row < a[3]; ++row) {
        uint32_t base = row * a[4];
        float scale;
        if (i->flags) {
            scale = f32(s, row);
            if (!(scale > 0) || !isfinite(scale))
                return bad(row);
        } else {
            float maximum = 0;
            for (uint32_t j = 0; j < a[4]; ++j) {
                float v = fabsf(f32(x, base + j));
                if (!isfinite(v))
                    return bad(base + j);
                if (v > maximum)
                    maximum = v;
            }
            scale = maximum == 0 ? 1.0f : maximum / 127.0f;
            if (!scale)
                return bad(row);
            put(s, row, scale);
        }
        for (uint32_t j = 0; j < a[4]; ++j) {
            float value = f32(x, base + j);
            if (!isfinite(value))
                return bad(base + j);
            d[base + j] = (uint8_t)nearest_code(value, scale);
        }
    }
    return check(OK, 0);
}

static struct fw_check pointwise(struct fw_endpoint *ep, const struct fw_instruction *i)
{
    const uint32_t *a = i->a;
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *x = data_at(ep, a[1]);
    const uint8_t *y = i->op == ADD || i->op == MUL ? data_at(ep, a[2]) : NULL;
    uint32_t count = y ? a[3] : a[2];
    for (uint32_t n = 0; n < count; ++n) {
        if (i->fmt == I32) {
            int64_t v = (int64_t)i32(x, n) + i32(y, n);
            if (v > INT32_MAX || v < INT32_MIN)
                return bad(n);
            put_word(d, n, (uint32_t)v);
            continue;
        }
        float u = f32(x, n), result;
        if (!isfinite(u))
            return bad(n);
        if (i->op == SILU) {
            float e = expf(-fabsf(u));
            result = u * ((u >= 0 ? 1.0f : e) / (1.0f + e));
        } else {
            float v = y ? f32(y, n) : bits_float(a[3]);
            if (!isfinite(v))
                return bad(n);
            result = i->op == ADD ? u + v : u * v;
        }
        if (!isfinite(result))
            return bad(n);
        put(d, n, result);
    }
    return check(OK, 0);
}

static struct fw_check norm(struct fw_endpoint *ep, const uint32_t *a)
{
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *x = data_at(ep, a[1]), *g = data_at(ep, a[2]);
    float eps = bits_float(a[5]);
    for (uint32_t row = 0; row < a[3]; ++row) {
        uint32_t base = row * a[4];
        float sum = 0;
        for (uint32_t j = 0; j < a[4]; ++j) {
            float v = f32(x, base + j);
            sum += v * v;
            if (!isfinite(sum))
                return bad(base + j);
        }
        float variance = sum / (float)a[4] + eps;
        if (!isfinite(variance))
            return bad(base);
        float inv = 1.0f / sqrtf(variance);
        for (uint32_t j = 0; j < a[4]; ++j) {
            float gain = f32(g, j);
            if (!isfinite(gain))
                return bad(j);
            float value = (f32(x, base + j) * inv) * gain;
            if (!isfinite(value))
                return bad(base + j);
            put(d, base + j, value);
        }
    }
    return check(OK, 0);
}

static struct fw_check softmax(struct fw_endpoint *ep, const uint32_t *a)
{
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *x = data_at(ep, a[1]);
    uint32_t length = a[4];
    for (uint32_t row = 0; row < a[2]; ++row) {
        uint32_t base = row * a[3];
        float maximum = -FLT_MAX, sum = 0;
        for (uint32_t j = 0; j < length; ++j) {
            float value = f32(x, base + j);
            if (!isfinite(value))
                return bad(base + j);
            if (value > maximum)
                maximum = value;
        }
        for (uint32_t j = 0; j < length; ++j) {
            float value = expf(f32(x, base + j) - maximum);
            put(d, base + j, value);
            sum += value;
        }
        if (length && (!(sum > 0) || !isfinite(sum)))
            return bad(base);
        for (uint32_t j = 0; j < length; ++j)
            put(d, base + j, f32(d, base + j) / sum);
        for (uint32_t j = length; j < a[3]; ++j)
            put(d, base + j, 0);
    }
    return check(OK, 0);
}

static struct fw_check rope(struct fw_endpoint *ep, const struct fw_instruction *i)
{
    const uint32_t *a = i->a;
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *x = data_at(ep, a[1]), *p = data_at(ep, a[2]);
    for (uint32_t head = 0; head < a[3]; ++head) {
        uint32_t base = head * a[4];
        for (uint32_t j = 0; j < a[5] / 2; ++j) {
            uint32_t left = base + (i->flags ? 2 * j : j);
            uint32_t right = left + (i->flags ? 1 : a[5] / 2);
            float u = f32(x, left), v = f32(x, right);
            float c = f32(p, 2 * j), s = f32(p, 2 * j + 1);
            if (!isfinite(u) || !isfinite(v))
                return bad(!isfinite(u) ? left : right);
            if (!isfinite(c) || !isfinite(s))
                return bad(2 * j + (isfinite(c) ? 1 : 0));
            float first = u * c - v * s, second = u * s + v * c;
            if (!isfinite(first) || !isfinite(second))
                return bad(!isfinite(first) ? left : right);
            put(d, left, first);
            put(d, right, second);
        }
        for (uint32_t j = a[5]; j < a[4]; ++j) {
            float u = f32(x, base + j);
            if (!isfinite(u))
                return bad(base + j);
            put(d, base + j, u);
        }
    }
    return check(OK, 0);
}

static struct fw_check attention(struct fw_endpoint *ep, const struct fw_instruction *i)
{
    const uint32_t *a = i->a;
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *x = data_at(ep, a[1]);
    if (i->op == ATT_END) {
        float denominator = f32(x, 1);
        if (!isfinite(f32(x, 0)))
            return bad(0);
        if (!(denominator > 0) || !isfinite(denominator))
            return bad(1);
        for (uint32_t j = 0; j < a[2]; ++j) {
            float v = f32(x, 2 + j) / denominator;
            if (!isfinite(v))
                return bad(2 + j);
            put(d, j, v);
        }
        return check(OK, 0);
    }
    const uint8_t *k = data_at(ep, a[2]), *v = data_at(ep, a[3]);
    float alpha = bits_float(a[6]);
    for (uint32_t row = 0; row < a[4]; ++row) {
        uint32_t base = row * a[5];
        float sum = 0;
        for (uint32_t j = 0; j < a[5]; ++j) {
            float q = f32(x, j);
            if (!isfinite(q))
                return bad(j);
            sum += q * f32(k, base + j);
            if (!isfinite(sum))
                return bad(base + j);
        }
        float score = alpha * sum;
        if (!isfinite(score))
            return bad(row);
        int first = !row && i->flags;
        float prior = first ? score : f32(d, 0);
        float weight = first ? 0.0f : f32(d, 1);
        if (!isfinite(prior))
            return bad(0);
        if (!first && (!(weight > 0) || !isfinite(weight)))
            return bad(1);
        float maximum = prior < score ? score : prior;
        float u = first ? 0 : expf(prior - maximum);
        float w = first ? 1 : expf(score - maximum);
        float denominator = first ? 1 : u * weight + w;
        if (!isfinite(denominator))
            return bad(1);
        put(d, 0, maximum);
        put(d, 1, denominator);
        for (uint32_t j = 0; j < a[5]; ++j) {
            float value = f32(v, base + j);
            float output = first ? value : u * f32(d, 2 + j) + w * value;
            if (!isfinite(output))
                return bad(base + j);
            put(d, 2 + j, output);
        }
    }
    return check(OK, 0);
}

static struct fw_check unpack4(struct fw_endpoint *ep, const uint32_t *a)
{
    uint8_t *d = data_at(ep, a[0]);
    const uint8_t *x = data_at(ep, a[1]);
    uint32_t cols = a[3], stride = cols / 2 + cols % 2;
    for (uint32_t row = 0; row < a[2]; ++row) {
        for (uint32_t j = 0; j < cols; ++j) {
            unsigned packed = x[row * stride + j / 2];
            int code = (int)(packed >> (4 * (j % 2))) & 15;
            if (code == 8 || (j + 1 == cols && cols % 2 && packed >> 4))
                return bad(row * cols + j);
            d[row * cols + j] = (uint8_t)(code < 8 ? code : code - 16);
        }
    }
    return check(OK, 0);
}

struct fw_check fw_kernel(struct fw_endpoint *ep, const struct fw_instruction *i)
{
    switch (i->op) {
    case DOT: case GEMV: case GEMM: return product(ep, i);
    case ADD: case MUL: case SCALE: case SILU: return pointwise(ep, i);
    case RMSNORM: return norm(ep, i->a);
    case SOFTMAX: return softmax(ep, i->a);
    case ROPE: return rope(ep, i);
    case QUANTIZE: return quantize(ep, i);
    case DEQUANTIZE: return dequantize(ep, i);
    case ATT_STEP: case ATT_END: return attention(ep, i);
    case UNPACK4: return unpack4(ep, i->a);
    default: return check(OPCODE, i->op);
    }
}
