#ifndef SIANT_BENCH_DOT_H
#define SIANT_BENCH_DOT_H
#include <stdint.h>

/* Standalone checked Q8 prototype, outside the production kernel selection. */
enum fw_dot_status { FW_DOT_OK, FW_DOT_ARGUMENT, FW_DOT_INVALID_CODE, FW_DOT_OVERFLOW };
struct fw_dot_result {
    enum fw_dot_status status;
    uint32_t index;       /* first bad element, or length on success */
    uint32_t groups;      /* checked groups of four, including portable emulation */
    int32_t value;        /* only meaningful on success */
};

/* Both input spans must be readable for exactly n bytes. Initial is the
 * optional I32 accumulator. No output store on error. */
struct fw_dot_result fw_bench_dot(const uint8_t *u, const uint8_t *v, uint32_t n, int32_t initial);
int fw_bench_dsp_enabled(void);

#endif
