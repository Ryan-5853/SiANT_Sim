/*
 * Independent, host-only verification of ordered binary32 row reductions.
 * An operand is an unsigned significand times an exact power of two, with
 * the sign carried separately. No floating-point operation drives the sum.
 */
#include <stdint.h>
#include <string.h>

#define SIGN UINT32_C(0x80000000)
#define ABS  UINT32_C(0x7fffffff)
#define INF  UINT32_C(0x7f800000)
#define UNIT UINT32_C(0x00800000)

static inline uint32_t word(const unsigned char *src) {
    uint32_t u;
    memcpy(&u, src, sizeof(u));
    return u;
}

static inline uint32_t significand(uint32_t a) {
    return (a & (UNIT - 1u)) | ((a & ABS) >= UNIT ? UNIT : 0);
}

static inline int power(uint32_t a) {
    int biased = (int)((a & ABS) >> 23);
    return biased ? biased - 150 : -149;
}

static uint32_t pack(uint32_t sign, uint64_t magnitude, int exponent) {
    if (!magnitude) return sign;
    const int top = 63 - __builtin_clzll(magnitude);
    int unbiased = top + exponent;
    if (unbiased > 127) return sign | INF;

    /* Subnormal spacing is 2^-149. Do not round at 24 bits and then
       round again to that coarser spacing. */
    int discard = unbiased < -126 ? -149 - exponent : top - 23;
    uint32_t rounded;
    if (discard >= 64) {
        /* A product has at most 48 bits, an aligned sum at most 55. */
        return sign;
    } else if (discard > 0) {
        uint64_t half = UINT64_C(1) << (discard - 1);
        uint64_t remainder = magnitude & (2*half - 1u);
        rounded = (uint32_t)(magnitude >> discard);
        if (remainder > half || (remainder == half && (rounded & 1u))) ++rounded;
    } else {
        rounded = (uint32_t)(magnitude << -discard);
    }
    if (unbiased < -126) return sign | rounded; /* Includes carry to minimum normal. */
    if (rounded == 2*UNIT) {
        rounded = UNIT;
        if (++unbiased > 127) return sign | INF;
    }
    return sign | ((uint32_t)(unbiased + 127) << 23) | (rounded - UNIT);
}

static inline uint32_t product(uint32_t a, uint32_t b) {
    return pack((a ^ b) & SIGN, (uint64_t)significand(a)*significand(b), power(a)+power(b));
}

static inline uint32_t add(uint32_t a, uint32_t b) {
    if ((a & ABS) < (b & ABS)) {
        uint32_t swap = b;
        b = a;
        a = swap;
    }
    if (!(b & ABS)) return (a & ABS) ? a : (a & b & SIGN);
    const int distance = power(a)-power(b);
    /* At a power-of-two boundary the nearer midpoint is 1/4 unit
       away. Beyond 30 shifts the smaller term is <2^(-7) units. */
    if (distance > 30) return a;
    uint64_t hi = (uint64_t)significand(a) << distance;
    uint64_t lo = significand(b);
    uint64_t mag = (a ^ b) & SIGN ? hi-lo : hi+lo;
    return mag ? pack(a & SIGN, mag, power(b)) : 0;
}

int integer_pair(uint32_t a, uint32_t b, int mul, uint32_t *out) {
    if (!out || (a & ABS) >= INF || (b & ABS) >= INF || (mul != 0 && mul != 1)) return 0;
    uint32_t value = mul ? product(a, b) : add(a, b);
    if ((value & ABS) >= INF) return 0;
    *out = value;
    return 1;
}

/* Input and result are native-endian uint32 words with binary32 encodings.
   A nonfinite operand or intermediate invalidates the whole matrix result. */
int integer_rows(const unsigned char *w, const unsigned char *x, uint32_t *out,
                 uint32_t rows, uint32_t width, uint64_t counts[5]) {
    if (!w || !x || !out || !counts || !width || width > 1536 || !rows || rows > 49152) return 0;
    for (uint32_t i = 0; i < rows; ++i) {
        uint32_t sum = 0;
        for (uint32_t k = 0; k < width; ++k) {
            uint32_t left = word(w + 4*(i*width+k));
            uint32_t right = word(x + 4*k);
            if ((left & ABS) >= INF || (right & ABS) >= INF) return 0;
            uint32_t term = product(left, right);
            if ((term & ABS) >= INF) return 0;
            sum = add(sum, term);
            if ((sum & ABS) >= INF) return 0;
            counts[0] += (term & ABS) == 0;
            counts[1] += term == SIGN;
            counts[2] += (term & ABS) != 0 && (term & ABS) < UNIT;
            counts[3] += (sum & ABS) == 0;
            counts[4] += (sum & ABS) != 0 && (sum & ABS) < UNIT;
        }
        out[i] = sum;
    }
    return 1;
}
