/* Standalone QEMU MPS2-AN500 NVIC experiment. There are no physical MMIO
 * operations. Only the core registers of the guest CPU are accessed. */
#include <stdint.h>
#include "config.h"

#define REG(a) (*(volatile uint32_t *)(a))
#define PRI(a) (*(volatile uint8_t *)(a))
#define ISER 0xe000e100u
#define ISPR 0xe000e200u
#define ICPR 0xe000e280u
#define ICSR 0xe000ed04u
#define STK 0x2001c000u
#define TOP 0x20020000u
#define FILL 0xa55a39c7u
#define WORDS (0x1548u/4)
#define FPCCR REG(0xe000ef34u)
#define V ((volatile uint32_t *)0x20040000u)

extern void dispatch(uint32_t msp, uint32_t fp), trap(void), nest(void), poison(void);
extern uint32_t samples[][WORDS];
extern void start(void);
uint32_t after[33], saved_sp, nesting[6];
const uint32_t dma_mask = (1u << (RX-16)) | (1u << 12);
const uint32_t mapped_tick = TICK;
const uint32_t seeds[13] = {0x1001,0x2002,0x3003,0x4004,0x5005,0x6006,0x7007,
                            0x8008,0x9009,0xa00a,0xb00b,0xc00c,0xe00f};
const uint32_t test_fp[16] = {0x41100000,1,2,3,4,5,6,7,8,9,10,11,12,13,14,0x3f000000};

__attribute__((section(".vectors"),used)) const uintptr_t vectors[64] = {
    0x20400000, (uintptr_t)start, (uintptr_t)trap, (uintptr_t)trap,
    (uintptr_t)trap,(uintptr_t)trap,(uintptr_t)trap,
    [15]=TICK, [RX]=V_RX, [28]=V_TX, [47]=V_TC, [55]=V_TC,
};

static void host(uint32_t op, const void *data)
{
    register uint32_t r0 __asm__("r0") = op;
    register const void *r1 __asm__("r1") = data;
    __asm__ volatile("bkpt 0xab" : "+r"(r0), "+r"(r1) : : "memory");
}

static void emit(char field, const uint32_t *p, uint32_t n)
{
    char text[2052];
    text[0]='@';
    text[1]=field;
    unsigned k = 2;
    for (unsigned i=0; i<n; i++)
        for (int j=28; j>=0; j-=4)
            text[k++] = "0123456789abcdef"[(p[i] >> j) & 15];
    text[k++] = '\n';
    text[k] = 0;
    host(4, text);
}

static _Noreturn void finish(unsigned status)
{
    uint32_t done[2] = {0x20026,status};
    host(0x20, done);
    for (;;) {}
}

_Noreturn void describe_fault(uint32_t ipsr, uint32_t lr, uint32_t sp)
{
    uint32_t a[] = {ipsr,lr,sp,REG(0xe000ed28u),REG(0xe000ed2cu),REG(ICSR)};
    emit('F',a,6);
    finish(7);
}

static volatile uint32_t *cell(unsigned i)
{
    if (i < 0x1408/4) return (volatile uint32_t *)0x20018000u+i;
    if (i < 0x1508/4) return (volatile uint32_t *)0x20120000u+(i-0x1408/4);
    return (volatile uint32_t *)0x20104800u+(i-0x1508/4);
}

enum {tick, rx, tx, tc, pair, rx_error, tx_error, misalign, fp, lazy, masked,
      threshold, nested, exact, spill, direct39, disabled, nested_fp, bad_vector, bad_stack};
static const uint8_t which[] = {0,1,2,3,4,5,6,2,2,2,4,4,4,2,2,3,1,4,1,0};
static const uint32_t msp[] = {START_SP};

