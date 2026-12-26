#ifndef SIANT_QWEN_KERNELS_H
#define SIANT_QWEN_KERNELS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Experimental numeric kernels. These are C function calls, not wire
 * commands. Counts are in floats unless specified in bytes. All buffers
 * belong to the caller and F32 buffers require 4-byte alignment.
 * There is no allocation, I/O or process state.
 * Separate outputs cannot alias inputs or each other. Operations explicitly
 * accepting an in/out vector modify only that vector. After any error the
 * caller discards temporary outputs and does not publish the position. */
enum siant_qwen_status {
    SIANT_QWEN_OK = 0, SIANT_QWEN_SHAPE, SIANT_QWEN_ALIGN, SIANT_QWEN_ALIAS,
    SIANT_QWEN_NUMERIC
};
enum { SIANT_QWEN_TILE_FLOATS = 16384, SIANT_QWEN_KEY = 128 };
typedef struct { const float* data; uint32_t count; } siant_qwen_input;
typedef struct { float* data; uint32_t count; } siant_qwen_output;
typedef struct { const uint8_t* data; uint32_t bytes; } siant_qwen_codes;

/* One row-major matrix tile of at most 64 KiB. Output and activation
 * lengths determine the row and column counts, respectively. */
enum siant_qwen_status siant_qwen_project(siant_qwen_output y, siant_qwen_input matrix,
                                         siant_qwen_input x);
/* One dynamic symmetric I8 scale per complete activation (zero -> 1).
 * The integer formats use two's complement and exclude -128 / -8.
 * Packed I4 stores the even column in the low nibble of each byte.
 * Each matrix tile occupies at most 64 KiB, excluding row scales. */
enum siant_qwen_status siant_qwen_quantize(uint8_t* codes, uint32_t bytes,
                                          siant_qwen_output scale, siant_qwen_input x);
enum siant_qwen_status siant_qwen_embedding(siant_qwen_output y, siant_qwen_codes row,
                                           float scale);
enum siant_qwen_status siant_qwen_qproject(siant_qwen_output y, siant_qwen_codes matrix,
                                          siant_qwen_input scales, siant_qwen_codes x,
                                          float x_scale, int bits);
/* eps=1e-6. Set unit_offset=1 for ordinary Qwen RMSNorm weights. */
enum siant_qwen_status siant_qwen_rms(siant_qwen_output x, siant_qwen_input gain,
                                     int unit_offset);
enum siant_qwen_status siant_qwen_l2(siant_qwen_output x, int query);
enum siant_qwen_status siant_qwen_rotate(siant_qwen_output x, uint32_t position);

/* Per-channel causal convolution with SiLU. History contains three raw
 * samples per channel. previous and next each have three time-major rows
 * of x.count channels, and weights are [channels,4]. */
enum siant_qwen_status siant_qwen_conv4(siant_qwen_output x, siant_qwen_input weights,
                                       siant_qwen_input previous, siant_qwen_output next);
/* Two outputs [sigmoid(b), exp(-exp(a_log)*softplus(a+dt_bias))]. */
enum siant_qwen_status siant_qwen_coefficients(siant_qwen_output pair, float a, float b,
                                              float dt_bias, float a_log);
/* In/out tile [128, y.count] is a local copy of the committed bank.
 * q and k are normalized, q includes the inverse square-root scale.
 * Scratch is the tile itself. The input bank remains untouched. */
enum siant_qwen_status siant_qwen_delta(siant_qwen_output tile, siant_qwen_output y,
                                       siant_qwen_input q, siant_qwen_input k,
                                       siant_qwen_input v, float beta, float decay);
/* y *= sigmoid(gate) when sigmoid_only=1, otherwise y *= SiLU(gate). */
enum siant_qwen_status siant_qwen_gate(siant_qwen_output y, siant_qwen_input gate,
                                      int sigmoid_only);
enum siant_qwen_status siant_qwen_add(siant_qwen_output y, siant_qwen_input x);

#ifdef __cplusplus
}
#endif
#endif
