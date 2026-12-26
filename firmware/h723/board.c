/* Only the cold-reset STM32H723ZET6 command profile in docs/progress/firmware.md.
 * Register positions from RM0468 and ST's H723 device definitions. No HAL.
 * No option, erase, program or debugger operations. */
#include "board.h"
#include "command.h"

#define REG(addr) (*(volatile uint32_t *)(uintptr_t)(addr))
#define BIT(n) (UINT32_C(1) << (n))
#define RCC(off) REG(0x58024400u + (off))
#define PWR(off) REG(0x58024800u + (off))
#define FLASH_ACR REG(0x52002000u)
#define UART(off) REG(0x40004800u + (off))
#define DMA(off) REG(0x40020000u + (off))
#define MUX(s) REG(0x40020800u + 4u * (s))
#define STREAM(s, off) DMA(0x10u + 0x18u * (s) + (off))
#define BARRIER() __asm volatile ("dsb sy" ::: "memory")

volatile uint32_t milliseconds, io_fault;
static volatile uint32_t rx_turns, tx_complete;
static uint32_t consumed, rx_index;
static volatile uint8_t rx_buffer[RX_BYTES] __attribute__((section(".dma_rx"), aligned(32)));
static volatile uint8_t tx_buffer[TX_BYTES] __attribute__((section(".dma_tx"), aligned(32)));

_Noreturn void board_fatal(uint32_t reason)
{
    __asm volatile ("cpsid i" ::: "memory");
    siant_diagnostic.fault = reason;
    BARRIER();
    for (;;)
        __asm volatile ("wfi");
}

void Default_Handler(void)
{
    uint32_t vector;
    __asm volatile ("mrs %0, ipsr" : "=r"(vector));
    board_fatal(0x10000u | vector);
}

__attribute__((section(".itcm"))) void SysTick_Handler(void)
{
    ++milliseconds;
}

static void wait_mask(volatile uint32_t *reg, uint32_t mask, uint32_t value, uint32_t reason)
{
    /* Bounded even before SysTick is operational. */
    for (unsigned n = 0; n < 4000000u; ++n)
        if ((*reg & mask) == value)
            return;
    board_fatal(reason);
}

static void clock_start(void)
{
    /* This profile keeps both caches and MPU in their disabled reset state. */
    if ((REG(0xe000ed14u) & (BIT(16) | BIT(17))) || (REG(0xe000ed94u) & 1u))
        board_fatal(2);
    /* LDO selection is performed before SRAM writes by Reset_Handler. */
    wait_mask(&PWR(0x04), BIT(13), BIT(13), 3);
    PWR(0x18) &= ~(3u << 14); /* H72x VOS0 */
    wait_mask(&PWR(0x18), (3u << 14) | BIT(13), BIT(13), 4);
    /* RM0468 Table 16: VOS0, AXI 260 MHz needs 3 WS and delay 11b. */
    const uint32_t timing = (FLASH_WRHIGHFREQ << 4) | FLASH_LATENCY;
    FLASH_ACR = (FLASH_ACR & ~0x3fu) | timing;
    wait_mask(&FLASH_ACR, 0x3fu, timing, 5);
    RCC(0x00) |= BIT(16); /* HSE crystal */
    wait_mask(&RCC(0x00), BIT(17), BIT(17), 6);
    RCC(0x28) = 2u | (PLL1_M << 4) | (PLL2_M << 12);
    /* Wide VCO, both reference clocks in 4..8 MHz, PLL1P and PLL2Q. */
    RCC(0x2c) = (2u << 2) | (2u << 6) | BIT(16) | BIT(20);
    RCC(0x30) = (PLL1_N - 1u) | ((PLL1_P - 1u) << 9) | BIT(16) | BIT(24);
    RCC(0x38) = (PLL2_N - 1u) | BIT(9) | ((PLL2_Q - 1u) << 16) | BIT(24);
    RCC(0x00) |= BIT(24) | BIT(26);
    wait_mask(&RCC(0x00), BIT(25) | BIT(27), BIT(25) | BIT(27), 7);
    RCC(0x18) = BIT(3) | BIT(6);  /* CPU /1, HCLK /2, APB3 /2 */
    RCC(0x1c) = BIT(6) | BIT(10); /* APB1 and APB2 /2 */
    RCC(0x20) = BIT(6);           /* APB4 /2 */
    RCC(0x54) = (RCC(0x54) & ~7u) | UART_SELECTOR;
    /* Reject an unapplied bus divider before switching to the fast clock. */
    wait_mask(&RCC(0x18), 0xf7fu, BIT(3) | BIT(6), 15);
    wait_mask(&RCC(0x1c), 0x770u, BIT(6) | BIT(10), 16);
    wait_mask(&RCC(0x20), 0x70u, BIT(6), 17);
    wait_mask(&RCC(0x54), 7u, UART_SELECTOR, 18);
    RCC(0x10) = (RCC(0x10) & ~7u) | 3u;
    wait_mask(&RCC(0x10), 7u << 3, 3u << 3, 8);
    BARRIER();
    __asm volatile ("isb" ::: "memory");
}

