#include "hal_scenarios.h"
#include <stdio.h>

int main(void)
{
    int line = hal_scenarios();
    if (line)
        fprintf(stderr, "hal_scenarios.h:%d\n", line);
    return line ? 1 : 0;
}
