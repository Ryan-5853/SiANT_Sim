#include "dot.h"
#include <limits.h>

#if defined(__GNUC__) && defined(__ARM_ARCH_7EM__) && defined(__ARM_FEATURE_DSP) && \
    __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#define DSP 1
#else
#define DSP 0
#endif

int fw_bench_dsp_enabled(void) { return DSP; }

static inline int signed_code(uint8_t x) { return x < 128 ? (int)x : (int)x - 256; }

static inline uint32_t packed(const uint8_t *aligned)
{
#if DSP
    uint32_t x;
    __builtin_memcpy(&x, __builtin_assume_aligned(aligned, 4), 4);
    return x;
#else
    return (uint32_t)aligned[0] | (uint32_t)aligned[1] << 8 |
           (uint32_t)aligned[2] << 16 | (uint32_t)aligned[3] << 24;
#endif
}

static inline int forbidden(uint32_t x)
{
    /* An input lane of 0x80 becomes zero. Test existence only, because a
     * borrow may set the next lane. Scalar replay identifies the first fault. */
    x ^= UINT32_C(0x80808080);
    return ((x - UINT32_C(0x01010101)) & ~x & UINT32_C(0x80808080)) != 0;
}

static inline int32_t group(uint32_t a, uint32_t b, int32_t sum)
{
#if DSP
    uint32_t even_a, even_b, odd_a, odd_b;
    __asm__("sxtb16 %0, %1" : "=r"(even_a) : "r"(a));
    __asm__("sxtb16 %0, %1" : "=r"(even_b) : "r"(b));
    __asm__("sxtb16 %0, %1, ror #8" : "=r"(odd_a) : "r"(a));
    __asm__("sxtb16 %0, %1, ror #8" : "=r"(odd_b) : "r"(b));
    __asm__("smlad %0, %1, %2, %3" : "=r"(sum) : "r"(even_a), "r"(even_b), "r"(sum) : "cc");
    __asm__("smlad %0, %1, %2, %3" : "=r"(sum) : "r"(odd_a), "r"(odd_b), "r"(sum) : "cc");
    return sum;
#else
    int even = signed_code(a) * signed_code(b) + signed_code(a >> 16) * signed_code(b >> 16);
    int odd = signed_code(a >> 8) * signed_code(b >> 8) + signed_code(a >> 24) * signed_code(b >> 24);
    return (sum + even) + odd;
#endif
}

struct fw_dot_result fw_bench_dot(const uint8_t *u, const uint8_t *v, uint32_t n, int32_t sum)
{
    if (!u || !v || !n)
        return (struct fw_dot_result){FW_DOT_ARGUMENT, 0, 0, 0};
    uint32_t i = 0, groups = 0;
    while (i < n) {
        /* Even/odd summation may reorder additions. Every partial sum in
         * either order remains in range within this conservative bound. */
        const int32_t margin = 4 * 127 * 127;
        if (n - i >= 4 && !(((uintptr_t)(u + i) | (uintptr_t)(v + i)) & 3u) &&
            sum >= INT32_MIN + margin && sum <= INT32_MAX - margin) {
            uint32_t a = packed(u + i), b = packed(v + i);
            if (!forbidden(a) && !forbidden(b)) {
                sum = group(a, b, sum);
                ++groups;
                i += 4;
                continue;
            }
        }
        /* No over-read, even when only a single valid byte remains. */
        int x = signed_code(u[i]), y = signed_code(v[i]);
        if (x == -128 || y == -128)
            return (struct fw_dot_result){FW_DOT_INVALID_CODE, i, groups, 0};
        int product = x * y;
        if ((product > 0 && sum > INT32_MAX - product) ||
            (product < 0 && sum < INT32_MIN - product))
            return (struct fw_dot_result){FW_DOT_OVERFLOW, i, groups, 0};
        sum += product;
        ++i;
    }
    return (struct fw_dot_result){FW_DOT_OK, n, groups, sum};
}