static void run(uint32_t id)
{
    const unsigned kind=which[id], nesting_case=id==nested||id==nested_fp;
    const unsigned floating=id==fp||id==lazy||id==nested_fp;
    const uint32_t *input=samples[kind];
    uint32_t sp=msp[kind];
    if (id==misalign) sp-=4;
    if (id==exact || id==spill) sp=STK+(id==exact ? 72 : 64);
    for (unsigned i=0; i<WORDS; i++) *cell(i)=input[i];
    for (unsigned a=STK-128; a<TOP; a+=4) REG(a)=FILL;
    for (unsigned i=0; i<64; i++) V[i]=vectors[i];
    if (nesting_case) V[15]=(uintptr_t)nest;
    if (id==bad_vector) V[RX]&=~1u;
    if (id==bad_stack) V[15]=(uintptr_t)poison;
    REG(0xe000ed08u)=(uintptr_t)V;
    REG(ICPR)=dma_mask | (1u<<31);
    REG(ISER)=dma_mask | (1u<<31);
    if (id==disabled) REG(0xe000e180u)=1u<<(RX-16);
    REG(ICPR+4)=128;
    REG(ICSR)=1u<<25;
    FPCCR=(id==lazy ? 3u : 2u)<<30;
    uint32_t level=id==masked?0x50u:id==threshold?0x60u:0;
    __asm__ volatile("msr basepri,%0\n dsb sy\n isb sy" : : "r"(level) : "memory");
    emit('S',&id,1);
    if (kind==tick || kind==pair) REG(ICSR)=1u<<26;
    if (kind==pair && !nesting_case) REG(ISPR)=dma_mask;
    if (kind==rx || kind==rx_error) REG(ISPR)=1u<<(RX-16);
    if (kind==tx || kind==tx_error) REG(ISPR)=1u<<12;
    if (id==direct39) REG(ISPR+4)=128u;
    else if (kind==tc) REG(ISPR)=1u<<31;
    __asm__ volatile("dsb sy\n isb sy" ::: "memory");
    uint32_t base, primask, faults;
    __asm__ volatile("mrs %0,basepri\n mrs %1,primask\n mrs %2,faultmask"
                     : "=r"(base), "=r"(primask), "=r"(faults) : : "memory");
    uint32_t pending[] = {REG(ISPR),REG(ISPR+4),REG(ICSR),base,REG(ISER),primask,faults};
    uint32_t table[] = {REG(0xe000ed08u),V[15],V[RX],V[28],V[47],V[55]};
    emit('V',table,6);
    emit('P',pending,7);
    dispatch(sp,floating);
    uint32_t low=STK-128;
    while (low<sp && REG(low)==FILL) low+=4;
    uint32_t state[] = {REG(ISPR),REG(ISPR+4),REG(ICSR),REG(0xe000ed28u),REG(0xe000ed2cu),
                        sp, low, FPCCR, REG(0xe000e300u), REG(0xe000e304u)};
    emit('R',state,10);
    emit('A',after,floating?33:17);
    uint32_t changes[256], n=0;
    for (unsigned i=0; i<WORDS; i++) {
        uint32_t value=*cell(i);
        if (value!=input[i]) {
            if (n>=256) finish(10);
            changes[n++]=i;
            changes[n++]=value;
        }
    }
    emit('C',changes,n);
    if (nesting_case) emit('N',nesting,6);
    if (low>sp || sp-low>512 || low==STK-128) finish(11);
    emit('M',(const uint32_t *)low,(sp-low)/4);
}

void start(void)
{
    __asm__ volatile("cpsid i" ::: "memory");
    REG(0xe000ed88u)|=0xf00000u;
    REG(0xe000ed0cu)=0x05fa0300u;
    REG(0xe000ed24u)|=1u<<18;
    REG(0xe000ed14u)|=1u<<9;
    PRI(0xe000ed23u)=240;
    PRI(0xe000e400u+RX-16)=PRI(0xe000e40cu)=PRI(0xe000e41fu)=80;
    PRI(0xe000e427u)=80;
    REG(ISER)=dma_mask | (1u<<31);
    REG(ISER+4)=128u;
    __asm__ volatile("dsb sy\n isb sy" ::: "memory");
    uint32_t h[]={REG(0xe000ed00u),REG(0xe000ed0cu),REG(0xe000ed14u),FPCCR,REG(ISER),REG(ISER+4),
                  PRI(0xe000ed23u),PRI(0xe000e400u+RX-16),PRI(0xe000e40cu),PRI(0xe000e427u),PRI(0xe000e41fu),REG(0xe000e004u)};
    emit('H',h,12);
#if FAULT
    run(FAULT);
    finish(12);
#else
    for (unsigned i=tick; i<=nested_fp; i++) run(i);
    finish(0);
#endif
}
