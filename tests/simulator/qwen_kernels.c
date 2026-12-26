#include "siant/experimental/qwen_kernels.h"

#include <float.h>
#include <math.h>
#include <stdio.h>

#define TEST(expr) do { if (!(expr)) { fprintf(stderr, "%d: %s\n", __LINE__, #expr); return 1; } } while (0)
static siant_qwen_input in(const float* x, uint32_t n) {
    const siant_qwen_input b = {x, n};
    return b;
}
static siant_qwen_output out(float* x, uint32_t n) {
    const siant_qwen_output b = {x, n};
    return b;
}
static siant_qwen_codes codes(const uint8_t* x, uint32_t n) {
    const siant_qwen_codes b = {x, n};
    return b;
}

static int quantized(void) {
    const float ties[] = {-127, -3.5f, -2.5f, -0.5f, 0.5f, 1.5f, 2.5f, 127};
    const uint8_t expected[] = {129, 252, 254, 0, 0, 2, 2, 127};
    float zero[8] = {0}, scales[] = {0.5f, 0.25f}, y[4], s = 0;
    uint8_t q[8], w8[] = {255, 2, 253, 4, 249, 6, 251, 1};
    uint8_t w4[] = {0x2f, 0x4d, 0x69, 0x1b}, a[] = {1, 2, 255, 3};
    uint32_t j;
    TEST(siant_qwen_quantize(q, 8, out(&s, 1), in(ties, 8)) == SIANT_QWEN_OK);
    TEST(s == 1);
    for (j = 0; j < 8; ++j) TEST(q[j] == expected[j]);
    TEST(siant_qwen_quantize(q, 8, out(&s, 1), in(zero, 8)) == SIANT_QWEN_OK);
    TEST(s == 1);
    for (j = 0; j < 8; ++j) TEST(q[j] == 0);
    TEST(siant_qwen_quantize(q, 7, out(&s, 1), in(zero, 8)) == SIANT_QWEN_SHAPE);
    TEST(siant_qwen_quantize((uint8_t*)zero, 8, out(&s, 1), in(zero, 8)) == SIANT_QWEN_ALIAS);
    TEST(siant_qwen_quantize(q, 8, out(zero, 1), in(zero, 8)) == SIANT_QWEN_ALIAS);
    zero[0] = FLT_TRUE_MIN;
    TEST(siant_qwen_quantize(q, 8, out(&s, 1), in(zero, 8)) == SIANT_QWEN_NUMERIC);
    zero[0] = INFINITY;
    TEST(siant_qwen_quantize(q, 8, out(&s, 1), in(zero, 8)) == SIANT_QWEN_NUMERIC);
    TEST(siant_qwen_embedding(out(y, 4), codes(w8, 4), 2) == SIANT_QWEN_OK);
    TEST(y[0] == -2 && y[1] == 4 && y[2] == -6 && y[3] == 8);
    TEST(siant_qwen_embedding(out(y, 4), codes(w8, 4), 0) == SIANT_QWEN_NUMERIC);
    TEST(siant_qwen_embedding(out(y, 4), codes(w8, 3), 1) == SIANT_QWEN_SHAPE);
#define PROJECT(w, b, h) siant_qwen_qproject(out(y,2), codes(w,b), in(scales,2), codes(a,4), 2, h)
    TEST(PROJECT(w8, 8, 8) == SIANT_QWEN_OK);
    TEST(y[0] == 18 && y[1] == 6.5f);
    TEST(PROJECT(w4, 4, 4) == SIANT_QWEN_OK);
    TEST(y[0] == 18 && y[1] == 6.5f);
    TEST(PROJECT(w8, 8, 4) == SIANT_QWEN_SHAPE);
    TEST(PROJECT(w8, 8, 6) == SIANT_QWEN_SHAPE);
    TEST(PROJECT((uint8_t*)y, 8, 8) == SIANT_QWEN_ALIAS);
    w8[0] = 128;
    TEST(PROJECT(w8, 8, 8) == SIANT_QWEN_NUMERIC);
    TEST(siant_qwen_embedding(out(y, 4), codes(w8, 4), 2) == SIANT_QWEN_NUMERIC);
    w4[3] = 0x8f;
    TEST(PROJECT(w4, 4, 4) == SIANT_QWEN_NUMERIC);
    w4[3] = 0x18;
    TEST(PROJECT(w4, 4, 4) == SIANT_QWEN_NUMERIC);
    w4[3] = 0x1b;
    a[3] = 128;
    TEST(PROJECT(w4, 4, 4) == SIANT_QWEN_NUMERIC);
    a[3] = 3;
    scales[1] = NAN;
    TEST(PROJECT(w4, 4, 4) == SIANT_QWEN_NUMERIC);
    scales[1] = FLT_MAX;
    TEST(PROJECT(w4, 4, 4) == SIANT_QWEN_NUMERIC);
#undef PROJECT
    return 0;
}

