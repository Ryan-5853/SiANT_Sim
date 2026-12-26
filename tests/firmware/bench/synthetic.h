#ifndef SIANT_SYNTHETIC_COUNTER_H
#define SIANT_SYNTHETIC_COUNTER_H
#include "bench.h"

/* Deliberately uncorrelated with actual work. Every case uses precisely
 * the same sequence, including counter rollover. Never calibrate from it. */
struct synthetic_counter {
    uint32_t value, phase;
    uint64_t ticks;
};

static int synthetic_tick(void *context, uint32_t *value)
{
    struct synthetic_counter *fake = context;
    if (fake->phase++ % 2)
        fake->value += 97 + (fake->phase / 2) % 11;
    *value = fake->value;
    return 1;
}

static int synthetic_guard(void *context, uint64_t *us)
{
    struct synthetic_counter *fake = context;
    *us = fake->ticks++;
    return 1;
}

static struct fw_counter synthetic(struct synthetic_counter *s)
{
    *s = (struct synthetic_counter){.value = UINT32_MAX - 2000};
    return (struct fw_counter){s, synthetic_tick, synthetic_guard, 520000000, 20000};
}
#endif
