#include "siant/experimental/qwen_kernels.h"

#include <float.h>
#include <math.h>
#include <stddef.h>

#if FLT_RADIX != 2 || FLT_MANT_DIG != 24 || FLT_MAX_EXP != 128
#error "Qwen kernels require binary32"
#endif

typedef enum siant_qwen_status Status;
typedef siant_qwen_input Input;
typedef siant_qwen_output Output;

static Input view(Output x) {
    const Input result = {x.data, x.count};
    return result;
}

/* The first nw buffers are written. Inspect only the buffer descriptors
 * here, before checking any input-dependent values or modifying outputs. */
static Status buffers(const Input* list, unsigned n, unsigned nw) {
    unsigned i, j;
    for (i = 0; i < n; ++i) {
        const uintptr_t start = (uintptr_t)list[i].data;
        uintptr_t bytes;
        if (!start || !list[i].count || list[i].count > SIANT_QWEN_TILE_FLOATS)
            return SIANT_QWEN_SHAPE;
        bytes = (uintptr_t)list[i].count * sizeof(float);
        if (start > UINTPTR_MAX - bytes) return SIANT_QWEN_SHAPE;
        if (start % sizeof(float)) return SIANT_QWEN_ALIGN;
        for (j = 0; j < i && j < nw; ++j) {
            const uintptr_t other = (uintptr_t)list[j].data;
            if (start < other + (uintptr_t)list[j].count * sizeof(float) && other < start + bytes)
                return SIANT_QWEN_ALIAS;
        }
    }
    return SIANT_QWEN_OK;
}

static float dot(const float* x, const float* y, uint32_t n) {
    uint32_t i;
    float total = 0;
    for (i = 0; i < n; ++i) total += x[i] * y[i];
    return total;
}

static float logistic(float x) {
    const float e = expf(-fabsf(x));
    return (x < 0 ? e : 1.0f) / (1 + e);
}

Status siant_qwen_project(Output y, Input matrix, Input x) {
    const Input list[] = {view(y), matrix, x};
    const Status status = buffers(list, 3, 1);
    uint32_t i;
    if (status) return status;
    if (matrix.count != y.count * x.count) return SIANT_QWEN_SHAPE;
    for (i = 0; i < y.count; ++i) {
        y.data[i] = dot(matrix.data + i * x.count, x.data, x.count);
        if (!isfinite(y.data[i])) return SIANT_QWEN_NUMERIC;
    }
    return SIANT_QWEN_OK;
}

/* The byte buffers may be unaligned. Check them against previously
 * validated F32 buffers before either kind of output is modified. */
