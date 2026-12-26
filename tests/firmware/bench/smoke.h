#ifndef SIANT_TEST_BENCH_SMOKE_H
#define SIANT_TEST_BENCH_SMOKE_H
#include "synthetic.h"

static struct fw_bench_pool scratch_axi, scratch_dtcm;
static struct fw_bench bench_fixture;

#define CHECK_BENCH(x) do { if (!(x)) return __LINE__; } while (0)
static int bench_cases(void)
{
    struct synthetic_counter fake;
    struct fw_counter counter = synthetic(&fake);
    struct fw_sample sample;
    CHECK_BENCH(!fw_bench_prepare(&bench_fixture, &scratch_axi, &scratch_axi, 0));
    CHECK_BENCH(!fw_bench_prepare(&bench_fixture, &scratch_axi, &scratch_dtcm, fw_bench_count()));
    CHECK_BENCH(!fw_bench_prepare_nops(&bench_fixture, &scratch_axi, &scratch_dtcm, 0));
    CHECK_BENCH(!fw_bench_prepare_nops(&bench_fixture, &scratch_axi, &scratch_dtcm, FW_MAX_RECORDS + 1));
    for (unsigned n = 1; n <= FW_MAX_RECORDS; ++n) {
        CHECK_BENCH(fw_bench_prepare_nops(&bench_fixture, &scratch_axi, &scratch_dtcm, n));
        for (unsigned k = 1; k <= 2; ++k) {
            CHECK_BENCH(fw_bench_run(&bench_fixture, &counter, &sample) == FW_SAMPLE_OK);
            CHECK_BENCH(bench_fixture.node.ep.executions == n * k);
            CHECK_BENCH(bench_fixture.request_bytes == 20 + 32 * n && bench_fixture.request[6] == n);
        }
    }
    for (unsigned j = 0; j < fw_bench_count(); ++j) {
        CHECK_BENCH(fw_bench_prepare(&bench_fixture, &scratch_axi, &scratch_dtcm, j));
        for (unsigned k = 0; k < 2; ++k) {
            CHECK_BENCH(fw_bench_run(&bench_fixture, &counter, &sample) == FW_SAMPLE_OK);
            CHECK_BENCH(sample.cycles >= 97 && sample.cycles <= 107);
        }
        if (bench_fixture.layout.writes) {
            bench_fixture.expected[0] ^= 1;
            CHECK_BENCH(fw_bench_run(&bench_fixture, &counter, &sample) == FW_SAMPLE_TASK);
        }
    }
    return 0;
}
#undef CHECK_BENCH
#endif
