"""Capture the original vector paths after a generated-main startup. Synthetic MMIO."""
from contextlib import redirect_stdout
import json
import struct
import sys
from zlib import crc32

sys.path[:0] = ["/", "/fixtures"]
import auto19_model as boot
from auto19_model import FLASH, SPEC, UART, require, UC_ARM_REG_SP
from boot_model import DMA, UC_HOOK_CODE, UC_HOOK_MEM_READ
from unicorn import UC_HOOK_MEM_WRITE, UC_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_IPSR, UC_ARM_REG_LR
from unicorn.arm_const import UC_ARM_REG_BASEPRI, UC_ARM_REG_FAULTMASK, UC_ARM_REG_PRIMASK

STACK, TOP = 0x2001c000, 0x20020000


def report():
    data = bytes.fromhex("5341000101000100000000000000000003")+bytes(31)
    return data+struct.pack("<I", crc32(data))


class Capture(boot.Linked):
    def __init__(self):
        super().__init__(0)
        self.sample, self.io = {}, {}
        self.low = TOP
        self.reads, self.instructions, self.ram = set(), [], set()
        self.m.hook_add(UC_HOOK_MEM_WRITE, self.stack, begin=STACK, end=TOP-1)
        self.initialize("power_on")
        self.handoff()

    def stack(self, cpu, access, at, size, value, _):
        self.low = min(self.low, at)

    def state(self):
        start = self.sym["_sdata"]
        return [bytes(self.m.mem_read(at, n)).hex() for at, n in
                [(start, self.sym["_ebss"]-start), (DMA, 0x100), (UART, 0x40)]]

    def code(self, m, at, size, _):
        require(FLASH+1024 <= at < FLASH+524288 and size in (2, 4), "unexpected handler PC")
        self.instructions.append((at, size))

    def read(self, m, access, at, size, value, _):
        if at < 0x20000000:
            self.reads.add((self.pc(), at, size))
        else:
            self.ram.add((at, size))

    def bus(self, m, access, at, size, value, _):
        if self.sym["_sdata"] <= at and at+size <= self.sym["_ebss"] or STACK <= at and at+size <= TOP:
            return
        if FLASH <= at and at+size <= FLASH+524288 and access != UC_MEM_WRITE:
            return
        require((DMA <= at and at+size <= DMA+256 or UART <= at and at+size <= UART+64)
                and size in (1, 2, 4) and at % size == 0, "unexpected handler memory access")
        self.pending.append([self.pc(), at, size, "write" if access == UC_MEM_WRITE else "read"])

    def event(self, name, order):
        raw = self.state()
        self.low = self.m.reg_read(UC_ARM_REG_SP)
        sp, pc = self.low, self.pc()
        self.reads.clear()
        self.ram.clear()
        self.instructions.clear()
        self.pending = []
        bus = self.m.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, self.bus)
        trace = self.m.hook_add(UC_HOOK_CODE, self.code)
        watch = self.m.hook_add(UC_HOOK_MEM_READ, self.read, begin=FLASH, end=FLASH+524287)
        ram = self.m.hook_add(UC_HOOK_MEM_READ, self.read, begin=self.sym["_sdata"], end=self.sym["_ebss"]-1)
        try:
            for v in order:
                super().irq(v)
        finally:
            self.m.hook_del(bus)
            self.m.hook_del(trace)
            self.m.hook_del(watch)
            self.m.hook_del(ram)
        require(self.m.reg_read(UC_ARM_REG_SP) == sp and self.pc() == pc and
                STACK <= self.low <= sp <= TOP and name not in self.sample, "bad direct ISR trace")
        self.io[name] = self.pending
        self.sample[name] = dict(order=order, pc=pc, sp=sp, handler_low=self.low, before=raw,
                                 after=self.state(), read=sorted(self.reads), ram=sorted(self.ram), code=self.instructions.copy())

    def irq(self, v):
        name = {15: "tick", 16+self.rx["irq_number"]: "rx", 28: "tx", 55: "tc"}[v]
        if name in self.sample:
            super().irq(v)
        else:
            self.event(name, [v])


def stopped_handlers(cpu, r):
    """Direct finite execution of actual handlers. No delivery or escalation by Unicorn."""
    result = []
    m = cpu.m
    for index in (3, 6, 29 if r == 11 else 27):
        target = cpu.vectors[index]
        saved = m.context_save()
        visits, writes = [], []
        before = cpu.words()
        watch = m.hook_add(UC_HOOK_CODE, lambda m, pc, n, _: visits.append(pc))
        write = m.hook_add(UC_HOOK_MEM_WRITE, lambda m, kind, a, n, value, _: writes.append(a))
        try:
            m.reg_write(UC_ARM_REG_IPSR, index)
            m.reg_write(UC_ARM_REG_LR, 0xfffffff9)
            m.emu_start(target, FLASH+524284, timeout=500000, count=8)
            require(len(visits) == 8 and visits[0] == target-1 and visits[-2] == visits[-1] == cpu.pc()
                    and bytes(m.mem_read(visits[-1], 2)) == b"\xfe\xe7" and not writes
                    and before == cpu.words() and before[:4] == (0x5349414e, 0, 3, 0),
                    "fault path changed")
            result.append(dict(vector=index, pc=target, trace=visits, writes=writes,
                               prior=before, diagnostic=cpu.words()))
        finally:
            m.hook_del(write)
            m.hook_del(watch)
            m.context_restore(saved)
    return result


def capture():
    b = Capture()
    r = b.rx["irq_number"]
    require(r in (11, 13), "wrong DMA RX")
    reply = b.exchange(report())
    for _ in range(39):
        require(b.exchange(report()) == reply, "different IDLE reply")
    require((b.turns, b.frames, b.received, b.cursor) == (1, 40, 2080, 32), "missed RX wrap")
    vectors = [15, 16+r, 28, 55]
    data = dict(events=b.sample, bus=b.io, reply=reply.hex(), request=report().hex(), boot=b.boots[0], stack=b.proof(),
                flags=[b.m.reg_read(reg) for reg in (UC_ARM_REG_BASEPRI, UC_ARM_REG_PRIMASK, UC_ARM_REG_FAULTMASK)],
                irq=dict(b.irq_calls), group=(b.get(0xe000ed0c) >> 8) & 7,
                priorities=[b.m.mem_read(0xe000ed23 if v == 15 else 0xe000e400+v-16, 1)[0] for v in vectors],
                vectors=[b.vectors[v] for v in vectors], enabled=sorted(b.enabled))
    # Explicit simultaneous peripheral stimuli are separate from ordinary traffic.
    for name in ("pair", "rx_error", "tx_error"):
        cpu = Capture()
        if name != "rx_error":
            require(cpu.transmit(report()) == reply, "inconsistent starting TX")
            tx = cpu.stream(cpu.tx)
            cpu.put(tx, cpu.get(tx) & ~1)
            cpu.put(tx+4, 0)
        if name == "pair":
            cpu.put(DMA, (32 << (16 if r == 13 else 0)) | (32 << 6))
            order = sorted([16+r, 28])+[15]
        else:
            index = 1 if name == "tx_error" else cpu.rx["stream"]
            cpu.put(DMA, 8 << (0, 6, 16)[index])
            order = [27+index]
        cpu.event(name, order)
        data["events"][name] = cpu.sample[name]
        data["bus"][name] = cpu.io[name]
    data["direct_only"] = stopped_handlers(b, r)
    return data


if __name__ == "__main__":
    boot.live.check_double()
    boot.check_guard()
    with redirect_stdout(sys.stderr):
        result = capture()
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))
