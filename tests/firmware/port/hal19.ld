/* ELF sections loaded by the CPU fixture at their VMA. No reset path,
 * no flash vector, no data load image. Deliberately unusable on a board. */
ENTRY(main)
MEMORY {
    CODE (rx) : ORIGIN = 0x08000400, LENGTH = 511K
    DTCM (rw) : ORIGIN = 0x20000000, LENGTH = 96K
    SYS (rw) : ORIGIN = 0x20018000, LENGTH = 16K
    AXI (rw) : ORIGIN = 0x24000000, LENGTH = 320K
    DMA (rw) : ORIGIN = 0x30004000, LENGTH = 16K
}
SECTIONS {
    .text : { *(.text*) *(.rodata*) } > CODE
    .data : { *(.data*) } > SYS
    .bss (NOLOAD) : { *(.bss*) *(COMMON) } > SYS
    .dtcm_pool (NOLOAD) : { KEEP(*(.dtcm_pool)) } > DTCM
    .axi_pool (NOLOAD) : { KEEP(*(.axi_pool)) } > AXI
    .valid (NOLOAD) : { KEEP(*(.valid)) } > AXI
    .dma_rx (NOLOAD) : { KEEP(*(.dma_rx)) } > DMA
    .dma_tx (NOLOAD) : { KEEP(*(.dma_tx)) } > DMA
    /DISCARD/ : { *(.comment*) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
ASSERT(SIZEOF(.axi_pool) == 262144 && SIZEOF(.dtcm_pool) == 98304, "wrong local pools")
ASSERT(SIZEOF(.valid) == 45056, "wrong validity maps")
ASSERT(SIZEOF(.text) < 0x7fb00, "no space for CPU return trampoline")
ASSERT(ADDR(.bss) + SIZEOF(.bss) <= 0x2001c000, "16 KiB test stack required")
ASSERT(SIZEOF(.dma_rx) == 2048 && SIZEOF(.dma_tx) == 64, "wrong UART buffers")
