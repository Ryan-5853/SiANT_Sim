/* QEMU MPS2 AN500 SRAM. No STM32 reset or boot payload is linked. */
ENTRY(start)
MEMORY {
  CODE (rx) : ORIGIN = 0, LENGTH = 4M
  WORK (rw) : ORIGIN = 0x20200000, LENGTH = 1M
}
SECTIONS {
  .vectors 0 : { KEEP(*(.vectors)) } > CODE
  .measured 0x400 : { KEEP(*(.measured)) } > CODE
  .text 0x10000 : { *(.text*) *(.rodata*) } > CODE
  .snapshot : { . = ALIGN(4); KEEP(*(.snapshot)) } > CODE
  .bss (NOLOAD) : { *(.bss*) *(COMMON) } > WORK
  /DISCARD/ : { *(.comment*) *(.note*) *(.ARM.exidx*) *(.ARM.extab*) }
}
ASSERT(SIZEOF(.vectors) == 256, "wrong test vectors")
ASSERT(SIZEOF(.measured) == 41440, "wrong measured code extent")