static void uart_pin(unsigned port, unsigned pin, unsigned af)
{
    const uint32_t base = 0x58020000u + 0x400u * port;
    const uint32_t afr = base + 0x20u + 4u * (pin / 8);
    const unsigned shift = 2u * pin, mux = 4u * (pin % 8);
    REG(base + 4) &= ~BIT(pin); /* push-pull */
    REG(base + 8) = (REG(base + 8) & ~(3u << shift)) | (2u << shift);
    REG(base + 12) = (REG(base + 12) & ~(3u << shift)) | BIT(shift);
    REG(afr) = (REG(afr) & ~(15u << mux)) | (af << mux);
    REG(base) = (REG(base) & ~(3u << shift)) | (2u << shift);
}

static void enable_irq(unsigned irq, uint8_t priority)
{
    *(volatile uint8_t *)(uintptr_t)(0xe000e400u + irq) = (uint8_t)(priority << 4);
    REG(0xe000e280u + 4u * (irq / 32)) = BIT(irq % 32);
    REG(0xe000e100u + 4u * (irq / 32)) = BIT(irq % 32);
}

static unsigned flag_shift(unsigned s)
{
    const uint8_t positions[] = {0, 6, 16, 22};
    return positions[s % 4];
}

static uint32_t dma_flags(unsigned s)
{
    return (DMA(4u * (s / 4)) >> flag_shift(s)) & 0x3du;
}

static void clear_flags(unsigned s, uint32_t flags)
{
    DMA(8u + 4u * (s / 4)) = flags << flag_shift(s);
}

void RX_HANDLER(void)
{
    uint32_t flags = dma_flags(RX_STREAM);
    clear_flags(RX_STREAM, flags);
    if (flags & 0x0du)
        io_fault = 0x200u | flags;
    if (flags & BIT(5))
        ++rx_turns;
    BARRIER();
}

void TX_HANDLER(void)
{
    uint32_t flags = dma_flags(TX_STREAM);
    clear_flags(TX_STREAM, flags);
    if (flags & 0x0du)
        io_fault = 0x300u | flags;
    if (flags & BIT(5))
        tx_complete = 1;
    BARRIER();
}

void USART3_IRQHandler(void)
{
    uint32_t errors = UART(0x1c) & 15u;
    if (errors) {
        UART(0x20) = errors;
        io_fault = 0x400u | errors;
    }
    BARRIER();
}

