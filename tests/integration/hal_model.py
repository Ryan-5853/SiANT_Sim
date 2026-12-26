"""Run the linked command project on Cortex-M7 instructions with explicit synthetic status flags only."""
import json
import sys

sys.path.insert(0, "/")
from boot_model import (Board, DMA, DTCM, END, RCC, PWR, UART, UC_ARM_REG_LR, UC_ARM_REG_R0,
                        UC_HOOK_MEM_READ, UC_HOOK_CODE, check_double)
from unicorn.arm_const import UC_CPU_ARM_CORTEX_M7


class Cube(Board):
    def __init__(self, name):
        self.hse_ready = True
        super().__init__(name)
        if self.m.ctl_get_cpu_model() != UC_CPU_ARM_CORTEX_M7:
            raise RuntimeError("CubeMX fixture expected a Cortex-M7 after CPU initialization")
        self.io_check = None
        if self.spec["selftest"]:
            addr = self.sym["__wrap_board_init"] & ~1
            self.m.hook_add(UC_HOOK_CODE, self.before_io, begin=addr, end=addr)
        for label in ("siant_option_stop", "siant_supply_stop", "siant_cache_stop"):
            addr = self.sym[label] & ~1
            self.m.hook_add(UC_HOOK_CODE, self.breakpoint, begin=addr, end=addr)

    def require_idle(self):
        assert not self.get(UART) and not self.get(UART+8)
        assert not any(self.get(self.stream(ch)) & 1 for ch in (self.rx, self.tx))
        assert not self.get(0x58020c00+36) & 0xff  # PD8, PD9 alternate functions
        for name in (".axi_pool", ".dtcm_pool", ".valid"):
            info = self.spec["sections"][name]
            assert not any(self.m.mem_read(info["base"], info["bytes"]))

    def before_io(self, _cpu, _addr, _size, _user):
        assert self.io_check is None and self.words()[2:5] == (1, 0, 3)
        self.require_idle()
        data = [self.get(self.diagnostic+96+4*i) for i in range(8)]
        assert data == [0, 36, 8, 8, 3, 1, 0x41100000, 0x41200000]
        self.io_check = dict(error=data[0], received=data[1], transmitted=data[2], segments=data[3],
                             commits=data[4], replayed=data[5], result_bits=data[6:], io_deferred=True)

    def map_peripherals(self):
        super().map_peripherals()
        # SystemInit disables the FMC bank on this part even with no external device.
        for base in (0x58000000, 0x5c001000, 0x58021000, 0x52004000):
            self.m.mem_map(base, 4096)

    def seed_peripherals(self):
        super().seed_peripherals()
        self.put(RCC, 1 | (1 << 2) | (1 << 5))
        self.put(0x5c001000, 0x20030483)
        # Poison the copy destinations independently of the ISA golden 0xa5 fill.
        self.m.mem_write(DTCM, b"\x6b"*32)
        self.m.mem_write(0x24000000, b"\x6b"*32)
        self.vos_hook = self.m.hook_add(UC_HOOK_MEM_READ, self.ready, begin=PWR+0x18, end=PWR+0x18)

    def ready(self, cpu, access, addr, size, value, user):
        current = self.get(addr)
        if addr == RCC:
            flags = 0x15010000 if self.hse_ready else 0x15000000
            self.put(addr, (current & ~(0x15010000 << 1)) | ((current & flags) << 1))
        elif addr == RCC+0x10:
            self.put(addr, (current & ~(7 << 3)) | ((current & 7) << 3))
        elif addr == PWR+0x18:
            self.put(addr, current | (1 << 13))

    def check_setup(self):
        assert (self.io_check is not None) == self.spec["selftest"]
        assert self.get(self.sym["SystemCoreClock"]) == 520000000
        assert self.get(0x52002000) & 63 == 0x33 and self.get(PWR+12) & 3 == 2
        assert self.get(0xe000e014) == 519999 and self.get(0xe000e010) & 7 == 7
        assert self.get(0xe000ed20) >> 24 == 0xf0
        assert self.get(RCC+0x54) & 7 == 1 and self.get(RCC+0xdc) & (1 << 30)
        assert self.get(UART+12) == 40 and self.get(UART) & 13 == 13
        assert self.get(UART+8) & (1 << 6)
        assert self.m.mem_read(0xe000e400+39, 1)[0] == 0x50
        for i, ch in enumerate((self.rx, self.tx)):
            stream = self.stream(ch)
            assert self.get(DMA+0x800+ch["stream"]*4) & 0x7f == ch["request_id"]
            assert self.m.mem_read(0xe000e400+ch["irq_number"], 1)[0] == 0x50
            assert self.get(stream) & 1 == int(i == 0)
            if not i:
                assert self.get(stream+12) == ch["address"] and self.get(stream+8) == UART+0x24
                assert self.get(stream+4) == 2048 and self.get(stream) & (1 << 8)
        for pin in (8, 9):
            base = 0x58020c00
            for offset, expected in ((0, 2), (8, 2), (12, 1)):
                assert self.get(base+offset) >> (pin*2) & 3 == expected
            assert self.get(base+36) >> ((pin-8)*4) & 15 == 7
        for info in self.spec["sections"].values():
            assert not any(self.m.mem_read(info["base"], info["bytes"]))
        assert self.get(self.sym["uwTick"]) == 0

    def irq(self, vector):
        # Execute actual handlers in isolation with the interrupted CPU context restored afterwards.
        saved = self.m.context_save()
        self.m.reg_write(UC_ARM_REG_LR, END | 1)
        self.run(self.vectors[vector], END, 10000)
        assert self.pc() == END, (vector, hex(self.pc()))
        self.m.context_restore(saved)

    def run(self, start, stop, limit=3000000):
        try:
            super().run(start, stop, limit)
        except Exception:
            self.debug()
            raise
        if start == self.entry and self.pc() != stop & ~1 and stop != END:
            self.debug()

    def debug(self):
        nearby = sorted((a, k) for k, a in self.sym.items() if a <= self.pc())[-4:]
        print("MMIO diagnostic", self.name, hex(self.pc()), nearby, self.words(),
              [hex(self.get(x)) for x in (RCC, RCC+16, PWR+4, PWR+0x18, UART, UART+12, UART+28)],
              file=sys.stderr)

    def exchange(self, data):
        reply = self.transmit(data)
        tx = self.stream(self.tx)
        assert self.get(tx+12) == self.tx["address"] and self.get(tx+8) == UART+0x28
        self.put(tx, self.get(tx) & ~1)
        self.put(tx+4, 0)
        self.dma_irq(self.tx, 32)
        assert self.get(UART) & 64  # HAL normal DMA enabled TCIE.
        self.run(self.pc(), self.sym["board_receive"], 200)
        assert self.pc() != self.sym["board_receive"] & ~1
        self.put(UART + 0x1c, (3 << 21) | 64)
        self.irq(16+39)
        self.run(self.pc(), self.sym["board_receive"], 5000)
        assert self.pc() == self.sym["board_receive"] & ~1
        self.frames += 1
        return reply


