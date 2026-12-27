/* Isolated Linux CPU test only. Preserve all H723ZE limits and the genuine
 * vectors. The unmodified main never starts the model-only service. Never
 * publish an executable, perform image conversion or flash a target. */
ENTRY(Reset_Handler)
MEMORY {
    TABLE (r)  : ORIGIN = 0x08000000, LENGTH = 1K
    FLASH (rx) : ORIGIN = 0x08000400, LENGTH = 511K
    DTCM (rw)  : ORIGIN = 0x20000000, LENGTH = 96K
    SYS (rw)   : ORIGIN = 0x20018000, LENGTH = 16K
    STACK (rw) : ORIGIN = 0x2001c000, LENGTH = 16K
    AXI (rw)   : ORIGIN = 0x24000000, LENGTH = 320K
    DMA (rw)   : ORIGIN = 0x30004000, LENGTH = 16K
}
_estack = ORIGIN(STACK) + LENGTH(STACK);
SECTIONS {
    .isr_vector : { KEEP(*(.isr_vector)) } > TABLE
    .text : {
        *(.text*) *(.rodata*)
        . = ALIGN(4);
        KEEP(*(.init)) KEEP(*(.fini))
        . = ALIGN(4);
    } > FLASH
    .preinit_array (READONLY) : {
        PROVIDE_HIDDEN(__preinit_array_start = .);
        KEEP(*(.preinit_array*))
        PROVIDE_HIDDEN(__preinit_array_end = .);
    } > FLASH
    .init_array (READONLY) : {
        PROVIDE_HIDDEN(__init_array_start = .);
        KEEP(*(SORT(.init_array.*))) KEEP(*(.init_array))
        PROVIDE_HIDDEN(__init_array_end = .);
    } > FLASH
    .fini_array (READONLY) : {
        PROVIDE_HIDDEN(__fini_array_start = .);
        KEEP(*(SORT(.fini_array.*))) KEEP(*(.fini_array))
        PROVIDE_HIDDEN(__fini_array_end = .);
    } > FLASH
    .data : {
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > SYS AT> FLASH
    _sidata = LOADADDR(.data);
    .bss (NOLOAD) : {
        _sbss = .;
        *(.bss*) *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > SYS
    .dtcm_pool (NOLOAD) : { KEEP(*(.dtcm_pool)) } > DTCM
    .stack (NOLOAD) : { _stack_bottom = .; . += 16K; } > STACK
    .axi_pool (NOLOAD) : { KEEP(*(.axi_pool)) } > AXI
    .valid (NOLOAD) : { KEEP(*(.valid)) } > AXI
    .dma_rx (NOLOAD) : { KEEP(*(.dma_rx)) } > DMA
    .dma_tx (NOLOAD) : { KEEP(*(.dma_tx)) } > DMA
    /DISCARD/ : { *(.comment*) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
ASSERT(SIZEOF(.isr_vector) == 716, "unexpected vector count")
ASSERT(ADDR(.isr_vector) == 0x08000000 && ADDR(.text) == 0x08000400, "unexpected boot addresses")
ASSERT(Reset_Handler >= ADDR(.text) && Reset_Handler < ADDR(.text) + SIZEOF(.text), "reset outside code")
ASSERT(_sidata + SIZEOF(.data) <= 0x0807fffc, "overlap with model return address")
ASSERT(_estack == 0x20020000 && _ebss <= _stack_bottom, "test stack overlaps system data")
ASSERT(SIZEOF(.axi_pool) == 262144 && SIZEOF(.dtcm_pool) == 98304, "wrong local pools")
ASSERT(SIZEOF(.valid) == 45056, "wrong validity maps")
ASSERT(SIZEOF(.dma_rx) == 2048 && SIZEOF(.dma_tx) == 64, "wrong UART buffers")
