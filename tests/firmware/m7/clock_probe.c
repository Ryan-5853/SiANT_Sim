/* Read-only frequency queries on a copy of the synthetic RCC registers.
 * No startup, vectors, commands, or peripheral initialization. */
#include "stm32h7xx_hal.h"

_Static_assert(HSE_VALUE == 25000000, "expected the reference H723ZE crystal setting");

volatile uint32_t clock_samples[9];

void clock_probe(void)
{
    SystemCoreClockUpdate();
    clock_samples[0] = SystemCoreClock;
    clock_samples[1] = SystemD2Clock;
    clock_samples[2] = HAL_RCC_GetSysClockFreq();
    clock_samples[3] = HAL_RCC_GetHCLKFreq();
    clock_samples[4] = HAL_RCC_GetPCLK1Freq();
    clock_samples[5] = HAL_RCC_GetPCLK2Freq();
    clock_samples[6] = HAL_RCCEx_GetD1PCLK1Freq();
    clock_samples[7] = HAL_RCCEx_GetD3PCLK1Freq();
    /* H7 v1.13.1's generic GetPeriphCLKFreq has no USART3 case.
     * Follow UART_SetConfig's selected clock source and getter instead. */
    UART_HandleTypeDef uart;
    UART_ClockSourceTypeDef source;
    uart.Instance = USART3;
    UART_GETCLOCKSOURCE((&uart), source);
    if (source == UART_CLOCKSOURCE_PLL2) {
        PLL2_ClocksTypeDef frequencies;
        HAL_RCCEx_GetPLL2ClockFreq(&frequencies);
        clock_samples[8] = frequencies.PLL2_Q_Frequency;
    } else if (source == UART_CLOCKSOURCE_D2PCLK1) {
        clock_samples[8] = HAL_RCC_GetPCLK1Freq();
    } else {
        clock_samples[8] = 0;
    }
}
