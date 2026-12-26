/* Local, deterministic fixture for exercising the measurement interface.
 * No wall clock or emulated cycle estimate enters the synthetic counts. */
#include "smoke.h"
#include "dot.h"
#include <stdio.h>
#include <string.h>
#include <inttypes.h>

static int emit(unsigned index, unsigned nops)
{
    static const char *const names[] = {"empty", "dispatch", "kernel", "dsp", "traffic"};
    static const char *const access[] = {"regular", "read", "write", "copy"};
    int ok = nops ? fw_bench_prepare_nops(&bench_fixture, &scratch_axi, &scratch_dtcm, nops) :
                    fw_bench_prepare(&bench_fixture, &scratch_axi, &scratch_dtcm, index);
    if (!ok)
        return 0;
    const struct fw_bench_case *s = &bench_fixture.spec;
    struct synthetic_counter fake;
    struct fw_counter counter = synthetic(&fake);
    struct fw_sample sample;
    for (unsigned j = 0; j < 10; ++j)
        if (fw_bench_run(&bench_fixture, &counter, &sample) != FW_SAMPLE_OK)
            return 0;
    putchar('{');
    if (nops)
        printf("\"records\":%u,\"request_bytes\":%u,", nops, (unsigned)bench_fixture.request_bytes);
    printf("\"index\":%u,\"scope\":\"%s\",\"access\":\"%s\",\"op\":%u,\"fmt\":%u,"
           "\"flags\":%u,\"args\":[", index, names[s->scope], access[s->access],
           s->inst.op, s->inst.fmt, s->inst.flags);
    for (unsigned j = 0; j < 7; ++j)
        printf("%s%" PRIu32, j ? "," : "", s->inst.a[j]);
    printf("],\"arithmetic_base_cycles\":%" PRIu32 ",\"axi_bytes\":%" PRIu32 ",\"dtcm_bytes\":%" PRIu32
           ",\"signature\":%" PRIu32 ",\"warmups\":10,\"samples\":[", s->arithmetic_base_cycles,
           s->axi_bytes, s->dtcm_bytes, bench_fixture.signature);
    for (unsigned j = 0; j < 100; ++j) {
        if (fw_bench_run(&bench_fixture, &counter, &sample) != FW_SAMPLE_OK)
            return 0;
        printf("%s{\"start\":%" PRIu32 ",\"stop\":%" PRIu32 ",\"cycles\":%" PRIu32
               ",\"guard_us\":%" PRIu64 "}", j ? "," : "", sample.start, sample.stop,
               sample.cycles, sample.end_us - sample.begin_us);
    }
    puts("]}");
    return 1;
}

int main(int argc, char **argv)
{
    int sweep = argc == 2 && !strcmp(argv[1], "--nops");
    if (argc != 1 && !sweep)
        return 2;
    unsigned count = sweep ? 5 : fw_bench_count();
    int error = bench_cases();
    if (error) {
        fprintf(stderr, "bench smoke failed at line %d\n", error);
        return 1;
    }
    printf("{\"source\":\"synthetic_counter\",\"hardware_verified\":false,"
           "\"fit_eligible\":false,\"dsp_enabled\":%s,\"cases\":%u,\"compiler\":\"%s\"}\n",
           fw_bench_dsp_enabled() ? "true" : "false", count, __VERSION__);
    for (unsigned j = 0; j < count; ++j) {
        if (!emit(j, sweep ? 1u << j : 0)) {
            fprintf(stderr, "bench case %u failed\n", j);
            return 1;
        }
    }
    return 0;
}
