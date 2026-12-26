#ifndef SIANT_BENCH_H
#define SIANT_BENCH_H

#include "compute_internal.h"
#include "counter.h"

/* Local fixture only. This is neither a command endpoint nor a new opcode. */
enum fw_bench_scope { FW_EMPTY, FW_DISPATCH, FW_KERNEL, FW_DSP, FW_TRAFFIC };
enum fw_bench_access { FW_REGULAR, FW_READ, FW_WRITE, FW_COPY };
enum { FW_BENCH_POOL_BYTES = 16384, FW_BENCH_MAX_RESULT = 4096 };

struct fw_bench_pool {
    _Alignas(32) uint8_t data[FW_BENCH_POOL_BYTES];
    uint8_t map[FW_BENCH_POOL_BYTES / 8];
};

struct fw_bench_case {
    enum fw_bench_scope scope;
    enum fw_bench_access access;
    struct fw_instruction inst;
    uint32_t arithmetic_base_cycles, axi_bytes, dtcm_bytes;
};

struct fw_bench {
    struct fw_bench_case spec;
    struct fw_layout layout;
    struct fw_compute node;
    uint32_t signature, read_sum;
    uint8_t request[FW_REQUEST_BYTES], reply[FW_REPLY_BYTES];
    uint8_t expected[FW_BENCH_MAX_RESULT];
    size_t received, request_bytes;
    unsigned nops;
    unsigned prepared;
};

unsigned fw_bench_count(void);
/* Exclusive scratch only. Place each arena in its corresponding memory when
 * targeting silicon. Do not bind live tensors or modify a prepared context. */
int fw_bench_prepare(struct fw_bench *bench, struct fw_bench_pool *axi,
                     struct fw_bench_pool *dtcm, unsigned index);
/* Separate dispatch series. Each accepted request contains 1..16 NOPs.
 * Retains the original 407-point single-record and memory suite. */
int fw_bench_prepare_nops(struct fw_bench *bench, struct fw_bench_pool *axi,
                          struct fw_bench_pool *dtcm, unsigned count);
/* Rechecks exact result bytes outside the measurement bracket. */
enum fw_sample_status fw_bench_run(struct fw_bench *bench, const struct fw_counter *counter,
                                   struct fw_sample *sample);

#endif
