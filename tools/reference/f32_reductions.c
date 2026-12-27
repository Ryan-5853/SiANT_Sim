/*
 * Independent F32 row reductions for the host diagnostic and Cortex-M7
 * instruction tests only. No v0.1 dispatch, ACC, K splitting or cost model.
 * A caller supplies one complete contiguous row and a distinct output.
 */
#include <float.h>
#include <math.h>
#include <stdint.h>

#if defined(__FAST_MATH__) || FLT_EVAL_METHOD != 0
#error "Compile without fast math or excess precision"
#endif

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24, "binary32 required");
_Static_assert(sizeof(double) == 8 && DBL_MANT_DIG == 53, "binary64 required");

typedef int (*row_fn)(const float *, const float *, float *, uint32_t);

static inline int valid(const float *w, const float *x, const float *y, uint32_t n) {
    return w && x && y && n > 0 && n <= 1536;
}

static inline int store(float *out, float sum) {
    /* With these reductions any nonfinite input poisons the final sum. */
    if (!isfinite(sum)) return 0;
    *out = sum;
    return 1;
}

int row_ordered(const float *w, const float *x, float *out, uint32_t n) {
    if (!valid(w, x, out, n)) return 0;
    float sum = 0.0f;
    for (uint32_t k = 0; k < n; ++k) sum += w[k] * x[k];
    return store(out, sum);
}

int row_lanes16(const float *w, const float *x, float *out, uint32_t n) {
    if (!valid(w, x, out, n)) return 0;
    float lane[16];
    for (uint32_t j = 0; j < 16; ++j) lane[j] = 0.0f;
    for (uint32_t k = 0; k < n; ++k) lane[k % 16] += w[k] * x[k];
    for (uint32_t hop = 8; hop; hop /= 2)
        for (uint32_t j = 0; j < hop; ++j) lane[j] += lane[j + hop];
    return store(out, lane[0]);
}

int row_neumaier(const float *w, const float *x, float *out, uint32_t n) {
    if (!valid(w, x, out, n)) return 0;
    float sum = 0.0f;
    float correction = 0.0f;
    for (uint32_t k = 0; k < n; ++k) {
        float value = w[k] * x[k];
        float next = sum + value;
        correction += fabsf(sum) >= fabsf(value) ? (sum - next) + value : (value - next) + sum;
        sum = next;
    }
    return store(out, sum + correction);
}

int row_binary64(const float *w, const float *x, float *out, uint32_t n) {
    if (!valid(w, x, out, n)) return 0;
    double sum = 0.0;
    for (uint32_t k = 0; k < n; ++k) sum += (double)w[k] * x[k];
    if (!isfinite(sum) || fabs(sum) > FLT_MAX) return 0;
    return store(out, (float)sum);
}

/* Host batch adapter. Its entire output is discarded if any row fails. */
int reduce_matrix(const float *w, const float *x, float *out, uint32_t rows, uint32_t n,
                  uint32_t method) {
    static const row_fn kernels[] = {row_ordered, row_lanes16, row_neumaier, row_binary64};
    if (method >= sizeof(kernels) / sizeof(kernels[0]) || !valid(w, x, out, n) ||
        rows == 0 || rows > 49152) return 0;
    for (uint32_t i = 0; i < rows; ++i)
        if (!kernels[method](w + i * n, x, out + i, n)) return 0;
    return 1;
}
