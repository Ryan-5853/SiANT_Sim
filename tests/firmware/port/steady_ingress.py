"""Independent Thumb and HAL19 probes for the adapter's precise domain of equivalence."""
from collections import Counter
from hashlib import sha256
import struct

from boot_model import make_m7, END, RCC, UART
from hal19_model import Generated
from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MEM_WRITE, UcError
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC

from resume_wire import require
import steady_mmio as bus
import steady_mmio_probe as route


class Observed(bus.PeripheralBus):
    """Extra CPU-side hook for this audit only. It sees addresses before MMIO splitting."""
    def __init__(self, cpu, use_pages):
        super().__init__(cpu, use_pages)
        self.raw_count = 0
        self.raw = sha256()
        self.sites = Counter()
        self.inflight = None
        self.peripheral_pages = set()

    def incoming(self, cpu, kind, address, n, value, _):
        require(self.inflight is None and n in (1, 2, 4) and address % n == 0, "misaligned or overlapping access")
        pc = cpu.reg_read(UC_ARM_REG_PC)
        self.raw_count += 1
        self.raw.update(struct.pack("<IIBB", pc, address, kind, n))
        self.sites[(pc, kind, n)] += 1
        self.inflight = (kind, address, n)
        self.peripheral_pages.add(address & -4096)

    def emu_start(self, *args, **kwargs):
        if not self.started:
            self.cpu.hook_add(bus.MEM, self.incoming, begin=0x40000000, end=0xe000ffff)
        return super().emu_start(*args, **kwargs)

    def trace(self, access, address, size, value):
        # Reference bus only. The fast path hashes all transactions, including
        # words without callbacks. Cross-check read/write totals in evidence().
        super().trace(access, address, size, value)
        if not self.use_pages:
            require(self.inflight == (access, address, size), "inexact CPU observation")
            self.inflight = None

    def read(self, cpu, offset, size, base):
        if self.inflight != (UC_MEM_READ, offset+base, size):
            self.failure = ValueError("unexpected MMIO read fragment")
            cpu.emu_stop()
            return 0
        self.inflight = None
        return super().read(cpu, offset, size, base)

    def write(self, cpu, offset, size, value, base):
        if self.inflight != (UC_MEM_WRITE, offset+base, size):
            self.failure = ValueError("unexpected MMIO write fragment")
            cpu.emu_stop()
            return
        self.inflight = None
        super().write(cpu, offset, size, value, base)

    def evidence(self):
        result = super().evidence()
        require(self.raw_count == result["accesses"] and self.inflight is None, "guest/MMIO count mismatch")
        result.update(cpu_trace_sha256=self.raw.hexdigest(), pages=sorted(self.peripheral_pages),
                      sites=[(pc, "r" if op == UC_MEM_READ else "w", n, entries)
                             for (pc, op, n), entries in sorted(self.sites.items())])
        return result


def all_pages(pages):
    cpu = bus.PeripheralBus(make_m7(), pages)
    events = []
    for base in sorted(bus.PAGES):
        cpu.mem_map(base, 4096)
        for ordinal in range(2):
            cpu.hook_add(bus.MEM, lambda _, op, at, size, value, arg: events.append((arg, op, at, size)),
                         user_data=ordinal, begin=base, end=base+4095)
    expected = []
    for index, base in enumerate(sorted(bus.PAGES)):
        for n, wr, rd in ((1, "0870", "0878"), (2, "0880", "0888"), (4, "0860", "0868")):
            for address in (base, base+4096-n):
                value = (0x8a092831 + index) % (1 << (n*8))
                route.access(cpu, wr, address, value)
                require(route.access(cpu, rd, address) == value, "lost register bits")
                for op in (UC_MEM_WRITE, UC_MEM_READ):
                    expected.extend([(ordinal, op, address, n) for ordinal in range(2)])
    require(events == expected and len(events) == 336, "page callbacks missing or reordered")
    return cpu.evidence()


def misalignment(pages):
    # Outside this test ELF's naturally aligned peripheral traffic. Capture
    # the difference instead of claiming arbitrary programs are equivalent.
    m = bus.PeripheralBus(make_m7(), pages)
    base = 0x52005000
    m.mem_map(base, 4096)
    m.mem_write(base, bytes(range(8)))
    actual = []
    m.hook_add(UC_HOOK_MEM_READ, lambda _, op, address, n, value, user: actual.append((address-base, n)),
               begin=base, end=base+7)
    try:
        result = route.access(m, "0868", base+1)
    except ValueError as exc:
        require(not pages and "invalid MMIO" in str(exc) and actual == [(1, 4)], "unexpected ingress error")
        return actual
    require(pages and result == 0x04030201 and actual == [(0, 4), (4, 4)], "unexpected Unicorn split")
    return actual


def stalled(mode):
    # Model HSE unable to lock. Use the same short instruction budget on
    # both paths. This test does not assert an elapsed oscillator timeout.
    with bus.observed(mode):
        board = Generated()
    board.hse_ready = False
    for name in ("ExitRun0Mode", "SystemInit"):
        board.m.reg_write(UC_ARM_REG_LR, END | 1)
        board.run(board.sym[name], END)
        require(board.pc() == END, "preparation failed")
    board.run(board.entry, END, 60000)
    require(board.get(RCC) & (1 << 16) and not board.get(RCC) & (1 << 17), "missing HSE stall")
    require(not board.get(UART) and not board.enabled and not any(board.words()), "premature UART activation")
    return dict(trace=board.m.evidence(), pc=board.pc(), rcc=board.get(RCC), init=board.init_calls)


def execute(engine, image, config, driver, factory):
    require(not engine.exists() and image is None, "unexpected reference input")
    alignment = [misalignment(pages) for pages in (False, True)]
    regular, pages = [all_pages(flag) for flag in (False, True)]
    require(regular == pages and pages["accesses"] == 168, "aligned probes differ")
    old = bus.PeripheralBus
    try:
        bus.PeripheralBus = Observed
        failure = [stalled(mode) for mode in ("audit", "pages")]
        require(failure[0] == failure[1], "stalled clock state mismatch")
        original = route.exercise(driver, factory, "audit")
        mapped = route.exercise(driver, factory, "pages")
        require(mapped == original, "raw CPU or register access mismatch")
    finally:
        bus.PeripheralBus = old
    return dict(aligned_pages=regular, unaligned_ldr=alignment, stall=failure[0], live=mapped)
