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

int main(void) {
    float x[256] = {2, -1, 3}, y[256] = {0};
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
