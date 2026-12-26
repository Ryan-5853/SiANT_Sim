#include "dot_cases.h"
#include <stdio.h>

int main(void)
{
    int result = dot_cases();
    if (result)
        fprintf(stderr, "Q8 dot mismatch at line %d\n", result);
    else
        printf("Q8 dot -118, ARM DSP=%d\n", fw_bench_dsp_enabled());
    return result != 0;
}
