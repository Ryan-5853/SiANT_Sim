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
