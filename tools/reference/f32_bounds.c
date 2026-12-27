/* Offline diagnostic only: certify a nearest binary32 rounding by enclosing
 * the exact real result in a pair of independently directed MPFR bounds. */
#include <float.h>
#include <math.h>
#include <mpfr.h>
#include <stdint.h>
#include <string.h>

_Static_assert(sizeof(float) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24, "binary32 required");

const char *version(void) { return mpfr_get_version(); }

static int finish(mpfr_srcptr lower, mpfr_srcptr upper, float *out) {
    float a = mpfr_get_flt(lower, MPFR_RNDN);
    float b = mpfr_get_flt(upper, MPFR_RNDN);
    if (!isfinite(a) || memcmp(&a, &b, sizeof(a)) != 0) return -1;
    *out = a;
    return 1;
}

/* Domain of the stable SiLU and online softmax exponent, or real sqrt. */
int scalar(float x, int root, float *out) {
    if (!out || !isfinite(x) || (root == 0 ? x > 0 : root != 1 || x < 0)) return 0;
    mpfr_t v, lo, hi;
    mpfr_inits2(160, v, lo, hi, (mpfr_ptr)0);
    mpfr_set_flt(v, x, MPFR_RNDN); /* Exact: v has more than 24 significant bits. */
    if (root) {
        mpfr_sqrt(lo, v, MPFR_RNDD);
        mpfr_sqrt(hi, v, MPFR_RNDU);
    } else {
        mpfr_exp(lo, v, MPFR_RNDD);
        mpfr_exp(hi, v, MPFR_RNDU);
    }
    int status = finish(lo, hi, out);
    mpfr_clears(v, lo, hi, (mpfr_ptr)0);
    return status;
}

/* SmolLM2: angle = position * 100000 ^ (-j/32).  Both sin and cos have
 * |derivative| <= 1, even across extrema. Enlarge the bounds at the left
 * angle by the full interval width before checking the final rounding. */
int table(uint32_t position, uint32_t j, int sine, float *out) {
    if (!out || position >= 512 || j >= 32 || (sine != 0 && sine != 1)) return 0;
    mpfr_t base, power, a, b, width, lo, hi;
    mpfr_inits2(160, base, power, a, b, width, lo, hi, (mpfr_ptr)0);
    mpfr_set_ui(base, 100000, MPFR_RNDN);
    mpfr_set_si(power, -(long)j, MPFR_RNDN);
    mpfr_div_2ui(power, power, 5, MPFR_RNDN);
    mpfr_pow(a, base, power, MPFR_RNDD);
    mpfr_pow(b, base, power, MPFR_RNDU);
    mpfr_mul_ui(a, a, position, MPFR_RNDD);
    mpfr_mul_ui(b, b, position, MPFR_RNDU);
    mpfr_sub(width, b, a, MPFR_RNDU);
    if (sine) {
        mpfr_sin(lo, a, MPFR_RNDD);
        mpfr_sin(hi, a, MPFR_RNDU);
    } else {
        mpfr_cos(lo, a, MPFR_RNDD);
        mpfr_cos(hi, a, MPFR_RNDU);
    }
    if (!mpfr_zero_p(width)) {
        mpfr_sub(lo, lo, width, MPFR_RNDD);
        mpfr_add(hi, hi, width, MPFR_RNDU);
    }
    int status = finish(lo, hi, out);
    mpfr_clears(base, power, a, b, width, lo, hi, (mpfr_ptr)0);
    return status;
}

/* Differential check of the separate integer implementation. An exact
 * binary32 sum needs at most 278 bits and a product at most 48. */
int exact_pair(uint32_t a, uint32_t b, int mul, uint32_t *out) {
    if (!out || (mul != 0 && mul != 1)) return 0;
    float x, y;
    memcpy(&x, &a, 4);
    memcpy(&y, &b, 4);
    if (!isfinite(x) || !isfinite(y)) return 0;
    mpfr_t left, right, result;
    mpfr_inits2(320, left, right, result, (mpfr_ptr)0);
    mpfr_set_flt(left, x, MPFR_RNDN);
    mpfr_set_flt(right, y, MPFR_RNDN);
    int inexact = mul ? mpfr_mul(result, left, right, MPFR_RNDN)
                      : mpfr_add(result, left, right, MPFR_RNDN);
    float rounded = mpfr_get_flt(result, MPFR_RNDN);
    mpfr_clears(left, right, result, (mpfr_ptr)0);
    if (inexact) return -1;
    if (!isfinite(rounded)) return 0;
    memcpy(out, &rounded, 4);
    return 1;
}
