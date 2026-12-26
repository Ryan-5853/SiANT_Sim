/* Optional, compile-only in CI. Read only an already running, accessible
 * cycle counter. This module never enables the trace unit, unlocks registers,
 * changes interrupt state or touches a physical transport. */
#include "counter.h"
#include "stm32h723xx.h"

_Static_assert(CoreDebug_DEMCR_TRCENA_Msk == 1u << 24, "unexpected trace mask");
_Static_assert(DWT_CTRL_NOCYCCNT_Msk == 1u << 25, "unexpected availability mask");
_Static_assert(DWT_CTRL_CYCCNTENA_Msk == 1u, "unexpected counter mask");
_Static_assert(sizeof DWT->CYCCNT == sizeof(uint32_t), "expected 32-bit CYCCNT");

int fw_read_dwt(void *context, uint32_t *value)
{
    (void)context;
    if (!value)
        return 0;
    uint32_t demcr = CoreDebug->DEMCR;
    if (!(demcr & CoreDebug_DEMCR_TRCENA_Msk) || !fw_dwt_enabled(demcr, DWT->CTRL))
        return 0;
    __DSB();
    __ISB();
    *value = DWT->CYCCNT;
    __ISB();
    return 1;
}