static Status disjoint(const uint8_t* data, uint32_t bytes, const Input* floats, unsigned n) {
    const uintptr_t start = (uintptr_t)data;
    unsigned i;
    if (!start || !bytes || bytes > SIANT_QWEN_TILE_FLOATS * sizeof(float) ||
        start > UINTPTR_MAX - bytes) return SIANT_QWEN_SHAPE;
    for (i = 0; i < n; ++i) {
        const uintptr_t other = (uintptr_t)floats[i].data;
        if (start < other + (uintptr_t)floats[i].count * sizeof(float) && other < start + bytes)
            return SIANT_QWEN_ALIAS;
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_quantize(uint8_t* codes, uint32_t bytes, Output scale, Input x) {
    const Input list[] = {view(scale), x};
    Status status = buffers(list, 2, 1);
    float peak = 0, factor;
    uint32_t i;
    if (status) return status;
    if (bytes != x.count || scale.count != 1) return SIANT_QWEN_SHAPE;
    status = disjoint(codes, bytes, list, 2);
    if (status) return status;
    for (i = 0; i < bytes; ++i) {
        const float a = fabsf(x.data[i]);
        if (!isfinite(a)) return SIANT_QWEN_NUMERIC;
        if (a > peak) peak = a;
    }
    factor = peak == 0 ? 1.0f : peak / 127.0f;
    if (!(factor > 0)) return SIANT_QWEN_NUMERIC;
    for (i = 0; i < bytes; ++i) {
        /* Round the single-precision division to nearest, ties to even,
         * independent of the rounding mode used by library conversion. */
        const float a = fabsf(x.data[i] / factor);
        int q = a >= 127 ? 127 : (int)a;
        const float remainder = a - (float)q;
        if (q < 127 && (remainder > 0.5f || (remainder == 0.5f && (q & 1)))) ++q;
        codes[i] = (uint8_t)(x.data[i] < 0 ? -q : q);
    }
    scale.data[0] = factor;
    return SIANT_QWEN_OK;
}

static int signed_byte(uint8_t b) {
    return b >= 128 ? (int)b - 256 : b;
}

Status siant_qwen_embedding(Output y, siant_qwen_codes row, float scale) {
    const Input output = view(y);
    Status status = buffers(&output, 1, 1);
    uint32_t i;
    if (status) return status;
    if (row.bytes != y.count) return SIANT_QWEN_SHAPE;
    status = disjoint(row.data, row.bytes, &output, 1);
    if (status) return status;
    if (!(scale > 0) || !isfinite(scale)) return SIANT_QWEN_NUMERIC;
    for (i = 0; i < y.count; ++i) {
        if (row.data[i] == 128) return SIANT_QWEN_NUMERIC;
        y.data[i] = (float)signed_byte(row.data[i]) * scale;
        if (!isfinite(y.data[i])) return SIANT_QWEN_NUMERIC;
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_qproject(Output y, siant_qwen_codes matrix, Input scales,
                           siant_qwen_codes x, float x_scale, int bits) {
    const Input list[] = {view(y), scales};
    Status status = buffers(list, 2, 1);
    uint32_t i, j, stride;
    if (status) return status;
    if (y.count != scales.count || (bits != 4 && bits != 8) ||
        !x.bytes || x.bytes > SIANT_QWEN_TILE_FLOATS || (bits == 4 && (x.bytes & 1)))
        return SIANT_QWEN_SHAPE;
    stride = bits == 4 ? x.bytes / 2 : x.bytes;
    if (matrix.bytes != stride * y.count) return SIANT_QWEN_SHAPE;
    status = disjoint(matrix.data, matrix.bytes, list, 1);
    if (status) return status;
    status = disjoint(x.data, x.bytes, list, 1);
    if (status) return status;
    if (!(x_scale > 0) || !isfinite(x_scale)) return SIANT_QWEN_NUMERIC;
    for (j = 0; j < x.bytes; ++j)
        if (x.data[j] == 128) return SIANT_QWEN_NUMERIC;
    for (i = 0; i < y.count; ++i) {
        /* At most 16384 terms, each bounded in absolute value by 127^2. */
        const uint8_t* row = matrix.data + i * stride;
        int32_t sum = 0;
        if (!(scales.data[i] > 0) || !isfinite(scales.data[i])) return SIANT_QWEN_NUMERIC;
        if (bits == 8) {
            for (j = 0; j < stride; ++j) {
                if (row[j] == 128) return SIANT_QWEN_NUMERIC;
                sum += signed_byte(row[j]) * signed_byte(x.data[j]);
            }
        } else {
            for (j = 0; j < stride; ++j) {
                const int low = row[j] & 15, high = row[j] >> 4;
                if (low == 8 || high == 8) return SIANT_QWEN_NUMERIC;
                sum += (low > 7 ? low - 16 : low) * signed_byte(x.data[2 * j]);
                sum += (high > 7 ? high - 16 : high) * signed_byte(x.data[2 * j + 1]);
            }
        }
        y.data[i] = ((float)sum * scales.data[i]) * x_scale;
        if (!isfinite(y.data[i])) return SIANT_QWEN_NUMERIC;
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_rms(Output x, Input gain, int unit_offset) {
    const Input list[] = {view(x), gain};
    const Status status = buffers(list, 2, 1);
    uint32_t i;
    float square, inv;
    if (status) return status;
    if (gain.count != x.count || (unit_offset != 0 && unit_offset != 1)) return SIANT_QWEN_SHAPE;
    square = dot(x.data, x.data, x.count);
    if (!isfinite(square)) return SIANT_QWEN_NUMERIC;
    inv = 1.0f / sqrtf(square / (float)x.count + 1e-6f);
    for (i = 0; i < x.count; ++i) {
        x.data[i] = (x.data[i] * inv) * (unit_offset ? 1 + gain.data[i] : gain.data[i]);
        if (!isfinite(x.data[i])) return SIANT_QWEN_NUMERIC;
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_l2(Output x, int query) {
    const Input b = view(x);
    const Status status = buffers(&b, 1, 1);
    const float scale = query ? 1.0f / sqrtf((float)SIANT_QWEN_KEY) : 1.0f;
    float square, inv;
    uint32_t i;
    if (status) return status;
    if (x.count != SIANT_QWEN_KEY || (query != 0 && query != 1)) return SIANT_QWEN_SHAPE;
    square = dot(x.data, x.data, x.count);
    if (!isfinite(square)) return SIANT_QWEN_NUMERIC;
    inv = 1.0f / sqrtf(square + 1e-6f);
    for (i = 0; i < x.count; ++i) x.data[i] = (x.data[i] * inv) * scale;
    return SIANT_QWEN_OK;
}

Status siant_qwen_rotate(Output x, uint32_t position) {
    const Input b = view(x);
    const Status status = buffers(&b, 1, 1);
    uint32_t i;
    if (status) return status;
    if (x.count != 256 || position >= 512) return SIANT_QWEN_SHAPE;
    for (i = 0; i < 256; ++i) if (!isfinite(x.data[i])) return SIANT_QWEN_NUMERIC;
    for (i = 0; i < 32; ++i) {
        const float frequency = 1.0f / powf(10000000.0f, (float)(2 * i) / 64.0f);
        const float angle = (float)position * frequency;
        const float c = cosf(angle), s = sinf(angle);
        const float a = x.data[i], v = x.data[i + 32];
        x.data[i] = a * c - v * s;
        x.data[i + 32] = v * c + a * s;
        if (!isfinite(x.data[i]) || !isfinite(x.data[i + 32])) return SIANT_QWEN_NUMERIC;
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_conv4(Output x, Input weights, Input previous, Output next) {
    const Input list[] = {view(x), view(next), weights, previous};
    const Status status = buffers(list, 4, 2);
    uint32_t i, t;
    if (status) return status;
    if (weights.count != 4 * x.count || previous.count != 3 * x.count ||
        next.count != previous.count) return SIANT_QWEN_SHAPE;
    for (i = 0; i < x.count; ++i) {
        float sum = 0;
        for (t = 0; t < 3; ++t) {
            const float raw = previous.data[t * x.count + i];
            if (t) next.data[(t - 1) * x.count + i] = raw;
            sum += raw * weights.data[4 * i + t];
        }
        next.data[2 * x.count + i] = x.data[i];
        sum += x.data[i] * weights.data[4 * i + 3];
        if (!isfinite(sum)) return SIANT_QWEN_NUMERIC;
        x.data[i] = sum * logistic(sum);
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_coefficients(Output pair, float a, float b, float dt_bias, float a_log) {
    const Input buf = view(pair);
    const Status status = buffers(&buf, 1, 1);
    const float x = a + dt_bias;
    float g;
    if (status) return status;
    if (pair.count != 2) return SIANT_QWEN_SHAPE;
    if (!isfinite(x) || !isfinite(b) || !isfinite(a_log)) return SIANT_QWEN_NUMERIC;
    g = -expf(a_log) * (x > 20.0f ? x : log1pf(expf(x)));
    if (!isfinite(g)) return SIANT_QWEN_NUMERIC;
    pair.data[0] = logistic(b);
    pair.data[1] = expf(g);
    return SIANT_QWEN_OK;
}

Status siant_qwen_delta(Output tile, Output y, Input q, Input k, Input v, float beta, float decay) {
    const Input list[] = {view(tile), view(y), q, k, v};
    const Status status = buffers(list, 5, 2);
    uint32_t row, column;
    if (status) return status;
    if (q.count != SIANT_QWEN_KEY || k.count != q.count || y.count > SIANT_QWEN_KEY ||
        y.count != v.count || tile.count != q.count * v.count) return SIANT_QWEN_SHAPE;
    if (!(beta >= 0 && beta <= 1 && decay >= 0 && decay <= 1)) return SIANT_QWEN_NUMERIC;
    for (column = 0; column < v.count; ++column) {
        float prediction = 0, result = 0, residual;
        for (row = 0; row < q.count; ++row) {
            float* b = &tile.data[row * v.count + column];
            *b *= decay;
            prediction += k.data[row] * *b;
        }
        residual = (v.data[column] - prediction) * beta;
        if (!isfinite(residual)) return SIANT_QWEN_NUMERIC;
        for (row = 0; row < q.count; ++row) {
            float* s = &tile.data[row * v.count + column];
            *s += k.data[row] * residual;
            if (!isfinite(*s)) return SIANT_QWEN_NUMERIC;
            result += q.data[row] * *s;
        }
        if (!isfinite(result)) return SIANT_QWEN_NUMERIC;
        y.data[column] = result;
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_gate(Output y, Input gate, int sigmoid_only) {
    const Input list[] = {view(y), gate};
    const Status status = buffers(list, 2, 1);
    uint32_t i;
    if (status) return status;
    if (gate.count != y.count || (sigmoid_only != 0 && sigmoid_only != 1)) return SIANT_QWEN_SHAPE;
    for (i = 0; i < y.count; ++i) {
        const float x = gate.data[i];
        if (!isfinite(x)) return SIANT_QWEN_NUMERIC;
        y.data[i] *= sigmoid_only ? logistic(x) : x * logistic(x);
        if (!isfinite(y.data[i])) return SIANT_QWEN_NUMERIC;
    }
    return SIANT_QWEN_OK;
}

Status siant_qwen_add(Output y, Input x) {
    const Input list[] = {view(y), x};
    const Status status = buffers(list, 2, 1);
    uint32_t i;
    if (status) return status;
    if (x.count != y.count) return SIANT_QWEN_SHAPE;
    for (i = 0; i < y.count; ++i) {
        y.data[i] += x.data[i];
        if (!isfinite(y.data[i])) return SIANT_QWEN_NUMERIC;
    }
    return SIANT_QWEN_OK;
}
