#ifndef SIANT_BENCH_COUNTER_H
#define SIANT_BENCH_COUNTER_H
#include <stdint.h>

enum fw_sample_status {
    FW_SAMPLE_OK, FW_SAMPLE_ARGUMENT, FW_SAMPLE_NO_COUNTER, FW_SAMPLE_CLOCK,
    FW_SAMPLE_TASK, FW_SAMPLE_STALLED, FW_SAMPLE_TIMEOUT, FW_SAMPLE_RANGE
};

struct fw_counter {
    void *context;
    int (*read_cycles)(void *, uint32_t *);
    /* Independent monotonic clock, microsecond ticks truncated downward.
     * Its duration must include the entire bracket, including interrupts. */
    int (*guard_us)(void *, uint64_t *);
    uint32_t max_hz, max_us;
};

struct fw_sample {
    uint64_t begin_us, end_us;
    uint32_t start, stop, cycles;
};

/* Single, synchronous, bounded call. Timeout detects an overrun on return
 * and cannot interrupt a blocked task. Integrators supply watchdog policy. */
enum fw_sample_status fw_measure(const struct fw_counter *counter, int (*call)(void *),
                                 void *task, struct fw_sample *raw);

int fw_dwt_enabled(uint32_t demcr, uint32_t ctrl);
/* Optional CMSIS adapter. Only link on a platform that already permits
 * privileged DWT reads and owns trace configuration. No register writes. */
int fw_read_dwt(void *context, uint32_t *value);

#endif