int main(void) {
    float x[256] = {2, -1, 3}, y[256] = {0};
    TEST(quantized() == 0);
    const float matrix[6] = {1, 2, 3, -1, 0, 4};
    TEST(siant_qwen_project(out(y, 2), in(matrix, 6), in(x, 3)) == SIANT_QWEN_OK);
    TEST(y[0] == 9 && y[1] == 10);
    TEST(siant_qwen_project(out(y, 2), in(matrix, 5), in(x, 3)) == SIANT_QWEN_SHAPE);
    TEST(siant_qwen_project(out(y, 1), in(matrix, 16385), in(x, 3)) == SIANT_QWEN_SHAPE);
    TEST(siant_qwen_project(out(x + 1, 2), in(matrix, 6), in(x, 3)) == SIANT_QWEN_ALIAS);
    TEST(siant_qwen_project(out(NULL, 2), in(matrix, 6), in(x, 3)) == SIANT_QWEN_SHAPE);
    TEST(siant_qwen_gate(out(y, 2), in(y, 2), 0) == SIANT_QWEN_ALIAS);
    TEST(siant_qwen_add(out(y, 2), in(x, 2)) == SIANT_QWEN_OK);
    TEST(y[0] == 11 && y[1] == 9);
    TEST(siant_qwen_gate(out(y, 2), in(x + 3, 2), 1) == SIANT_QWEN_OK);
    TEST(y[0] == 5.5f && y[1] == 4.5f);
    TEST(siant_qwen_rms(out(y, 2), in(x + 3, 2), 0) == SIANT_QWEN_OK);
    TEST(y[0] == 0 && y[1] == 0);
    TEST(siant_qwen_rms(out(y, 2), in(x, 2), 2) == SIANT_QWEN_SHAPE);
    TEST(siant_qwen_l2(out(x, 127), 0) == SIANT_QWEN_SHAPE);
    TEST(siant_qwen_l2(out(x, 128), 0) == SIANT_QWEN_OK);
    TEST(fabsf(x[0] - 2 / sqrtf(14.0f + 1e-6f)) < 1e-6f);
    TEST(siant_qwen_rotate(out(x, 256), 512) == SIANT_QWEN_SHAPE);
    TEST(siant_qwen_rotate(out(x, 256), 0) == SIANT_QWEN_OK);

    {
        float sample[] = {3, 4}, next[6];
        const float history[] = {1, -1, 2, -2, 5, 6};
        const float weights[] = {1, 2, 3, 4, 0, 0, 0, 0};
        TEST(siant_qwen_conv4(out(sample, 2), in(weights, 8), in(history, 6), out(next, 6))
             == SIANT_QWEN_OK);
        TEST(sample[0] == 32 && sample[1] == 0);
        TEST(next[0] == 2 && next[1] == -2 && next[2] == 5 && next[3] == 6);
        TEST(next[4] == 3 && next[5] == 4);
        TEST(siant_qwen_conv4(out(sample, 2), in(weights, 8), in(next, 6), out(next, 6))
             == SIANT_QWEN_ALIAS);
    }
    TEST(siant_qwen_coefficients(out(y, 2), 0, 0, 0, 0) == SIANT_QWEN_OK);
    TEST(y[0] == 0.5f && y[1] == 0.5f);
    TEST(siant_qwen_coefficients(out(y, 2), 0, INFINITY, 0, 0) == SIANT_QWEN_NUMERIC);
    TEST(siant_qwen_coefficients(out(y, 2), 0, 0, 0, FLT_MAX) == SIANT_QWEN_NUMERIC);
    {
        float tile[128] = {2}, q[128] = {1}, k[128] = {1}, v[1] = {5};
        TEST(siant_qwen_delta(out(tile, 128), out(y, 1), in(q, 128), in(k, 128),
                              in(v, 1), 0.5f, 0.5f) == SIANT_QWEN_OK);
        TEST(y[0] == 3 && tile[0] == 3);
        TEST(siant_qwen_delta(out(tile, 128), out(y, 1), in(q, 128), in(k, 128),
                              in(v, 1), NAN, 1) == SIANT_QWEN_NUMERIC);
        TEST(siant_qwen_delta(out(tile, 128), out(tile, 1), in(q, 128), in(k, 128),
                              in(v, 1), 1, 1) == SIANT_QWEN_ALIAS);
    }
    return 0;
}
