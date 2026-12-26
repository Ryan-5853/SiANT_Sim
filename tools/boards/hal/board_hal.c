/* Command-only transport for the verified H723ZE CubeMX lab template.
 * GPIO, RCC, UART, DMA, NVIC and the HAL timebase belong to CubeMX.
 * The bridge owns two DMA buffers and the circular RX consumer only. */
#include "main.h"
#include "command.h"
#include "board.h"

extern UART_HandleTypeDef huart3;

_Static_assert(FLASH_OPTSR2_CPUFREQ_BOOST == 4u && FLASH_OPTSR2_TCM_AXI_SHARED == 3u, "H723 options");
_Static_assert(PWR_CSR1_ACTVOSRDY == (1u << 13) && PWR_CR3_LDOEN == 2u, "LDO readiness");
_Static_assert(RCC_AHB2ENR_SRAM2EN == (1u << 30), "SRAM2 clock");
_Static_assert(D2_AHBSRAM2_BASE == 0x30004000u, "H723 D2 SRAM2 expected");
_Static_assert(RX_BYTES == 2048 && TX_BYTES == 64 && FW_REPLY_BYTES <= TX_BYTES,
               "command ring contract");
_Static_assert((RX_STREAM == 0 || RX_STREAM == 2) && TX_STREAM == 1, "DMA streams");
_Static_assert(RX_REQUEST == DMA_REQUEST_USART3_RX && TX_REQUEST == DMA_REQUEST_USART3_TX,
               "DMAMUX request");
_Static_assert(AXI_BYTES == 262144 && DTCM_BYTES == 98304, "fixed lab pools");
_Static_assert(NODE_ID == 0 && UART_BRR == 40 && FRAME_TIMEOUT_MS == 20, "command profile");

volatile uint32_t io_fault;
static volatile uint32_t rx_turns, tx_complete;
static uint32_t consumed;
static uint8_t rx_buffer[RX_BYTES] __attribute__((section(".dma_rx"), aligned(32)));
static uint8_t tx_buffer[TX_BYTES] __attribute__((section(".dma_tx"), aligned(32)));

_Noreturn void board_fatal(uint32_t reason)
{
    __disable_irq();
    siant_diagnostic.fault = reason;
    __DSB();
    for (;;) __WFI();
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *uart)
{
    if (uart == &huart3)
        io_fault = 0x400u | uart->ErrorCode;
}

void HAL_UART_RxCpltCallback(UART_HandleTypeDef *uart)
{
    if (uart == &huart3)
        ++rx_turns;
}

void HAL_UART_TxCpltCallback(UART_HandleTypeDef *uart)
{
    /* Normal TX DMA calls this via UART TC after the last byte is shifted out. */
    if (uart == &huart3)
        tx_complete = 1;
}

void board_init(void)
{
    siant_diagnostic.stage = 2;
    if (SystemCoreClock != CPU_HZ || (SCB->CCR & (SCB_CCR_DC_Msk | SCB_CCR_IC_Msk)) ||
        (MPU->CTRL & MPU_CTRL_ENABLE_Msk) || (FLASH->OPTSR2_CUR & 7u) ||
        (FLASH->ACR & (FLASH_ACR_LATENCY | FLASH_ACR_WRHIGHFREQ)) !=
            (FLASH_LATENCY | (FLASH_WRHIGHFREQ << FLASH_ACR_WRHIGHFREQ_Pos)) ||
        huart3.Instance != USART3 || USART3->BRR != UART_BRR || !huart3.hdmarx || !huart3.hdmatx ||
        huart3.hdmarx->Instance != (RX_STREAM ? DMA1_Stream2 : DMA1_Stream0) ||
        huart3.hdmatx->Instance != DMA1_Stream1 ||
        huart3.hdmarx->Init.Request != RX_REQUEST || huart3.hdmatx->Init.Request != TX_REQUEST ||
        huart3.hdmarx->Init.Mode != DMA_CIRCULAR || huart3.hdmatx->Init.Mode != DMA_NORMAL)
        board_fatal(0x501u);
    __HAL_RCC_D2SRAM2_CLK_ENABLE();
    __DSB();
    if (!__HAL_RCC_D2SRAM2_IS_CLK_ENABLED() ||
        (uintptr_t)rx_buffer != D2_AHBSRAM2_BASE || (uintptr_t)tx_buffer != D2_AHBSRAM2_BASE + RX_BYTES)
        board_fatal(0x502u);
    if (HAL_UART_Receive_DMA(&huart3, rx_buffer, sizeof rx_buffer) != HAL_OK)
        board_fatal(0x503u);
}

int board_receive(uint8_t *byte)
{
    DMA_HandleTypeDef *rx = huart3.hdmarx;
    const uint32_t turns = rx_turns;
    const uint32_t left = __HAL_DMA_GET_COUNTER(rx);
    /* TC may be pending while NDTR has already reloaded. The IRQ owns the wrap
       counter; retry in the main loop if it changes across our snapshot. */
    if (__HAL_DMA_GET_FLAG(rx, __HAL_DMA_GET_TC_FLAG_INDEX(rx)) || rx_turns != turns || !left)
        return 0;
    const uint32_t pending = turns * RX_BYTES + RX_BYTES - left - consumed;
    if (left > RX_BYTES || pending >= RX_BYTES)
        board_fatal(11);
    if (!pending)
        return 0;
    __DMB();
    *byte = ((volatile uint8_t *)rx_buffer)[consumed % RX_BYTES];
    ++consumed;
    return 1;
}

void board_send(const uint8_t *bytes)
{
    /* Only this foreground loop starts TX. The DMA source remains owned by
       the previous transfer until the stream and UART TC path are idle.
       HAL_UART_GetState also includes our continuously active RX side. */
    const DMA_HandleTypeDef *tx = huart3.hdmatx;
    if (huart3.gState != HAL_UART_STATE_READY || !tx || tx->Instance != DMA1_Stream1 ||
        tx->State != HAL_DMA_STATE_READY || tx->Lock != HAL_UNLOCKED ||
        (DMA1_Stream1->CR & DMA_SxCR_EN) || (USART3->CR3 & USART_CR3_DMAT) ||
        (USART3->CR1 & USART_CR1_TCIE))
        board_fatal(12);
    __DMB();
    for (unsigned i = 0; i < FW_REPLY_BYTES; ++i)
        tx_buffer[i] = bytes[i];
    tx_complete = 0;
    __DMB();
    if (HAL_UART_Transmit_DMA(&huart3, tx_buffer, FW_REPLY_BYTES) != HAL_OK)
        board_fatal(12);
    const uint32_t start = HAL_GetTick();
    uint32_t budget = CPU_HZ / 4u;
    while (!tx_complete) {
        if (io_fault)
            board_fatal(io_fault);
        if ((uint32_t)(HAL_GetTick() - start) >= FRAME_TIMEOUT_MS || !--budget)
            board_fatal(13);
    }
    __DMB();
}
