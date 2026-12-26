"""Observe actual CPU stores. This never estimates physical interrupt depth."""
import json
from pathlib import Path
import sys

sys.path[:0] = ["/", "/fixtures"]
from boot_model import Board, make_m7, check_double, FLASH, DTCM
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_SP

BASE = Path("/fixtures")
TOP = DTCM + 131072
LAB_BOTTOM = TOP - 16384


class Violation(RuntimeError):
    pass


class Trace:
    def __init__(self, cpu, bottom, allocated):
        self.m = cpu
        self.bottom = bottom
        assert DTCM <= allocated <= bottom - 64 < bottom < TOP and bottom % 8 == 0
        self.start = allocated
        # Cover the entire unused interval preceding the reserved stack.
        self.canary = bytes((i * 137 + 23) % 256 for i in range(bottom - allocated))
        self.lowest = self.low_sp = TOP
        self.pc = self.writes = 0
        self.active = False
        cpu.hook_add(UC_HOOK_MEM_WRITE, self.store, begin=allocated, end=TOP - 1)

    @classmethod
    def for_image(cls, cpu, spec, bottom=LAB_BOTTOM):
        end = DTCM
        for name, sec in spec["sections"].items():
            if name == ".stack" or not DTCM <= sec["base"] < TOP:
                continue
            end = max(end, sec["base"] + sec["bytes"])
        return cls(cpu, bottom, end)

    def enable(self):
        assert not self.active
        self.m.mem_write(self.start, self.canary)
        self.active = True

    def store(self, cpu, _kind, address, size, _value, _user):
        if not self.active:
            return
        sp = cpu.reg_read(UC_ARM_REG_SP)
        if address < self.bottom or address + size > TOP or not self.bottom <= sp <= TOP or sp % 4:
            raise Violation(f"store {address:#x} size {size} SP {sp:#x} PC {cpu.reg_read(UC_ARM_REG_PC):#x}")
        self.writes += 1
        self.low_sp = min(self.low_sp, sp)
        if address < self.lowest:
            self.lowest = address
            self.pc = cpu.reg_read(UC_ARM_REG_PC)

    def report(self):
        if self.m.mem_read(self.start, len(self.canary)) != self.canary:
            raise Violation("changed guard bytes")
        assert self.active and self.writes and self.pc and self.bottom <= self.lowest < TOP
        return dict(top=TOP, bottom=self.bottom, reserved=TOP - self.bottom,
                    deepest_store=TOP - self.lowest, lowest_address=self.lowest,
                    deepest_store_pc=self.pc, depth_at_sampled_sp=TOP - self.low_sp,
                    guard_bytes=len(self.canary), observed_stores=self.writes,
                    stack_peak_bytes=None)


def check_guard():
    # A real Thumb PUSH {r0,r1} must be accepted exactly at the bottom and
    # rejected one word below. A direct test write checks the final sentinel.
    for spill in (False, True):
        m = make_m7()
        m.mem_map(DTCM, TOP - DTCM)
        m.mem_write(FLASH, bytes.fromhex("03b4"))
        trace = Trace(m, LAB_BOTTOM, LAB_BOTTOM - 64)
        trace.enable()
        m.reg_write(UC_ARM_REG_SP, LAB_BOTTOM + (4 if spill else 8))
        try:
            m.emu_start(FLASH | 1, FLASH + 2, timeout=500000, count=1)
        except Violation:
            assert spill
            continue
        assert not spill and trace.report()["deepest_store"] == 16384
        m.mem_write(LAB_BOTTOM - 64, b"\x00")
        try:
            trace.report()
        except Violation:
            continue
        raise AssertionError("guard corruption was not reported")


def command(name):
    from uart_load import frame
    b = Board(name)
    bottom = b.sym["_stack_bottom"]
    section = b.spec["sections"][".stack"]
    assert bottom == section["base"] and bottom + section["bytes"] == b.sym["_estack"] == TOP
    trace = Trace.for_image(b.m, b.spec, bottom)

    def start(m, _pc, _size, _user):
        # ECC clearing deliberately writes every DTCM byte before C startup.
        assert m.reg_read(UC_ARM_REG_SP) == TOP and not any(m.mem_read(bottom, TOP - bottom))
        trace.enable()

    main = b.sym["main"] & ~1
    b.m.hook_add(UC_HOOK_CODE, start, begin=main, end=main)
    b.boot()
    init = trace.report()
    for sample in b.spec["vectors"]["samples"]:
        assert b.exchange(bytes.fromhex(sample["request"])).hex() == sample["response"]
    for _ in range(2):
        assert b.exchange(frame(3)) == frame(3, True)
    assert b.words()[5] == 18
    b.transmit(b.packet(1, 4))
    b.dma_irq(b.tx, 8)
    b.expect_fault(b.pc(), 0x308)
    return dict(image="bin", sha256=b.spec["sha256"], at_idle=init, through_tx_error=trace.report())


def bench():
    from dwt_model import Counter, OK, readout
    spec = json.loads((BASE / "dwt.json").read_text())
    device = Counter(spec)
    trace = Trace.for_image(device.m, spec)
    trace.enable()
    for sample in spec["cases"]:
        assert device.call("dwt_prepare", sample["index"], sample["nops"])
        executed = device.sample(OK, readout(41) + readout(123))
        if sample["nops"]:
            assert executed == sample["nops"]
    assert device.calls == 412
    return dict(image="elf", sha256=spec["sha256"], cases=device.calls, trace=trace.report())


def port():
    from device import Model, SPEC
    from arm_cluster import ArmCluster, load_driver, replay
    from uart_load import busy
    traces = []

    def measured(**kwargs):
        cpu = Model(**kwargs)
        assert cpu.status == 0 and cpu.serial.pc() == cpu.sym["board_receive"] & ~1
        trace = Trace.for_image(cpu.m, SPEC)
        trace.enable()
        traces.append(trace)
        return cpu

    driver = load_driver(BASE / "peer.so")
    result = replay(BASE / "vectors", driver, 5, cluster=lambda *args: ArmCluster(*args, measured))
    assert result["ok"] and result["checkpoint_bytes"] == 1056 and len(traces) == 2
    vectors = [t.report() for t in traces]
    events = {}
    for case in ("ok", "timeout", "uart", "overflow"):
        busy(measured, case)
        events[case] = traces[-1].report()
    return dict(image="elf", sha256=SPEC["sha256"], vectors=vectors, mdma=events)


def run():
    check_double()
    if (BASE / "port.json").is_file():
        return port()
    if (BASE / "dwt.json").is_file():
        return bench()
    check_guard()
    return dict(cpu_model=make_m7().ctl_get_cpu_model(), mmio="synthetic", hardware_verified=False,
                deployable=False, stack_peak_bytes=None, exception_stacking=False,
                guard_checks=["exact_bottom", "push_overrun", "sentinel_changed"],
                command=command("command"), selftest=command("loop"))


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
