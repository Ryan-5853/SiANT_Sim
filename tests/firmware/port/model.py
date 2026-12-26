"""Unicorn Cortex-M7 plus deliberately synthetic MMIO and ticket fixtures.
No claims about physical timing, bus ownership or the peer protocol."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

sys.path.insert(0, "/")
from boot_model import make_m7, check_double
from unicorn import UcError, UC_HOOK_MEM_WRITE, UC_HOOK_CODE
from unicorn.arm_const import (UC_CPU_ARM_CORTEX_M7, UC_ARM_REG_SP, UC_ARM_REG_PC, UC_ARM_REG_LR,
                               UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)

RETURN = 0x0807fffc
AXI, DTCM, MDMA = 0x24000000, 0x20000000, 0x52000000
LOGICAL = 0x01000000
BUSY, TC, TE = 32, 2, 1
INVALIDATE, CLEAN, BOTH = 0xe000ef5c, 0xe000ef68, 0xe000ef70
MASK = (1 << 32) - 1

SPEC = json.loads(Path("/fixtures/port.json").read_text())
IMAGE = Path("/fixtures/port.elf").read_bytes()
assert hashlib.sha256(IMAGE).hexdigest() == SPEC["sha256"]
COUNTS = Counter()


def record(op, *args, fmt=0):
    return struct.pack("<4B7I", op, fmt, 0, 0, *args, *[0] * (7 - len(args)))


def packet(seq, records, epoch=1, kind=1):
    raw = struct.pack("<2s4BHII", b"SA", 0, 1, kind, 0, len(records), epoch, seq) + b"".join(records)
    return raw + struct.pack("<I", zlib.crc32(raw))


class Model:
    def __init__(self, instance=1, inject=0, segment=4093, cached=0, enabled_irq=None,
                 peer=None, node=0, windows=0):
        self.m = m = make_m7()
        m.mem_map(DTCM, 128 << 10)
        m.mem_map(AXI, 320 << 10)
        m.mem_map(0xe000e000, 4096)
        m.mem_map(MDMA, 4096)
        self.ospi = 0x52005000 if instance == 1 else 0x5200a000
        self.channel = 0 if instance == 1 else 15
        self.dma = MDMA + 0x40 * (1 + self.channel)
        self.req_id = 22 if instance == 1 else 32
        m.mem_map(self.ospi, 4096)
        if "uart" in SPEC:
            memory = SPEC["uart"]["resource"]["memory"]
            m.mem_map(0, memory["itcm_bytes"])
            m.mem_map(memory["dma_region"]["base"], memory["dma_region"]["bytes"])
        for v in SPEC["sections"].values():
            if not v["noload"]:
                m.mem_write(v["base"], IMAGE[v["offset"]:v["offset"] + v["bytes"]])
        self.sym = SPEC["symbols"]
        self.peer, self.node = peer, node
        if peer is None:
            self.windows = {0x120000: bytearray(65536), 0xff0000 if inject == 27 else 0x240000: bytearray(65536)}
        else:
            assert 1 <= windows <= 8
            self.windows = {0x120000 * (j + 1): None for j in range(windows)}
            self.put(self.sym["lab_node"], node)
            self.put(self.sym["lab_external_windows"], windows)
            pc = self.sym["lab_decide"] & ~1
            m.hook_add(UC_HOOK_CODE, self.ticket, begin=pc, end=pc)
        self.lanes = inject == 26
        self.inject = inject
        self.segment = segment
        self.cache, self.transfers = [], []
        self.active = None
        self.mode = "dma_first"
        self.fault_segment = None
        self.isolated = False
        self.put(0xe000ed88, 0xf << 20)  # hard-float run context
        if enabled_irq is not None:
            self.put(0xe000e100 + 4 * (enabled_irq // 32), 1 << (enabled_irq % 32))
        for label, callback in (("lab_clock", self.clock), ("lab_isolate", self.isolate)):
            pc = self.sym[label] & ~1
            m.hook_add(UC_HOOK_CODE, callback, begin=pc, end=pc)
        for addr in (self.dma + 4, self.dma + 12, self.ospi, self.ospi + 0x24, INVALIDATE, CLEAN, BOTH):
            m.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=addr, end=addr)
        self.serial = None
        if "uart" in SPEC:
            from native_uart import Console
            self.serial = Console(self, SPEC["uart"])
        self.status = self.call("lab_init", instance, inject, segment, cached)
        if self.serial and self.status == 0:
            self.serial.start()

    def get(self, p):
        return int.from_bytes(self.m.mem_read(p, 4), "little")

    def put(self, p, value):
        self.m.mem_write(p, struct.pack("<I", value & MASK))

    def state(self):
        return struct.unpack("<20I", self.m.mem_read(self.sym["lab_state"], 80))

    def call(self, name, *args):
        m = self.m
        m.reg_write(UC_ARM_REG_SP, DTCM + (128 << 10))
        m.reg_write(UC_ARM_REG_LR, RETURN | 1)
        for reg, arg in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            m.reg_write(reg, arg)
        # Per-call watchdog. Avoid a Python/TCG instruction counter on full-model kernels.
        try:
            m.emu_start(self.sym[name] | 1, RETURN, timeout=5000000, count=0 if self.peer else 16000000)
        except UcError as exc:
            pc = m.reg_read(UC_ARM_REG_PC)
            sym = max((v & ~1, k) for k, v in self.sym.items() if (v & ~1) <= pc)
            raise ValueError(f"CPU error at {sym[1]}+0x{pc - sym[0]:x} (0x{pc:08x}): {exc}") from exc
        if self.isolated:
            return None
        assert m.reg_read(UC_ARM_REG_PC) == RETURN, (name, self.mode, hex(m.reg_read(UC_ARM_REG_PC)))
        return m.reg_read(UC_ARM_REG_R0)

    def ticket(self, m, _pc, _size, _user):
        args = struct.unpack("<9I", m.mem_read(self.sym["lab_args"], 36))
        self.put(self.sym["lab_status"], self.peer.ticket(self, args))

    def isolate(self, m, _pc, _size, _user):
        self.isolated = True
        m.emu_stop()

    def write(self, _m, _kind, addr, size, value, _user):
        assert size == 4
        if addr == self.ospi + 0x24:
            self.put(self.ospi + 0x20, self.get(self.ospi + 0x20) & ~value)
        elif addr == self.dma + 4:
            self.put(self.dma, self.get(self.dma) & ~value)
            if not self.get(self.dma):
                self.put(MDMA, 0)
        elif addr == self.ospi and (value & 4) and not (self.get(addr) & 4):
            self.submit(value)
        elif addr == self.dma + 12 and self.active and (self.get(addr) & 1) and not (value & 1):
            # Disable request after timeout/error. The isolated fixture can
            # acknowledge stop or deliberately keep the peripheral busy.
            if self.active["mode"] not in ("stuck", "dma_first", "port_first", "busy_tail", "late_error", "missing_tc"):
                self.put(self.ospi + 0x20, 0)
                self.active = None
        elif addr in (INVALIDATE, CLEAN, BOTH):
            self.cache.append((addr, value))

    def submit(self, cr):
        o, d = self.ospi, self.dma
        assert not self.active, "MDMA was reused before port idle"
        assert self.get(d + 12) & 7 == 7 and self.get(d + 0x28) & 0x3f == self.req_id
        n = self.get(d + 0x14) & 0x1ffff
        assert n == self.get(o + 0x40) + 1 and 0 < n <= self.segment
        src, dest = self.get(d + 0x18), self.get(d + 0x1c)
        read = (cr >> 28) & 3
        assert read in (0, 1)
        assert (src if read else dest) == o + 0x50
        local = dest if read else src
        assert AXI <= local <= AXI + 262144 - n
        assert self.get(d + 0x10) == (8 if read else 2)
        assert self.get(o + 0x110) == (0x5aa5 if read else 0xa55a)
        assert self.get(o + 0x108) & 31 == (7 if read else 0)
        assert self.get(o + 0x100) == (0x04002311 if self.lanes and not read else 0x04002414)
        at = self.get(o + 0x48)
        base = next(k for k in self.windows if k <= at < k + 65536)
        assert at + n <= base + 65536
        self.transfers.append((read, local, at, n))
        mode = self.mode if self.fault_segment in (None, len(self.transfers)) else "dma_first"
        self.active = dict(read=read, local=local, buf=self.windows[base], at=at - base, n=n,
                           window=tuple(self.windows).index(base),
                           phase=0, mode=mode)
        self.put(o + 0x20, BUSY)
        COUNTS["segments"] += 1

    def clock(self, _m, _pc, _size, _user):
        a = self.active
        if a is None:
            return
        d, o = self.dma, self.ospi
        a["phase"] += 1
        phase, mode = a["phase"] - 2, a["mode"]
        if phase <= 0:
            return
        sr = o + 0x20
        if mode in ("timeout", "stuck", "frozen_tick"):
            if mode != "frozen_tick":
                self.put(self.sym["lab_ms"], self.get(self.sym["lab_ms"]) + 5)
            return
        if mode == "missing_ctc":
            self.put(sr, TC)
            return
        if mode == "dma_error":
            self.put(d, TE | TC)
            self.put(MDMA, 1 << self.channel)
            return
        if mode == "port_error":
            self.put(sr, BUSY | TC | TE)
            return
        if mode == "port_first" and phase == 1:
            self.put(sr, TC)
            return
        if phase == (2 if mode == "port_first" else 1):
            at, n, local = a["at"], a["n"], a["local"]
            if mode == "short":
                n -= 1
            if self.peer:
                self.peer.segment(self, a["window"], a["read"], local, at, n)
            elif a["read"]:
                self.m.mem_write(local, bytes(a["buf"][at:at + n]))
            else:
                a["buf"][at:at + n] = self.m.mem_read(local, n)
            self.put(d + 0x14, a["n"] - n)
            self.put(d, TC)
            self.put(MDMA, 1 << self.channel)
            if mode == "port_first":
                self.active = None
        elif phase == 2 and mode == "missing_tc":
            self.put(sr, 0)
            self.active = None
        elif phase == 2 and mode == "busy_tail":
            self.put(sr, TC | BUSY)
        elif phase == 2 and mode == "late_error":
            self.put(sr, TE | TC)
            self.active = None
        else:
            self.put(sr, TC if mode != "busy_tail" else 0)
            self.active = None

    def grant(self, window, generation, n, read):
        assert self.call("lab_ticket", window, generation, n, int(read)) is not None

    def issue(self, seq, *records, epoch=1, code=0, slot=0, detail=0, isolated=False):
        raw = packet(seq, records, epoch)
        self.m.mem_write(self.sym["lab_request"], raw)
        size = self.call("lab_frame", len(raw))
        if isolated:
            assert self.isolated
            return
        assert size == 52, (size, self.isolated, self.mode)
        reply = bytes(self.m.mem_read(self.sym["lab_reply"], size))
        body = struct.pack("<HH7I", code, slot if code else 65535, 0 if code else len(records), detail,
                           0, 0, 0, 0, 0)
        expected = packet(seq, [body], epoch, 255 if code else 129)
        assert reply == expected, (self.mode, seq, reply.hex(), expected.hex(), self.state())
        COUNTS["frames"] += 1

    def ready(self):
        assert self.status == 0, self.status
        self.issue(0, record(2))


def binding():
    for tag, expected in enumerate([0, 1, 1, 2, 2, 2, 2, 2, 2, 2, 3, 3, 4, 4, 4, 5, 5, 5, 5, 5, 5,
                                    6, 6, 6, 7, 7, 0, 0, 1, 4, 4, 4, 4]):
        model = Model(inject=tag)
        assert model.status == expected, (tag, model.status, expected)
        assert not model.transfers
        COUNTS["bindings"] += 1
    for irq, expected in ((92, 4), (122, 5), (150, 4)):
        model = Model(instance=2 if irq == 150 else 1, enabled_irq=irq)
        assert model.status == expected, (irq, model.status)
        COUNTS["bindings"] += 1
    for segment in (0, 65537):
        model = Model(segment=segment)
        assert model.status == (7 if not segment else 2), model.status
        COUNTS["bindings"] += 1

def exchange(instance, segment, cached, n, mode="dma_first", inject=0):
    m = Model(instance, inject, segment, cached)
    m.ready()
    m.mode = mode
    payload = bytes((j * 131 + 17) % 256 for j in range(n))
    source, dest = m.windows
    m.windows[source][:n] = payload
    m.m.mem_write(AXI + n, b"\xdd")
    m.windows[dest][:] = b"\xcc" * 65536
    m.grant(0, 1, n, True)
    m.grant(1, 1, n, False)
    load = [record(0x14, LOGICAL, 0, 1, n, 1), record(4, 1)]
    m.issue(1, *load)
    m.issue(1, *load)
    assert m.m.mem_read(AXI, n + 1) == payload + b"\xdd"
    store = [record(0x15, LOGICAL, 1, 1, n, 1), record(4, 1)]
    m.issue(2, *store)
    m.issue(2, *store)
    assert bytes(m.windows[dest]) == payload + b"\xcc" * (65536 - n)
    spans = [(off, min(segment, n - off)) for off in range(0, n, segment)]
    expected = [(read, AXI + off, addr + off, size)
                for read, addr in ((1, source), (0, dest)) for off, size in spans]
    assert m.transfers == expected
    assert m.state()[:16] == (2, 2, 0, len(spans), len(spans), 0, 0, len(expected), len(expected),
                              0, 1, 4, 0, 0, 0, 0), m.state()
    assert m.cache == ([(op, AXI + j) for op in (BOTH, INVALIDATE, CLEAN)
                        for j in range(0, n, 32)] if cached else []), m.cache[:10]
    COUNTS["exchanges"] += 1
    COUNTS["two_way_bytes"] += 2 * n


def gemv():
    m = Model(segment=7)
    m.ready()
    inp, out = m.windows
    m.windows[inp][:24] = struct.pack("<6f", 1, 2, 3, -1, 0, 4)
    m.windows[out][:12] = struct.pack("<3f", 2, -1, 3)
    m.grant(0, 1, 24, True)
    m.grant(1, 1, 12, True)
    m.issue(1, record(0x10, LOGICAL, 0, 1, 24), record(0x14, LOGICAL + 32, 1, 1, 12, 1),
            record(4, 1), record(0x21, LOGICAL + 64, LOGICAL, LOGICAL + 32, 2, 3, fmt=1))
    m.grant(1, 2, 8, False)
    m.issue(2, record(0x11, LOGICAL + 64, 1, 2, 8))
    assert struct.unpack("<2f", m.windows[out][:8]) == (9.0, 10.0)
    assert m.state()[:5] == (3, 3, 0, 6, 2)
    COUNTS["gemv"] += 1


def faults():
    # Errors injected only after a successful first segment. Never expose a
    # partial write or leave a half-loaded local buffer marked as readable.
    for mode, code, detail in (("timeout", 15, 2), ("frozen_tick", 15, 2),
                               ("missing_tc", 15, 2), ("missing_ctc", 15, 2),
                               ("dma_error", 14, 3), ("port_error", 14, 3),
                               ("late_error", 14, 3), ("short", 14, 4)):
        m = Model(segment=7, cached=1)
        m.ready()
        m.issue(1, record(0x13, LOGICAL, 16, 0xcc))
        assert m.state()[16] == 65535
        m.put(m.sym["lab_ms"], MASK - 10)
        m.mode, m.fault_segment = mode, 2
        m.grant(0, 1, 16, True)
        load = record(0x10, LOGICAL, 0, 1, 16)
        m.issue(2, load, code=code, detail=detail)
        m.issue(2, load, code=code, detail=detail)
        s = m.state()
        assert len(m.transfers) == 2 and s[:3] == (1, 0, 1), (mode, s)
        assert s[9:11] == (1, 4) and not any(s[12:17]), (mode, s)
        assert m.cache == [(BOTH, AXI), (INVALIDATE, AXI)]
        # RESET alone does not restore a suspect physical channel.
        m.issue(0, record(2), epoch=2)
        m.grant(0, 2, 16, True)
        m.issue(1, record(0x10, LOGICAL, 0, 2, 16), epoch=2, code=14, detail=6)
        assert len(m.transfers) == 2
        COUNTS["faults"] += 1

    m = Model(segment=7)
    m.ready()
    m.mode = "timeout"
    m.grant(0, 1, 16, True)
    # Fill an independent source with a quiet NaN, then fault during DMA.
    m.issue(1, record(0x13, 0x02000000, 4, 255))
    m.issue(2, record(0x14, LOGICAL, 0, 1, 16, 1),
            record(0x25, 0x02000004, 0x02000000, 1, 0x3f800000, fmt=1), record(4, 1),
            code=13, slot=1)
    assert m.state()[:3] == (1, 0, 1) and not any(m.state()[12:17])
    COUNTS["faults"] += 1

    m = Model()
    m.ready()
    m.grant(0, 1, 16, True)
    for k, request in enumerate((record(0x10, LOGICAL, 0, 2, 16),
                                 record(0x10, LOGICAL, 0, 1, 15),
                                 record(0x10, LOGICAL, 1, 1, 16))):
        m.issue(k + 1, request, code=11, detail=1 if k == 2 else 0)
    m.put(m.sym["lab_fault"], 1)
    m.issue(4, record(0x10, LOGICAL, 0, 1, 16), code=14, detail=6)
    assert not m.transfers and not m.state()[0]
    COUNTS["faults"] += 4

    m = Model()
    m.ready()
    m.put(m.sym["lab_fault"], 2)
    m.grant(0, 1, 16, True)
    m.issue(1, record(0x10, LOGICAL, 0, 1, 16), code=14, detail=3)
    assert m.state()[:3] == (1, 0, 1) and not any(m.state()[12:17])
    COUNTS["faults"] += 1

    m = Model(segment=7, cached=1)
    m.ready()
    m.issue(1, record(0x13, LOGICAL, 16, 0xaa))
    m.mode, m.fault_segment = "short", 2
    m.grant(0, 1, 16, False)
    m.issue(2, record(0x11, LOGICAL, 0, 1, 16), code=14, detail=4)
    assert m.state()[:3] == (1, 0, 1) and m.state()[16] == 65535
    assert m.cache == [(CLEAN, AXI)]
    COUNTS["faults"] += 1

    m = Model(cached=1)
    m.ready()
    m.mode = "stuck"
    m.grant(0, 1, 16, True)
    m.issue(1, record(0x10, LOGICAL, 0, 1, 16), isolated=True)
    assert m.state()[:3] == (1, 0, 0) and m.cache == [(BOTH, AXI)]
    COUNTS["isolations"] += 1


if __name__ == "__main__":
    check_double()
    if Path("/fixtures/arm_cluster.py").is_file():
        sys.path.insert(0, "/fixtures")
        from arm_cluster import run
        sys.exit(run(Model))
    binding()
    exchange(1, 4093, 0, 65536)
    exchange(2, 65536, 0, 65536, "port_first", 27)
    exchange(1, 7, 1, 33, "dma_first", 26)
    exchange(2, 1, 1, 1, "busy_tail")
    gemv()
    faults()
    print(json.dumps(dict(COUNTS, cpu="cortex-m7", cpu_model=UC_CPU_ARM_CORTEX_M7, mmio="synthetic", hardware_verified=False)))
