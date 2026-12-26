/* No reset vector. Only the test runner invokes this image.
 * Use H723 addresses, with stack and benchmark context outside both arenas. */
ENTRY(dwt_count)
MEMORY {
    CODE (rx) : ORIGIN = 0x08000000, LENGTH = 512K
    AXI (rw) : ORIGIN = 0x24000000, LENGTH = 256K
    DTCM (rw) : ORIGIN = 0x20000000, LENGTH = 96K
    SYS (rw) : ORIGIN = 0x20018000, LENGTH = 32K
}
SECTIONS {
    .text : { *(.text*) *(.rodata*) } > CODE
    .data : { *(.data*) } > SYS
    .bss (NOLOAD) : { *(.bss*) *(COMMON) } > SYS
    .dtcm (NOLOAD) : { KEEP(*(.dtcm)) } > DTCM
    .axi (NOLOAD) : { KEEP(*(.axi)) } > AXI
    /DISCARD/ : { *(.comment*) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
ASSERT(ADDR(.bss) + SIZEOF(.bss) <= 0x2001c000, "benchmark spills into test stack")
ASSERT(SIZEOF(.dtcm) == 18432 && SIZEOF(.axi) == 18432, "unexpected benchmark arenas")
ASSERT(SIZEOF(.text) < 0x7ff00, "return trampoline needs space")
