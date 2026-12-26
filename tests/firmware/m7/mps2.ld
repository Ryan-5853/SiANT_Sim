/* QEMU mps2-an500 only. SRAM is initialized by the ELF loader. */
MEMORY {
    CODE (rx) : ORIGIN = 0, LENGTH = 4M
    SRAM (rw) : ORIGIN = 0x20000000, LENGTH = 4M
}
SECTIONS {
    .vectors : { KEEP(*(.vectors)) } > CODE
    .text : { *(.text*) *(.rodata*) } > CODE
    .fixture : { *(.fixture) } > CODE
    .data : { *(.data*) } > SRAM
    .bss (NOLOAD) : { . = ALIGN(8); bss_start = .; *(.bss*) *(COMMON) . = ALIGN(8); bss_end = .; } > SRAM
    stack_top = ORIGIN(SRAM) + LENGTH(SRAM);
    /DISCARD/ : { *(.comment*) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
ASSERT(SIZEOF(.vectors) == 28, "missing MPS2 vectors")
ASSERT(bss_end + 16384 <= stack_top, "insufficient MPS2 test stack")
