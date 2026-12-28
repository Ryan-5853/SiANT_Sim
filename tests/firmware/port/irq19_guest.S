/* MPS2 only. This is an interruptible test thread, never a board entry. */
.syntax unified
.thumb
.cpu cortex-m7
.fpu fpv5-d16

.section .measured,"ax",%progbits
.incbin "measured"

.section .snapshot,"a",%progbits
.global samples
samples:
.incbin "samples"

.text
.global dispatch
.type dispatch,%function
.thumb_func
dispatch:
    push {r4-r11,lr}
    ldr r2,=saved_sp
    str sp,[r2]
    movs r2,#0
    msr control,r2
    isb sy
    mov sp,r0
    cmp r1,#0
    beq 1f
    ldr r2,=test_fp
    vldmia r2,{s0-s15}
    movs r2,#0
    vmsr fpscr,r2
1:  ldr r4,=after
    ldr r1,=seeds
    ldmia r1,{r0-r3,r5-r12,lr}
    cmp r3,r3
    cpsie i
.global thread_resume
thread_resume:
    dsb sy
    isb sy
    cpsid i
    stmia r4!,{r0-r3,r5-r12,lr}
    mrs r0,apsr
    mrs r1,ipsr
    mrs r2,control
    mov r3,sp
    stmia r4!,{r0-r3}
    tst r2,#4
    beq 2f
    vstmia r4,{s0-s15}
2:  ldr r0,=saved_sp
    ldr sp,[r0]
    pop {r4-r11,pc}
.size dispatch,.-dispatch

/* This separate vector 15 test issues two pending IRQs during Handler mode.
 * There is no PUSH. Tail-branch into the original SysTick_Handler afterwards. */
.global nest
.type nest,%function
.thumb_func
nest:
    ldr r0,=nesting
    mrs r1,ipsr
    mov r2,sp
    mov r3,lr
    stmia r0!,{r1-r3}
    ldr r1,=0xe000e200
    ldr r2,=dma_mask
    ldr r2,[r2]
    str r2,[r1]
.global handler_resume
handler_resume:
    dsb sy
    isb sy
    mrs r1,ipsr
    mov r2,sp
    mov r3,lr
    stmia r0!,{r1-r3}
    ldr r0,=mapped_tick
    ldr r0,[r0]
    bx r0
.size nest,.-nest

/* Deliberate error in a test vector, never in the copied instructions. */
.global poison
.type poison,%function
.thumb_func
poison:
    ldr r0,[sp,#28]
    bic r0,r0,#0x01000000
    str r0,[sp,#28]
    bx lr

.global trap
.type trap,%function
.thumb_func
trap:
    mrs r0,ipsr
    mov r1,lr
    mov r2,sp
    ldr r3,=0x203f0000
    msr msp,r3
    b describe_fault
