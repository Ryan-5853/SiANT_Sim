"""Replay HAL initialization and a driver admission check. Never emulate an external peripheral."""
import json
import sys

sys.path.insert(0, "/fixtures")
from hal_model import Cube, RCC, UART, UC_HOOK_CODE, check_double
from unicorn import UC_HOOK_MEM_WRITE

OSPI, OSPIM, MDMA = 0x52005000, 0x5200b400, 0x52000040
FAULTS = {"kernel_source": 3, "ospi_irq": 4, "mdma_irq": 5, "prescaler": 4, "request": 5, "fifo": 4}
ISER = 0xe000e100


class Probe(Cube):
    def __init__(self, name, fault=None):
        self.fault = fault
        self.before = None
        self.accesses = []
        super().__init__(name)
        pc = self.sym["fw_ospi_bind"] & ~1
        self.m.hook_add(UC_HOOK_CODE, self.inspect_controller, begin=pc, end=pc)
        if fault == "kernel_source":
            pc = self.sym["siant_check_ospi"] & ~1
            self.m.hook_add(UC_HOOK_CODE, self.change_source, begin=pc, end=pc)
        for lo, hi in ((OSPI+0x50, OSPI+0x53), (OSPI+0x110, OSPI+0x113)):
            self.m.hook_add(UC_HOOK_MEM_WRITE, self.deny, begin=lo, end=hi)

    def change_source(self, *_):
        self.put(RCC+0x4c, self.get(RCC+0x4c) | 0x10)

    def deny(self, _cpu, _access, addr, _size, _value, _user):
        self.accesses.append(addr)
        raise AssertionError(f"unexpected external access at {addr:#x}")

    def map_peripherals(self):
        super().map_peripherals()
        for base in (0x52000000, OSPI, 0x5200a000, 0x5200b000):
            self.m.mem_map(base, 4096)

    def inspect_controller(self, _cpu, _addr, _size, _user):
        assert not self.get(UART) and self.io_check and self.before is None
        a = self.get(RCC+0xd4)
        assert a & 0x204001 == 0x204001 and self.get(RCC+0x4c) & 0x30 == 0, hex(a)
        for pin, af in self.spec["pads"].items():
            base = 0x58020000 + (ord(pin[1])-ord("A"))*0x400
            bit = int(pin[2:])
            assert (self.get(base) >> (2*bit)) & 3 == 2, pin
            assert (self.get(base+4) >> bit) & 1 == 0, pin
            assert (self.get(base+8) >> (2*bit)) & 3 == 3, pin
            assert (self.get(base+12) >> (2*bit)) & 3 == 0, pin
            assert self.get(base+32+4*(bit//8)) >> (4*(bit%8)) & 15 == af, pin
        pcr = self.get(OSPIM+4)
        assert pcr == 0x03010101, hex(pcr)
        assert self.get(OSPI) & 1 and self.get(OSPI+12) & 255 == 3
        assert (self.get(OSPI+8) >> 16) & 31 == 18
        assert not self.get(MDMA+12) & 1 and self.get(MDMA+0x28) & 63 == 22
        for n in (92, 122):
            assert not self.get(ISER+(n//32)*4) & (1 << (n%32))
        self.before = dict(ospim_pcr1=pcr, mdma_request=self.get(MDMA+0x28) & 63,
                           prescaler=1+(self.get(OSPI+12) & 255), pads=len(self.spec["pads"]))
        if self.fault in ("ospi_irq", "mdma_irq"):
            irq = 92 if self.fault == "ospi_irq" else 122
            self.put(ISER+4*(irq//32), 1 << (irq%32))
        elif self.fault == "prescaler":
            self.put(OSPI+12, self.get(OSPI+12) ^ 1)
        elif self.fault == "request":
            self.put(MDMA+0x28, 23)
        elif self.fault == "fifo":
            self.put(OSPI, self.get(OSPI) | (1 << 8))


check_double()
for name in ("rx0", "rx2"):
    board = Probe(name)
    board.exercise()
    assert board.before is not None and not board.accesses
    for label, failure in FAULTS.items():
        faulty = Probe(name, label)
        faulty.expect_fault(faulty.entry, 0x30000 | failure)
        assert faulty.before == (None if label == "kernel_source" else board.before)
        assert not faulty.get(UART) and not faulty.accesses
    print(json.dumps(dict(name=name, checked=board.before, boot_ram=board.io_check, rejected=FAULTS,
                          double_probe="vcvt.f64.f32",
                          bind_passed=True, external_access=False, hardware_verified=False)))
