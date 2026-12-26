#include "counter.h"
#include <stdio.h>
#include <stddef.h>

struct synthetic {
    uint32_t first, last;
    uint64_t begin, end;
    int calls, ticks, guards, fail_tick, fail_guard, fail_call;
};

static int read_cycles(void *context, uint32_t *result)
{
    struct synthetic *s = context;
    *result = s->ticks ? s->last : s->first;
    return ++s->ticks != s->fail_tick;
}

static int guard_us(void *context, uint64_t *result)
{
    struct synthetic *s = context;
    *result = s->guards ? s->end : s->begin;
    return ++s->guards != s->fail_guard;
}

static int call(void *context)
{
    struct synthetic *s = context;
    ++s->calls;
    return !s->fail_call;
}

#define REQUIRE(expr) do { if (!(expr)) { fprintf(stderr, "line %d\n", __LINE__); return 1; } } while (0)

int main(void)
{
    struct synthetic s = {0};
    struct fw_counter c = {&s, read_cycles, guard_us, 520000000, 20000};
    struct fw_sample raw = {0};
    REQUIRE(!fw_dwt_enabled(0, 1));
    REQUIRE(!fw_dwt_enabled(1u << 24, 0));
    REQUIRE(!fw_dwt_enabled(1u << 24, 1u | (1u << 25)));
    REQUIRE(fw_dwt_enabled(1u << 24, 1));
    REQUIRE(fw_measure(NULL, call, &s, &raw) == FW_SAMPLE_ARGUMENT);
    REQUIRE(fw_measure(&c, NULL, &s, &raw) == FW_SAMPLE_ARGUMENT);
    REQUIRE(fw_measure(&c, call, &s, NULL) == FW_SAMPLE_ARGUMENT);
    c.max_us = 8259552;
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_RANGE);
    c.max_us = 20000;
    REQUIRE(!s.calls);
    for (int j = 1; j <= 2; ++j) {
        s = (struct synthetic){.fail_guard = j};
        REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_CLOCK && s.calls == j - 1);
        s = (struct synthetic){.fail_tick = j};
        REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_NO_COUNTER && s.calls == j - 1);
    }
    s = (struct synthetic){.fail_call = 1};
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_TASK);
    s = (struct synthetic){0};
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_STALLED);
    s = (struct synthetic){.begin = 50, .end = 49};
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_CLOCK);
    s = (struct synthetic){.end = 20001, .last = 1};
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_TIMEOUT);
    s = (struct synthetic){.last = 521};
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_RANGE);
    REQUIRE(raw.start == 0 && raw.stop == 521 && !raw.cycles);
    s = (struct synthetic){.first = UINT32_MAX - 19, .last = 500};
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_OK);
    REQUIRE(raw.start == UINT32_MAX - 19 && raw.stop == 500 && raw.cycles == 520);
    s = (struct synthetic){.first = 17, .last = 10400017, .begin = 123, .end = 20123};
    REQUIRE(fw_measure(&c, call, &s, &raw) == FW_SAMPLE_OK);
    REQUIRE(raw.begin_us == 123 && raw.end_us == 20123 && raw.cycles == 10400000);
    return 0;
}
