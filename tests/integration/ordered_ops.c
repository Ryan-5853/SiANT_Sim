/* Arithmetic interventions for an offline Transformers forward pass.
 * This library sees the live module inputs and weights only. It has no
 * access to a decoder image, simulator call or expected checkpoint. */
#include <float.h>
#include <fenv.h>
#include <math.h>
#include <stddef.h>

_Static_assert(sizeof(float) == 4 && FLT_MANT_DIG == 24 && FLT_RADIX == 2, "binary32");
_Static_assert(FLT_EVAL_METHOD == 0, "excess precision");

int rounding_ok(void) {
    volatile float tiny = FLT_MIN;
    return fegetround() == FE_TONEAREST && tiny * 0.5f > 0.0f;
}

/* The caller supplies non-aliasing tensors with exactly the sizes below.
 * A nonzero status invalidates the entire output of that call. */
static int finite_words(const float *p, size_t n) {
    if (!p) return 0;
    for (size_t i=0; i<n; ++i) if (!isfinite(p[i])) return 0;
    return 1;
}

/* At most eight tokens together, never reduce along a vector of K terms.
 * Each lane maintains the left-to-right sum of separately rounded products. */
int linear_f32(size_t n, size_t k, size_t m, const float *restrict x,
                const float *restrict w, float *restrict y) {
    float columns[2048][8];
    size_t start = 0;
    if (!n || n>512 || !k || k>2048 || !m || m>49152 || !y || !rounding_ok() ||
        !finite_words(x,n*k) || !finite_words(w,m*k)) return 1;
    for (; start + 8 <= n; start += 8) {
        for (size_t j=0; j<k; ++j)
            for (size_t i=0; i<8; ++i) columns[j][i] = x[(i+start)*k+j];
        for (size_t r=0; r<m; ++r) {
            float dst[8] = {0};
            for (size_t j=0; j<k; ++j)
                for (size_t i=0; i<8; ++i) dst[i] += w[r*k+j]*columns[j][i];
            for (size_t i=0; i<8; ++i) y[(i+start)*m+r] = dst[i];
        }
    }
    for (size_t i=start; i<n; ++i)
        for (size_t r=0; r<m; ++r) {
            float t = 0;
            for (size_t j=0; j<k; ++j) t += x[i*k+j]*w[r*k+j];
            y[i*m+r] = t;
        }
    return !finite_words(y,n*m);
}

int rms_f32(size_t n, size_t k, float eps, const float *x, const float *w, float *y) {
    if (!n || n>512 || !k || k>2048 || !isfinite(eps) || eps<=0 || !y || !rounding_ok() ||
        !finite_words(x,n*k) || !finite_words(w,k)) return 1;
    for (size_t i=0; i<n; ++i) {
        float z = 0;
        for (size_t j=0; j<k; ++j) z += x[i*k+j]*x[i*k+j];
        const float r = z/(float)k+eps;
        if (!isfinite(r) || r<=0) return 1;
        float inv = 1.0f / sqrtf(r);
        for (size_t j=0; j<k; ++j) y[i*k+j] = (x[i*k+j]*inv)*w[j];
    }
    return !finite_words(y,n*k);
}

int silu_f32(size_t n, const float *x, float *y) {
    if (!n || n>512*2048 || !y || !rounding_ok() || !finite_words(x,n)) return 1;
    for (size_t i=0; i<n; ++i) {
        float t = expf(-fabsf(x[i]));
        y[i] = x[i]*((x[i] >= 0 ? 1.0f : t)/(1.0f+t));
    }
    return !finite_words(y,n);
}

/* GQA with three query heads per KV head. q is already rotated. KV has
 * the entire causal prefix, with no access to uninitialized future rows. */
int heads_f32(size_t start, size_t n, const float *q, const float *k,
               const float *v, float *y) {
    if (start>=512 || !n || n>512-start || !y || !rounding_ok() || !finite_words(q,n*576) ||
        !finite_words(k,(start+n)*192) || !finite_words(v,(start+n)*192)) return 1;
    for (size_t i=0; i<n; ++i) {
        for (size_t h=0; h<9; ++h) {
            float acc[64];
            float denom = 1, peak = 0;
            const float *query = &q[(i*9+h)*64];
            for (size_t pos=0; pos<=start+i; ++pos) {
                const size_t p = (pos*3+h/3)*64;
                float score = 0;
                for (size_t j=0; j<64; ++j) score += query[j]*k[p+j];
                score *= 0.125f;
                if (!isfinite(score)) return 1;
                if (!pos) {
                    peak = score;
                    for (size_t j=0; j<64; ++j) acc[j] = v[p+j];
                    continue;
                }
                const float high = score > peak ? score : peak;
                if (!isfinite(peak-high) || !isfinite(score-high)) return 1;
                const float left = expf(peak-high), right = expf(score-high);
                denom = denom*left+right;
                for (size_t j=0; j<64; ++j) acc[j] = acc[j]*left+v[p+j]*right;
                peak = high;
            }
            for (size_t j=0; j<64; ++j) y[(i*9+h)*64+j] = acc[j]/denom;
        }
    }
    return !finite_words(y,n*576);
}
