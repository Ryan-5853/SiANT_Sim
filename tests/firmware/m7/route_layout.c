/* Read only constants from the pinned STM32CubeH7 headers. No code runs. */
#include <stddef.h>
#include <stdint.h>
#include "stm32h7xx_hal.h"

#define FIELD(type, name) offsetof(type, name), sizeof(((type *)0)->name)
__attribute__((section(".hal_fields"), used))
const uint32_t hal_fields[] = {
    FIELD(UART_HandleTypeDef, hdmatx), FIELD(UART_HandleTypeDef, gState),
    FIELD(DMA_HandleTypeDef, Instance), FIELD(DMA_HandleTypeDef, State), FIELD(DMA_HandleTypeDef, Lock),
    HAL_UART_STATE_READY, HAL_UART_STATE_BUSY_TX, HAL_DMA_STATE_READY, HAL_DMA_STATE_BUSY,
    HAL_UNLOCKED, HAL_LOCKED
};

_Static_assert(DMA_SxCR_TRBUFF == (1u << 20), "ES0491 USART DMA workaround");
_Static_assert(USART3_BASE == 0x40004800 && USART3_IRQn == 39, "USART3");
_Static_assert(DMA_REQUEST_USART3_RX == 45 && DMA_REQUEST_USART3_TX == 46, "DMAMUX");
_Static_assert(DMA1_Stream0_IRQn == 11 && DMA1_Stream1_IRQn == 12 && DMA1_Stream2_IRQn == 13,
               "DMA1 interrupt numbers");