static void setup_uart_dma(unsigned stream, unsigned request, volatile uint8_t *buffer, int rx)
{
    if (STREAM(stream, 0) & 1u)
        board_fatal(9);
    clear_flags(stream, 0x3du);
    MUX(stream) = request;
    STREAM(stream, 0x08) = rx ? 0x40004824u : 0x40004828u;
    STREAM(stream, 0x0c) = (uint32_t)(uintptr_t)buffer;
    STREAM(stream, 0x14) = 0;  /* direct mode, 8-bit transfers */
    /* STM32H723 ES0491 sections 2.5.1 and 2.19.3: select the alternate DMA
       handshake on USART RX and TX only. Concurrent requests can otherwise
       lock the stream. This bit is reserved for other peripherals. */
    STREAM(stream, 0) = BIT(20) | BIT(10) | BIT(4) | BIT(2) | BIT(1) | (rx ? BIT(8) : BIT(6));
}

void board_init(void)
{
    clock_start();
    siant_diagnostic.stage = 2;
    RCC(0xe0) |= BIT(TX_PORT) | BIT(RX_PORT);
    RCC(0xd8) |= 1u;       /* DMA1 */
    RCC(0xe8) |= BIT(18);  /* USART3 */
    (void)RCC(0xe8);
    BARRIER();
    uart_pin(TX_PORT, TX_PIN, TX_AF);
    uart_pin(RX_PORT, RX_PIN, RX_AF);
    UART(0x00) = 0;
    UART(0x04) = 0;
    UART(0x08) = BIT(7) | BIT(6) | 1u; /* DMAT, DMAR, EIE */
    UART(0x2c) = 0;
    UART(0x0c) = UART_BRR;
    wait_mask(&UART(0x0c), 0xffffu, UART_BRR, 19);
    setup_uart_dma(RX_STREAM, RX_REQUEST, rx_buffer, 1);
    setup_uart_dma(TX_STREAM, TX_REQUEST, tx_buffer, 0);
    enable_irq(RX_IRQ, RX_PRIORITY);
    enable_irq(TX_IRQ, TX_PRIORITY);
    enable_irq(39, UART_PRIORITY);
    REG(0xe000ed20u) = (REG(0xe000ed20u) & 0x00ffffffu) | 0xf0000000u;
    REG(0xe000e014u) = CPU_HZ / 1000u - 1u;
    REG(0xe000e018u) = 0;
    REG(0xe000e010u) = 7u;
    STREAM(RX_STREAM, 4) = RX_BYTES;
    BARRIER();
    STREAM(RX_STREAM, 0) |= 1u;
    UART(0x00) = BIT(3) | BIT(2) | 1u; /* 8N1, oversample 16 */
    wait_mask(&UART(0x1c), BIT(21) | BIT(22), BIT(21) | BIT(22), 10);
    __asm volatile ("cpsie i" ::: "memory");
}

int board_receive(uint8_t *byte)
{
    uint32_t turns = rx_turns;
    uint32_t remaining = STREAM(RX_STREAM, 4);
    /* If reload races the sample, wait for the DMA ISR and take a fresh one. */
    if ((dma_flags(RX_STREAM) & BIT(5)) || turns != rx_turns || !remaining)
        return 0;
    uint32_t pending = turns * RX_BYTES + RX_BYTES - remaining - consumed;
    if (pending >= RX_BYTES)
        board_fatal(11);
    if (!pending)
        return 0;
    BARRIER();
    *byte = rx_buffer[rx_index++];
    if (rx_index == RX_BYTES)
        rx_index = 0;
    ++consumed;
    return 1;
}

void board_send(const uint8_t *bytes)
{
    if (STREAM(TX_STREAM, 0) & 1u)
        board_fatal(12);
    for (unsigned i = 0; i < FW_REPLY_BYTES; ++i)
        tx_buffer[i] = bytes[i];
    tx_complete = 0;
    UART(0x20) = BIT(6);
    STREAM(TX_STREAM, 4) = FW_REPLY_BYTES;
    BARRIER();
    STREAM(TX_STREAM, 0) |= 1u;
    const uint32_t start = milliseconds;
    while (!tx_complete || !(UART(0x1c) & BIT(6))) {
        if (io_fault)
            board_fatal(io_fault);
        if ((uint32_t)(milliseconds - start) >= FRAME_TIMEOUT_MS)
            board_fatal(13);
    }
    BARRIER();
}
