/* No vectors or startup. Unicorn loads allocated sections and calls the
 * known fixture functions in a synthetic H723 address space. */
ENTRY(lab_init)
MEMORY {
    CODE (rx) : ORIGIN = 0x08000000, LENGTH = 512K
    SYS (rw) : ORIGIN = 0x20000000, LENGTH = 128K
    AXI (rw) : ORIGIN = 0x24000000, LENGTH = 320K
}
SECTIONS {
    .text : { *(.text*) *(.rodata*) } > CODE
    .data : { *(.data*) } > SYS
    .bss (NOLOAD) : { *(.bss*) *(COMMON) } > SYS
    .axi (NOLOAD) : { KEEP(*(.axi)) } > AXI
    .maps (NOLOAD) : { KEEP(*(.maps)) } > AXI
    /DISCARD/ : { *(.comment*) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
ASSERT(SIZEOF(.axi) == 262144, "expected full AXI test pool")
ASSERT(SIZEOF(.maps) == 45056, "expected per-byte validity maps")
ASSERT(SIZEOF(.text) < 0x7ff00, "test call trampoline needs space")
ASSERT(ADDR(.bss) + SIZEOF(.bss) + 16384 <= ORIGIN(SYS) + LENGTH(SYS), "test stack overflow")
