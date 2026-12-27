"""Strict H723ZE CPU memory loader for the vector test. No hardware setup."""
from collections import Counter
import json
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
import vector_feedback_model as live
from boot_model import (make_m7, FLASH, END, DTCM, AXI, UC_PROT_READ, UC_PROT_EXEC,
                        UC_HOOK_MEM_READ, UC_ARM_REG_SP)
from unicorn import UC_PROT_WRITE
from reset19_board import (RAM, SPEC, IMAGE, MDMA, OSPI, CALLS, BOOT, digest, require,
                           UC_HOOK_CODE, UC_HOOK_MEM_WRITE)
from stack_model import Trace, check_guard, LAB_BOTTOM, TOP

LIMIT = FLASH+524288
DEEP = 1864  # Tiny's exhaustive witness reached 1868 in HAL MDMA_SetConfig.
TINY = json.loads((live.BASE/"config.json").read_bytes())["model"] == "tiny-dense"


class Inside(live.Console):
    """Preserve the original interrupt, startup, transfer and timeout checks."""

    def __init__(self, identity):
        self.identity, self.stop_on_release = identity, False
        self.m = m = make_m7()
        self.sym = dict(SPEC["symbols"], milliseconds=SPEC["symbols"]["uwTick"])
        self.diagnostic = self.sym["siant_diagnostic"]
        self.resource = SPEC["uart"]["resource"]
        self.rx, self.tx = (self.resource["dma"][name] for name in ("rx", "tx"))
        self.name = f"rx{self.rx['stream']}"
        self.digest = SPEC["uart"]["resource_sha256"]
        # The old HAL fixture checks all NOLOAD buffers for zero. Here pool and
        # DMA bytes may survive reset. Only the validity maps must be zero.
        self.spec = dict(selftest=False, sections={".valid": SPEC["sections"][".valid"]})
        self.io_check, self.hse_ready = None, True
        self.map_peripherals()
        for base in (OSPI, MDMA, 0x5200a000, 0x5200b000):
            m.mem_map(base, 4096)
        for base, size in RAM:
            m.mem_map(base, size, UC_PROT_READ | UC_PROT_WRITE)
            m.mem_write(base, b"\x6b"*size)
        self.seed_peripherals()
        self.put(0x52002000, 0x37)
        # make_m7 maps only [0x08000000,0x08080000). In particular there
        # is no backing at the previous model address. Install file payloads
        # at the physical load addresses only. Leave .data / .bss dirty.
        require([(a, b, p) for a, b, p in m.mem_regions() if a < LIMIT+524288 and b >= FLASH]
                == [(FLASH, LIMIT-1, UC_PROT_READ | UC_PROT_EXEC)], "unexpected Flash mapping")
        flash = bytearray(b"\xff"*524288)
        for load in SPEC["loads"]:
            p = load["offset"]
            payload = IMAGE[p:p+load["bytes"]]
            at = load["lma"] - FLASH
            require(digest(payload) == load["sha256"] and 0 <= at <= END-FLASH-len(payload), "bad Flash load")
            flash[at:at+len(payload)] = payload
        m.mem_write(FLASH, bytes(flash))
        self.flash_hash = digest(flash)
        require(digest(m.mem_read(FLASH, 524288)) == self.flash_hash and
                self.section(".data") == b"\x6b"*SPEC["sections"][".data"]["bytes"], "wrong power-up state")
        self.vectors = struct.unpack("<179I", m.mem_read(FLASH, 716))
        self.entry = self.vectors[1]
        require(self.entry == self.sym["Reset_Handler"] >= FLASH+1024 and self.vectors[0] == DTCM+131072,
                "invalid reset vector")
        self.reset_context = m.context_save()
        self.mmio = [(a, bytes(m.mem_read(a, b+1-a))) for a, b, _ in m.mem_regions() if a >= 0x40000000]
        self.boots, self.calls, self.irq_calls = [], Counter(), Counter()
        self.frames = self.received = self.ticks = 0
        self.cut = self.bound = False
        for pc in (SPEC["success"], self.sym["board_receive"], self.sym["board_send"], self.sym["board_fatal"]):
            m.hook_add(UC_HOOK_CODE, self.breakpoint, begin=pc & ~1, end=pc & ~1)
        for name in (*BOOT, *CALLS):
            pc = self.sym[name] & ~1
            m.hook_add(UC_HOOK_CODE, self.called, user_data=name, begin=pc, end=pc)
        m.hook_add(UC_HOOK_MEM_WRITE, self.enable_irq, begin=0xe000e100, end=0xe000e11f)

        self.low_sp = TOP
        self.trace = Trace.for_image(m, SPEC) if TINY else None
        self.low_write, self.deep_calls, self.deep_pc = TOP, 0, None
        if not self.trace:
            # For the full model, observe the low-address portion of the
            # stack only. All deeper stores still pass the same address filter.
            m.hook_add(UC_HOOK_MEM_WRITE, self.deep, begin=LAB_BOTTOM, end=TOP-DEEP)
        self.guards = [(self.sym["_ebss"], LAB_BOTTOM), (AXI+307200, AXI+327680), (0x30004840, 0x30008000)]
        for a, b in self.guards:
            m.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, self.guard, begin=a, end=b-1)

    def guard(self, cpu, access, address, size, value, _):
        raise ValueError(f"forbidden SRAM access {address:#x} size={size}")

    def deep(self, m, access, address, size, value, _):
        self.deep_calls += 1
        if address < self.low_write:
            self.low_write = address
            self.deep_pc = self.pc()

    def called(self, m, addr, size, name):
        if self.trace and name == "Reset_Handler":
            # Guard only the unallocated bytes, after recording the pristine
            # dirty SRAM snapshot. The data, pools and stack are unchanged.
            self.trace.enable()
        sp = m.reg_read(UC_ARM_REG_SP)
        require(LAB_BOTTOM <= sp <= TOP and not sp % 4, "SP outside reserved stack")
        self.low_sp = min(self.low_sp, sp)
        super().called(m, addr, size, name)

    def proof(self):
        stack = bytes(self.m.mem_read(LAB_BOTTOM, TOP-LAB_BOTTOM))
        first = next(i for i, b in enumerate(stack) if b != 0x6b)
        for i, (a, b) in enumerate(self.guards):
            expected = self.trace.canary if self.trace and i == 0 else b"\x6b"*(b-a)
            require(self.m.mem_read(a, b-a) == expected, "changed guard bytes")
        require(digest(self.m.mem_read(FLASH, 524288)) == self.flash_hash and
                self.get(0xe000ed08) == FLASH, "changed Flash or VTOR")
        trace = self.trace.report() if self.trace else None
        if not trace:
            require(self.deep_calls and self.deep_pc, "no deep store observed")
            trace = dict(top=TOP, bottom=LAB_BOTTOM, reserved=TOP-LAB_BOTTOM,
                         deepest_store=TOP-self.low_write, deepest_store_pc=self.deep_pc,
                         observed_stores=self.deep_calls, stack_peak_bytes=None)
        trace["min_traced_depth"] = 1 if TINY else DEEP
        require(trace["deepest_store"] >= len(stack)-first, "missed stack write")
        return dict(node=self.identity, flash_sha256=self.flash_hash, guards=self.guards,
                    sampled_sp_depth=TOP-self.low_sp, deepest_changed_byte=len(stack)-first,
                    store_trace=trace, exception_stacking=False, worst_case_bytes=None)


class Measured(live.Processor):
    def evidence(self):
        item = super().evidence()
        item["memory"] = self.serial.proof()
        return item


if __name__ == "__main__":
    # Bind only the memory loader and its observation class, once, inside
    # this throwaway process. No edits to the archived vector test or ELF.
    live.Console, live.Processor = Inside, Measured
    check_guard()
    live.main()
