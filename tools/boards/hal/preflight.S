/* The generated startup calls ExitRun0Mode before SystemInit and before
 * copying data. The command derivative supplies this bounded cold-start
 * implementation via --wrap. Never use a stack before the DTCM scrub. */
.syntax unified
.cpu cortex-m7
.thumb
.section .text.siant_preflight, "ax", %progbits
.global __wrap_ExitRun0Mode
.global siant_option_stop
.global siant_supply_stop
.global siant_cache_stop
.type __wrap_ExitRun0Mode, %function
.thumb_func
__wrap_ExitRun0Mode:
    ldr r0, =0x52002070         /* Read FLASH_OPTSR2_CUR. No option byte writes. */
    ldr r1, [r0]
    tst r1, #7                  /* TCM_AXI_SHARED 00, CPUFREQ_BOOST off */
    bne siant_option_stop
    ldr r0, =0xe000ed14         /* Caches and MPU must be in reset state. */
    ldr r1, [r0]
    tst r1, #(3 << 16)
    bne siant_cache_stop
    ldr r0, =0xe000ed94
    ldr r1, [r0]
    tst r1, #1
    bne siant_cache_stop

    ldr r0, =0x5802480c         /* PWR_CR3, LDO enabled, no bypass */
    ldr r1, [r0]
    bic r1, r1, #1
    orr r1, r1, #2
    str r1, [r0]
    ldr r0, =0x58024804         /* PWR_CSR1 */
    ldr r2, =4000000
1:  ldr r1, [r0]
    tst r1, #(1 << 13)          /* ACTVOSRDY */
    bne 2f
    subs r2, r2, #1
    bne 1b
siant_supply_stop:
    b siant_supply_stop
siant_option_stop:
    b siant_option_stop
siant_cache_stop:
    b siant_cache_stop

2:  mov r12, lr
    ldr r0, =0x20000000
    ldr r1, =0x20020000
    bl clear_ecc
    ldr r0, =0x24000000
    ldr r1, =0x24050000
    bl clear_ecc
    ldr r0, =0x580244dc         /* RCC_AHB2ENR.SRAM2EN */
    ldr r1, [r0]
    orr r1, r1, #(1 << 30)
    str r1, [r0]
    ldr r1, [r0]
    dsb
    ldr r0, =0x30004000
    ldr r1, =0x30008000
    bl clear_ecc
    dsb
    isb
    bx r12
.size __wrap_ExitRun0Mode, .-__wrap_ExitRun0Mode

.thumb_func
clear_ecc:
    movs r2, #0
    movs r3, #0
3:  strd r2, r3, [r0], #8
    cmp r0, r1
    blo 3b
    bx lr
