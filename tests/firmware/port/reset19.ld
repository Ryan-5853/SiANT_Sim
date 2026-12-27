/* Isolated CPU test only. Keep the generated table at VTOR, but link all
 * instruction fetches (including Reset_Handler) and the .data source beyond
 * the 512 KiB implemented by STM32H723ZE. Never convert this ELF to a BIN. */
ENTRY(Reset_Handler)
MEMORY {
    TABLE (r)  : ORIGIN = 0x08000000, LENGTH = 1K
    MODEL (rx) : ORIGIN = 0x08080000, LENGTH = 512K
    DTCM (rw)  : ORIGIN = 0x20000000, LENGTH = 96K
    SYS (rw)   : ORIGIN = 0x20018000, LENGTH = 16K
    AXI (rw)   : ORIGIN = 0x24000000, LENGTH = 320K
    DMA (rw)   : ORIGIN = 0x30004000, LENGTH = 16K
}
_estack = 0x20020000;
SECTIONS {
    .isr_vector : { KEEP(*(.isr_vector)) } > TABLE
    .text : {
        *(.text*) *(.rodata*)
        . = ALIGN(4);
        KEEP(*(.init)) KEEP(*(.fini))
        . = ALIGN(4);
    } > MODEL
    .preinit_array (READONLY) : {
        PROVIDE_HIDDEN(__preinit_array_start = .);
        KEEP(*(.preinit_array*))
        PROVIDE_HIDDEN(__preinit_array_end = .);
    } > MODEL
    .init_array (READONLY) : {
        PROVIDE_HIDDEN(__init_array_start = .);
        KEEP(*(SORT(.init_array.*))) KEEP(*(.init_array))
        PROVIDE_HIDDEN(__init_array_end = .);
    } > MODEL
    .fini_array (READONLY) : {
        PROVIDE_HIDDEN(__fini_array_start = .);
        KEEP(*(SORT(.fini_array.*))) KEEP(*(.fini_array))
        PROVIDE_HIDDEN(__fini_array_end = .);
    } > MODEL
    .data : {
        _sdata = .;
        *(.data*)
        . = ALIGN(4);
        _edata = .;
    } > SYS AT> MODEL
    _sidata = LOADADDR(.data);
    .bss (NOLOAD) : {
        _sbss = .;
        *(.bss*) *(COMMON)
        . = ALIGN(4);
        _ebss = .;
    } > SYS
    .dtcm_pool (NOLOAD) : { KEEP(*(.dtcm_pool)) } > DTCM
    .axi_pool (NOLOAD) : { KEEP(*(.axi_pool)) } > AXI
    .valid (NOLOAD) : { KEEP(*(.valid)) } > AXI
    .dma_rx (NOLOAD) : { KEEP(*(.dma_rx)) } > DMA
    .dma_tx (NOLOAD) : { KEEP(*(.dma_tx)) } > DMA
    /DISCARD/ : { *(.comment*) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
ASSERT(SIZEOF(.isr_vector) == 716, "unexpected vector count")
ASSERT(Reset_Handler >= ORIGIN(MODEL) && _sidata >= ORIGIN(MODEL), "test address space required")
ASSERT(_ebss + 16K <= _estack, "test stack overlaps system data")
ASSERT(SIZEOF(.axi_pool) == 262144 && SIZEOF(.dtcm_pool) == 98304, "wrong local pools")
ASSERT(SIZEOF(.valid) == 45056, "wrong validity maps")
ASSERT(SIZEOF(.dma_rx) == 2048 && SIZEOF(.dma_tx) == 64, "wrong UART buffers")