def failures():
    checks = []
    for tag, reg, value, reason in (
        ("partition", 0x52002070, 1, "siant_option_stop"),
        ("boost", 0x52002070, 4, "siant_option_stop"),
        ("dcache", 0xe000ed14, 1 << 16, "siant_cache_stop"),
        ("icache", 0xe000ed14, 1 << 17, "siant_cache_stop"),
        ("mpu", 0xe000ed94, 1, "siant_cache_stop"),
        ("supply", PWR+4, 0, "siant_supply_stop"),
    ):
        c = Cube("rx0")
        c.put(reg, value)
        before = [(addr, bytes(c.m.mem_read(addr, n))) for addr, n in
                  ((DTCM, 131072), (0x24000000, 327680), (0x30004000, 16384))]
        stop = c.sym[reason] & ~1
        c.run(c.entry, stop, 25000000)
        assert c.pc() == stop, (tag, hex(c.pc()))
        assert all(c.m.mem_read(addr, len(data)) == data for addr, data in before)
        assert not c.get(UART) and c.get(reg) == value
        checks.append(tag)
    c = Cube("rx0")
    c.m.hook_del(c.vos_hook)
    c.put(PWR+0x18, 0)
    c.expect_fault(c.entry, 0x508, 32000000)
    assert not c.get(UART)
    checks.append("vos_timeout")
    c = Cube("rx0")
    c.hse_ready = False
    c.run(c.entry, END, 350000)
    assert c.get(RCC) & (1 << 16) and not c.get(RCC) & (1 << 17)
    c.put(c.sym["uwTick"], 100000)
    c.expect_fault(c.pc(), 0x505)
    assert not c.get(UART)
    checks.append("hse_timeout")
    for name in ("rx0", "rx2"):
        c = Cube(name)
        if c.spec["selftest"]:
            # Corrupt the first operand after the local windows were loaded.
            kernel = c.sym["fw_kernel"] & ~1
            c.m.hook_add(UC_HOOK_CODE, lambda *_: c.put(0x24000000, 0), begin=kernel, end=kernel)
            c.expect_fault(c.entry, 0x20008)
            assert c.words()[2:5] == (1, 0x20008, 1) and c.get(c.diagnostic+96) == 8
            assert c.io_check is None
            c.require_idle()
            checks.append(name+"_ram_operand_corruption")
            c = Cube(name)
        c.boot()
        c.feed(bytes(c.rx["bytes"]))
        c.expect_fault(c.pc(), 11)
        checks.append(name+"_overflow")
        c = Cube(name)
        c.boot()
        c.transmit(c.packet(3, 0, 0))
        c.tick(20)
        c.expect_fault(c.pc(), 13)
        checks.append(name+"_tx_timeout")
        c = Cube(name)
        c.boot()
        c.put(UART+0x1c, (3 << 21) | 8)  # Overrun while DMA is receiving.
        c.irq(16+39)
        assert c.get(UART+0x20) & 8
        c.put(UART+0x1c, 3 << 21)
        # Synthesize completion of the DMA abort triggered by the UART handler.
        c.put(DMA, 32 << (0, 6, 16, 22)[c.rx["stream"]])
        c.irq(16+c.rx["irq_number"])
        c.put(DMA, 0)
        c.expect_fault(c.pc(), 0x408)
        checks.append(name+"_uart_overrun")
        for direction in ("rx", "tx"):
            c = Cube(name)
            c.boot()
            if direction == "tx":
                c.transmit(c.packet(3, 0, 0))
            channel = getattr(c, direction)
            stream = c.stream(channel)
            c.put(stream, c.get(stream) & ~1)
            c.dma_irq(channel, 8)  # TEIF, interrupt enabled in HAL_UART_*_DMA
            c.expect_fault(c.pc(), 0x410)
            checks.append(name+"_"+direction+"_transfer_error")
    print(json.dumps(dict(scope="synthetic_mmio", hardware_verified=False, failures_checked=checks,
                          cpu_model=UC_CPU_ARM_CORTEX_M7, double_probe=True)))


if __name__ == "__main__":
    check_double()
    for name in ("rx0", "rx2"):
        board = Cube(name)
        board.exercise()
        if board.spec["selftest"]:
            print(json.dumps(dict(name=name, boot_ram=board.io_check, scope="synthetic_mmio",
                                  cpu_model=UC_CPU_ARM_CORTEX_M7, hardware_verified=False)))
    failures()
