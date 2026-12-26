/* Test-only extension of lab.ld. These sections are loaded by the CPU
 * model, never a startup vector. DMA buffers have separate D2 storage. */
MEMORY {
    ITCM (rx) : ORIGIN = 0, LENGTH = 64K
    D2 (rw) : ORIGIN = 0x30004000, LENGTH = 16K
}
SECTIONS {
    .itcm : { KEEP(*(.itcm)) } > ITCM
    .dma_rx (NOLOAD) : { KEEP(*(.dma_rx)) } > D2
    .dma_tx (NOLOAD) : { KEEP(*(.dma_tx)) } > D2
}
ASSERT(SIZEOF(.dma_rx) == 2048 && SIZEOF(.dma_tx) == 64, "unexpected DMA buffer sizes")
ASSERT(SIZEOF(.itcm) > 0, "missing SysTick handler")
INCLUDE lab.ld
