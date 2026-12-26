/* Test executable for a CPU model. All clocks are synthetic. No vectors. */
#include "bench.h"
#include "dot.h"

struct fw_bench_pool bench_axi __attribute__((section(".axi")));
struct fw_bench_pool bench_dtcm __attribute__((section(".dtcm")));
static struct fw_bench bench;
uint32_t case_words[16], sample_words[9];

struct guard {
    uint32_t times[2], failed, calls;
};

static int read_us(void *context, uint64_t *value)
{
    struct guard *g = context;
    if (g->calls >= 2)
        return 0;
    unsigned index = g->calls++;
    if (g->failed == index + 1)
        return 0;
    *value = UINT64_C(0xfffffff0) + g->times[index];
    return 1;
}

unsigned dwt_count(void)
{
    return fw_bench_dsp_enabled() && !fw_read_dwt(NULL, NULL) ? fw_bench_count() : 0;
}

int dwt_prepare(unsigned index, unsigned nops)
{
    int ok = nops ? fw_bench_prepare_nops(&bench, &bench_axi, &bench_dtcm, nops) :
                    fw_bench_prepare(&bench, &bench_axi, &bench_dtcm, index);
    if (!ok)
        return 0;
    const struct fw_bench_case *s = &bench.spec;
    case_words[0] = s->scope;
    case_words[1] = s->access;
    case_words[2] = s->inst.op;
    case_words[3] = s->inst.fmt;
    case_words[4] = s->inst.flags;
    for (unsigned j = 0; j < 7; ++j)
        case_words[5 + j] = s->inst.a[j];
    case_words[12] = s->arithmetic_base_cycles;
    case_words[13] = s->axi_bytes;
    case_words[14] = s->dtcm_bytes;
    case_words[15] = bench.signature;
    return 1;
}

unsigned dwt_sample(uint32_t start_us, uint32_t end_us, uint32_t max_us, uint32_t failed)
{
    struct guard g = {{start_us, end_us}, failed, 0};
    struct fw_counter counter = {&g, fw_read_dwt, read_us, 520000000, max_us};
    struct fw_sample raw = {0};
    uint32_t before = bench.node.ep.executions;
    enum fw_sample_status status = fw_bench_run(&bench, &counter, &raw);
    sample_words[0] = raw.start;
    sample_words[1] = raw.stop;
    sample_words[2] = raw.cycles;
    sample_words[3] = (uint32_t)raw.begin_us;
    sample_words[4] = (uint32_t)(raw.begin_us >> 32);
    sample_words[5] = (uint32_t)raw.end_us;
    sample_words[6] = (uint32_t)(raw.end_us >> 32);
    sample_words[7] = g.calls;
    sample_words[8] = bench.node.ep.executions - before;
    return status;
}
