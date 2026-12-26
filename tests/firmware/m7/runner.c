/* This ELF is exclusively for QEMU's MPS2 AN500 memory layout. It never
 * contains an H723 boot vector, peripheral driver or physical transport. */
#include "hal_scenarios.h"
#include "ram_loop.h"
#include "bench/dot_cases.h"
#include "bench/smoke.h"

extern const uint8_t fixture[], fixture_end[];
extern uint32_t bss_start[], bss_end[], stack_top[];
static unsigned step;

static inline void host_message(uint32_t operation, const void *argument)
{
    register uint32_t r0 __asm__("r0") = operation;
    register const void *r1 __asm__("r1") = argument;
    __asm__ volatile("bkpt 0xab" : "+r"(r0), "+r"(r1) : : "memory");
}

static void number(uint32_t value)
{
    char text[] = "00000000\n";
    for (int j = 7; j >= 0; --j) {
        text[j] = "0123456789abcdef"[value & 15];
        value >>= 4;
    }
    host_message(4, text);
}

static _Noreturn void stop(unsigned code)
{
    uint32_t result[2] = {0x20026, code};
    host_message(4, code ? "FAIL " : "PASS ");
    number(step);
    host_message(0x20, result);
    for (;;) {}
}

static _Noreturn void exception(void)
{
    host_message(4, "FAULT CFSR ");
    number(*(volatile uint32_t *)0xe000ed28u);
    stop(2);
}

static int test(unsigned kind, uint32_t address, uint32_t size, const uint8_t *request,
                uint32_t sent, const uint8_t *expect, uint32_t expected)
{
    if (kind == 'I') {
        return lab_init();
    }
    if (kind == 'W') {
        if (address >= DDR_BYTES || sent > DDR_BYTES - address)
            return 0;
        memcpy(lab_ddr + address, request, sent);
        memset(lab_valid + address, 1, sent);
        return 1;
    }
    if (kind == 'L' || kind == 'R') {
        const uint8_t *view = observe((char)kind, address, size);
        return !expected ? !view : view && size == expected && memcmp(view, expect, size) == 0;
    }
    if (kind == 'F') {
        bus.fail_next = 1;
        return 1;
    }
    if (kind == 'S')
        return expected == 16 && bus.read_bytes == word(expect) && bus.write_bytes == word(expect + 4)
            && bus.loads == word(expect + 8) && bus.stores == word(expect + 12);
    if (kind == 'P') {
        uint8_t reply[FW_REPLY_BYTES];
        size_t n = lab_frame(request, sent, reply);
        return n == expected && !memcmp(reply, expect, n);
    }
    return 0;
}

static _Noreturn void boot_m7(void)
{
    /* Enable CP10/CP11 before any hard-float calls. QEMU's ELF loader has
     * already copied initialized data to the MPS2 SRAM VMA. */
    *(volatile uint32_t *)0xe000ed88u |= 0xfu << 20;
    __asm__ volatile("dsb sy\nisb sy" ::: "memory");
    for (volatile uint32_t *p = bss_start; p < bss_end; ++p)
        *p = 0;
    uint32_t cpuid = *(volatile uint32_t *)0xe000ed00u;
    host_message(4, "CPUID ");
    number(cpuid);
    if (((cpuid >> 4) & 0xfffu) != 0xc27u)
        stop(3);
    int dot_error = dot_cases();
    if (dot_error || !fw_bench_dsp_enabled()) {
        host_message(4, "DSP Q8 error ");
        number((uint32_t)dot_error);
        stop(7);
    }
    host_message(4, "DSP Q8 -118 OK\n");
    int bench_error = bench_cases();
    if (bench_error) {
        host_message(4, "BENCH error ");
        number((uint32_t)bench_error);
        stop(8);
    }
    host_message(4, "BENCH ");
    number(fw_bench_count());
    struct fw_ram_evidence e;
    if (fw_ram_selftest(&board, 0, (struct fw_pool){axi, aximap, sizeof axi},
                        (struct fw_pool){dtcm, dtcmmap, sizeof dtcm}, &e) != FW_RAM_OK) {
        host_message(4, "RAM error ");
        number(e.error);
        stop(6);
    }
    host_message(4, "RAM loop ");
    number(e.result_bits[0]);
    number(e.result_bits[1]);
    int failed_line = hal_scenarios();
    if (failed_line) {
        host_message(4, "HAL line ");
        number((uint32_t)failed_line);
        stop(5);
    }
    host_message(4, "HAL checks OK\n");
    const uint8_t *p = fixture;
    while (p < fixture_end) {
        ++step;
        if ((size_t)(fixture_end - p) < 17)
            stop(4);
        unsigned kind = p[0];
        uint32_t address = word(p + 1), size = word(p + 5), sent = word(p + 9), expected = word(p + 13);
        p += 17;
        if (sent > (size_t)(fixture_end - p) || expected > (size_t)(fixture_end - p) - sent)
            stop(4);
        if (!test(kind, address, size, p, sent, p + sent, expected))
            stop(1);
        p += sent + expected;
    }
    stop(0);
}

__attribute__((section(".vectors"), used))
static const uintptr_t vectors[] = {
    (uintptr_t)stack_top, (uintptr_t)boot_m7, (uintptr_t)exception, (uintptr_t)exception,
    (uintptr_t)exception, (uintptr_t)exception, (uintptr_t)exception
};
