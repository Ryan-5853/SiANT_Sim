#include "counter.h"
#include <stdatomic.h>

int fw_dwt_enabled(uint32_t demcr, uint32_t ctrl)
{
    return (demcr & (1u << 24)) && !(ctrl & (1u << 25)) && (ctrl & 1u);
}

enum fw_sample_status fw_measure(const struct fw_counter *counter, int (*call)(void *),
                                 void *task, struct fw_sample *raw)
{
    if (!raw)
        return FW_SAMPLE_ARGUMENT;
    *raw = (struct fw_sample){0};
    if (!counter || !call || !counter->read_cycles || !counter->guard_us ||
        !counter->max_hz || !counter->max_us)
        return FW_SAMPLE_ARGUMENT;
    /* One extra us covers guard tick quantization. Reject a measurement
     * budget capable of hiding one or more complete counter wraps. */
    uint64_t limit = ((uint64_t)counter->max_us + 1) * counter->max_hz;
    if (limit > (uint64_t)UINT32_MAX * 1000000)
        return FW_SAMPLE_RANGE;
    void *ctx = counter->context;
    if (!counter->guard_us(ctx, &raw->begin_us))
        return FW_SAMPLE_CLOCK;
    if (!counter->read_cycles(ctx, &raw->start))
        return FW_SAMPLE_NO_COUNTER;
    atomic_signal_fence(memory_order_seq_cst);
    int ok = call(task);
    atomic_signal_fence(memory_order_seq_cst);
    if (!counter->read_cycles(ctx, &raw->stop))
        return FW_SAMPLE_NO_COUNTER;
    if (!counter->guard_us(ctx, &raw->end_us) || raw->end_us < raw->begin_us)
        return FW_SAMPLE_CLOCK;
    if (!ok)
        return FW_SAMPLE_TASK;
    uint64_t elapsed = raw->end_us - raw->begin_us;
    if (elapsed > counter->max_us)
        return FW_SAMPLE_TIMEOUT;
    uint32_t cycles = raw->stop - raw->start;
    if (!cycles)
        return FW_SAMPLE_STALLED;
    if ((uint64_t)cycles * 1000000 > (elapsed + 1) * counter->max_hz)
        return FW_SAMPLE_RANGE;
    raw->cycles = cycles;
    return FW_SAMPLE_OK;
}
