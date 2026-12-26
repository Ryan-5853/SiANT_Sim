"""Run the linked M7 benchmark on synthetic, read-only DWT register values."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, "/")
from boot_model import make_m7, check_double, END
from unicorn import UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ
from unicorn.arm_const import (UC_ARM_REG_SP, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_R0,
                               UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)

ROOT = Path("/fixtures")
DEMCR, CTRL, CYCCNT = 0xe000edfc, 0xe0001000, 0xe0001004
TRACE, MISSING, MASK = 1 << 24, 1 << 25, (1 << 32) - 1
OFFSET = 0xfffffff0
OK, ARGUMENT, NO_COUNTER, CLOCK, TASK, STALLED, TIMEOUT, RANGE = range(8)


def readout(raw, demcr=TRACE, ctrl=1):
    accesses = [(DEMCR, demcr)]
    if demcr & TRACE:
        accesses.append((CTRL, ctrl))
        if not ctrl & MISSING and ctrl & 1:
            accesses.append((CYCCNT, raw))
    return accesses


class Counter:
    def __init__(self, spec):
        self.m = m = make_m7()
        self.sym = spec["symbols"]
        self.pending = []
        self.trace = []
        self.calls = 0
        m.mem_map(0x20000000, 128 << 10)
        m.mem_map(0x24000000, 256 << 10)
        m.mem_map(0xe0001000, 4096)
        m.mem_map(0xe000e000, 4096)
        image = (ROOT / "bench.elf").read_bytes()
        assert sha256(image).hexdigest() == spec["sha256"]
        for section in spec["sections"].values():
            if not section["noload"]:
                at = section["offset"]
                m.mem_write(section["base"], image[at:at + section["bytes"]])
        m.mem_write(0xe000ed88, struct.pack("<I", 0xf << 20))
        for base in (CTRL, 0xe000e000):
            m.hook_add(UC_HOOK_MEM_READ, self.read, begin=base, end=base + 4095)
            m.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=base, end=base + 4095)

    def read(self, cpu, _kind, addr, size, _value, _user):
        assert self.pending and size == 4 and self.pending[0][0] == addr, (hex(addr), self.pending)
        _, value = self.pending.pop(0)
        cpu.mem_write(addr, struct.pack("<I", value))
        self.trace.append(addr)

    def write(self, _cpu, _kind, addr, _size, _value, _user):
        raise AssertionError(f"unexpected MMIO write at {addr:#x}")

    def call(self, name, *args):
        cpu = self.m
        cpu.reg_write(UC_ARM_REG_SP, 0x20020000)
        cpu.reg_write(UC_ARM_REG_LR, END | 1)
        for reg, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            cpu.reg_write(reg, value)
        cpu.emu_start(self.sym[name] | 1, END, timeout=3000000, count=3_000_000)
        assert cpu.reg_read(UC_ARM_REG_PC) == END and not self.pending, (name, self.pending)
        return cpu.reg_read(UC_ARM_REG_R0)

    def sample(self, status, accesses, a=15, b=16, budget=20000, fail=0):
        self.pending = accesses.copy()
        self.calls += 1
        actual = self.call("dwt_sample", a, b, budget, fail)
        assert actual == status, (actual, status)
        p = self.sym["sample_words"]
        start, stop, delta, begin, end, guards, executed = struct.unpack("<3I2Q2I", self.m.mem_read(p, 36))
        ticks = [v for address, v in accesses if address == CYCCNT] + [0, 0]
        assert (start, stop) == tuple(ticks[:2])
        assert delta == ((stop - start) & MASK if not status else 0)
        assert guards == (0 if not accesses and not fail else 1 if fail == 1 or status == NO_COUNTER else 2)
        assert begin == (OFFSET + a if guards and fail != 1 else 0)
        assert end == (OFFSET + b if guards == 2 and fail != 2 else 0)
        return executed


def boundaries(cpu):
    assert cpu.call("dwt_prepare", 0, 4)
    bad = [readout(0, demcr=0), readout(0, ctrl=MISSING | 1), readout(0, ctrl=0)]
    first = readout(123)
    for unavailable in bad:
        assert not cpu.sample(NO_COUNTER, unavailable)
        assert cpu.sample(NO_COUNTER, first + unavailable) == 4
    both = first + readout(124)
    assert not cpu.sample(CLOCK, [], fail=1)
    assert cpu.sample(CLOCK, both, fail=2) == 4
    assert cpu.sample(CLOCK, both, a=17) == 4
    assert cpu.sample(STALLED, first + first) == 4
    assert cpu.sample(TIMEOUT, both, a=0, b=20001) == 4
    assert not cpu.sample(ARGUMENT, [], budget=0)
    assert not cpu.sample(RANGE, [], budget=8_259_552)
    assert cpu.sample(OK, both, budget=8_259_551) == 4
    assert cpu.sample(OK, first + readout(643), a=16) == 4
    assert cpu.sample(RANGE, first + readout(644), a=16) == 4
    assert cpu.sample(OK, readout(MASK - 8) + readout(9), a=0, b=20000) == 4


def main():
    check_double()
    spec = json.loads((ROOT / "dwt.json").read_text())
    cpu = Counter(spec)
    assert cpu.call("dwt_count") == 407 and len(spec["cases"]) == 412
    assert not cpu.call("dwt_prepare", 407, 0) and not cpu.call("dwt_prepare", 0, 17)
    signatures = []
    for index, case in enumerate(spec["cases"]):
        assert cpu.call("dwt_prepare", case["index"], case["nops"])
        fields = list(struct.unpack("<16I", cpu.m.mem_read(cpu.sym["case_words"], 64)))
        assert fields[:-1] == case["fields"][:-1], (index, fields, case["fields"])
        if fields[-1] != case["fields"][-1]:
            signatures.append((index, fields[2], fields[3]))
        # Rollover in both CYCCNT and the independent guard's low word.
        # The synthetic duration is deliberately unrelated to the work.
        cycles = readout(MASK - 100) + readout(22)
        executed = cpu.sample(OK, cycles)
        if case["nops"]:
            assert executed == case["nops"]
    assert not signatures, signatures
    assert cpu.trace == [DEMCR, CTRL, CYCCNT] * (2 * len(spec["cases"]))
    rollovers = cpu.calls
    boundaries(cpu)
    checks = cpu.calls - rollovers
    assert checks == 17 and cpu.trace.count(CYCCNT) == 843
    print(json.dumps(dict(source="synthetic_counter", cpu_model=cpu.m.ctl_get_cpu_model(),
                          mmio="synthetic", hardware_verified=False, fit_eligible=False, deployable=False,
                          elf_sha256=spec["sha256"], sdk_sha256=spec["sdk_sha256"],
                          driver_sha256=spec["driver_sha256"], host_signatures_checked=len(spec["cases"]),
                          bench_cases=407, nop_sweep=5, checks=checks, mmio_writes=0,
                          dwt_reads=cpu.trace.count(CYCCNT), rollover_cases=rollovers)))


if __name__ == "__main__":
    main()
