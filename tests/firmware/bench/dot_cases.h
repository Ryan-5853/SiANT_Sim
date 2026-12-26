#ifndef SIANT_TEST_DOT_CASES_H
#define SIANT_TEST_DOT_CASES_H
#include "dot.h"
#include <stddef.h>

static uint32_t dot_seed = 695761;
static uint32_t dot_random(void)
{
    dot_seed = dot_seed * UINT32_C(1664525) + UINT32_C(1013904223);
    return dot_seed;
}

static int dot_compare(const uint8_t *u, const uint8_t *v, uint32_t n, int32_t initial)
{
    struct fw_dot_result r = fw_bench_dot(u, v, n, initial);
    int64_t value = initial;
    for (uint32_t j = 0; j < n; ++j) {
        int x = u[j] > 127 ? u[j] - 256 : u[j];
        int y = v[j] > 127 ? v[j] - 256 : v[j];
        if (x == -128 || y == -128)
            return r.status == FW_DOT_INVALID_CODE && r.index == j;
        value += x * y;
        if (value < INT32_MIN || value > INT32_MAX)
            return r.status == FW_DOT_OVERFLOW && r.index == j;
    }
    return r.status == FW_DOT_OK && r.index == n && r.value == value;
}

#define CHECK_DOT(e) do { if (!(e)) return __LINE__; } while (0)
static int dot_cases(void)
{
    _Alignas(4) static const uint8_t a[] = {254, 3, 4, 251, 6}, b[] = {7, 248, 9, 10, 245};
    struct fw_dot_result result = fw_bench_dot(a, b, 5, 0);
    CHECK_DOT(result.status == FW_DOT_OK && result.value == -118 && result.groups == 1);
    CHECK_DOT(fw_bench_dot(NULL, b, 1, 0).status == FW_DOT_ARGUMENT);
    CHECK_DOT(fw_bench_dot(a, NULL, 1, 0).status == FW_DOT_ARGUMENT);
    CHECK_DOT(fw_bench_dot(a, b, 0, 0).status == FW_DOT_ARGUMENT);
    _Alignas(4) uint8_t u[2052], v[2052];
    for (size_t j = 0; j < sizeof u; ++j) {
        u[j] = (uint8_t)(dot_random() % 255 - 127);
        v[j] = (uint8_t)(dot_random() % 255 - 127);
    }
    const uint32_t lengths[] = {1, 2, 3, 4, 5, 7, 8, 15, 16, 31, 32, 63, 64, 65, 127, 257, 576, 1536, 2049};
    const int32_t bases[] = {0, 1048576, -1048576, INT32_MIN, INT32_MAX, INT32_MIN + 64516, INT32_MAX - 64516};
    for (size_t j = 0; j < sizeof lengths / sizeof *lengths; ++j)
        for (size_t k = 0; k < sizeof bases / sizeof *bases; ++k)
            for (unsigned p = 0; p < 4; ++p)
                for (unsigned q = 0; q < 4; ++q)
                    CHECK_DOT(dot_compare(u + p, v + q, lengths[j], bases[k]));
    for (unsigned j = 0; j < 256; ++j) {
        for (unsigned lane = 0; lane < 8; ++lane) {
            uint8_t x = u[lane], y = v[lane];
            u[lane] = j;
            CHECK_DOT(dot_compare(u, v, 8, 0));
            u[lane] = x;
            v[lane] = j;
            CHECK_DOT(dot_compare(u, v, 8, 0));
            v[lane] = y;
        }
    }
    for (unsigned j = 0; j < 4; ++j) {
        u[j] = 127;
        v[j] = (j & 1) ? 129 : 127;
    }
    /* Cancellation cannot hide overflow, nor can a later bad lane take precedence. */
    CHECK_DOT(fw_bench_dot(u, v, 4, INT32_MAX).status == FW_DOT_OVERFLOW);
    v[3] = 128;
    CHECK_DOT(dot_compare(u, v, 4, INT32_MAX));
    CHECK_DOT(dot_compare(u, v, 4, 0));
    v[0] = 129;
    CHECK_DOT(dot_compare(u, v, 4, INT32_MIN));
    return 0;
}
#undef CHECK_DOT
#endif
