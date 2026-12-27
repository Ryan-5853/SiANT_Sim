"""Test-only, vector-to-service execution without a PC or return-address handoff."""
from contextlib import redirect_stdout
import json
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
import limit19_model as xe
from limit19_model import live, SPEC, BOOT, MDMA, OSPI, RAM, digest, require, check_guard
from boot_model import (FLASH, UART, RCC, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PRIMASK,
                        UC_HOOK_MEM_READ)
from reset19_board import UC_HOOK_CODE, UC_HOOK_MEM_WRITE, OSPIM, h723_clock

UNSET = 0xffffffff
FLOW = ["fixture_start", "hal_prepare", "__wrap_fw_ospi_bind", "hal_prepare",
        "__wrap_fw_ospi_bind", "fw_ospi_bind", "hal_service"]


class Linked(xe.Inside):
    """The only new stimulus is a test-only slot and roster. No hardware protocol."""

    def __init__(self, identity):
        super().__init__(identity)
        self.roster = [identity, 0, 1, 2, 3]
        self.expected = 8
        self.visits, self.starts, self.assignments = [], 0, []
        self.booting = False
        for symbol in dict.fromkeys(FLOW):
            pc = self.sym[symbol] & ~1
            self.m.hook_add(UC_HOOK_CODE, self.note, user_data=symbol, begin=pc, end=pc)

    def startup_write(self, m, access, at, size, value, extra):
        if self.runtime_ready:
            # Only actual guest stores through the CPU memory hook count.
            for name in ("requested_node", "bound_node"):
                if at < self.sym[name]+4 and at+size > self.sym[name]:
                    require(at == self.sym[name] and size == 4, "partial identity store")
                    self.assignments.append(dict(name=name, pc=self.pc(), value=value, calls=len(self.visits)))
        super().startup_write(m, access, at, size, value, extra)

    def called(self, m, addr, size, name):
        super().called(m, addr, size, name)
        if name == "main":
            self.main_lr = m.reg_read(UC_ARM_REG_LR)
            require(addr == SPEC["sequence"]["main"] and self.main_lr == SPEC["sequence"]["reset_call"]+5,
                    "wrong call to main")

    def note(self, m, address, size, symbol):
        require(self.booting, "unexpected service re-entry")
        lr = m.reg_read(UC_ARM_REG_LR)
        require(len(self.visits) < len(FLOW) and lr == SPEC["sequence"]["bl_sites"][len(self.visits)]+5,
                "unexpected guest return address")
        self.visits.append(dict(function=symbol, pc=address, lr=lr, sp=m.reg_read(UC_ARM_REG_SP)))
        require([row["function"] for row in self.visits] == FLOW[:len(self.visits)], "out-of-order calls")
        requested = self.get(self.sym["requested_node"])
        bound = self.get(self.sym["bound_node"])
        if symbol == "fixture_start":
            require(lr == SPEC["success"]+1 and self.init_calls == BOOT and not self.calls and
                    requested == bound == UNSET, "not called from the verified end of generated main")
            self.before_service()
            slot = self.sym["fixture_input"]
            require(bytes(m.mem_read(slot, 20)) == b"\xff"*20 and
                    self.get(self.sym["fixture_outcome"]) == 0, "unsafe linked default")
            if self.roster is not None:
                m.mem_write(slot, struct.pack("<5I", *self.roster))
        elif symbol in ("hal_prepare", "__wrap_fw_ospi_bind"):
            require(requested == (UNSET if len(self.visits) < 4 else self.identity)
                    and bound == UNSET and not any(self.words()) and self.retained() == self.boots[0]["retained"],
                    "unexpected identity or early binding")
        elif symbol == "fw_ospi_bind":
            require(requested == self.identity and bound == UNSET, "wrong node passed to actual binder")
        elif symbol == "hal_service":
            require(requested == bound == self.identity and
                    self.get(self.sym["fixture_outcome"]) == 8, "unbound service entered")

    def before_service(self):
        m, s = self.m, self.sym
        reason, before, retained, data, bss = self.snapshot
        require(self.pc() == s["fixture_start"] & ~1 and self.init_calls == BOOT and self.runtime_ready and
                len(self.writers) == 2 and all((self.entry & ~1) <= pc < (s["Default_Handler"] & ~1)
                                               for pc in self.writers), "startup or main incomplete")
        require(m.reg_read(UC_ARM_REG_PRIMASK) == 0 and self.get(0xe000ed08) == FLASH and
                self.enabled == {39, self.rx["irq_number"], self.tx["irq_number"]}, "invalid vector/IRQ setup")
        require(not self.get(UART+8) & 0xc0 and not self.get(self.stream(self.rx)) & 1 and
                not self.get(self.stream(self.tx)) & 1 and not self.get(MDMA+0x4c) & 1 and
                not self.get(OSPI) & 4, "DMA armed before service handoff")
        require(self.get(RCC+0xd4) & 0x204001 == 0x204001 and not self.get(RCC+0x4c) & 0x30 and
                self.get(OSPIM+4) == 0x03010101, "wrong OSPI clocks or routing")
        for pin, af in SPEC["pads"].items():
            port, bit = 0x58020000+(ord(pin[1])-65)*1024, int(pin[2:])
            require(self.get(port) >> (2*bit) & 3 == 2 and
                    self.get(port+32+4*(bit//8)) >> (4*(bit % 8)) & 15 == af, "wrong function " + pin)
        current = h723_clock.snapshot(self.get)
        require(not self.boots or self.registers == current, "clock state changed after reset")
        self.registers = current
        self.clocks = h723_clock.verify(self.registers)
        require(retained == self.retained() and not any(self.words()) and not self.get(s["lab_status"]) and
                not any(m.mem_read(s["lab_args"], 36)), "boot changed pools or reused handshake")
        self.boots.append(dict(reason=reason, init=self.init_calls, sram_sha256=before, retained=retained,
                               old_data_sha256=digest(data), old_bss_sha256=digest(bss),
                               data_sha256=digest(self.initializers), copy_words=len(data)//4, zero_words=len(bss)//4,
                               writers=sorted(self.writers), msp=self.vectors[0], pc=self.entry,
                               main_lr=self.main_lr, activation_pc=self.pc(), vtor=self.get(0xe000ed08), enabled=sorted(self.enabled)))

    def run(self, start, stop, limit=3000000):
        if self.booting:
            self.starts += 1
            require(self.starts == 1 and start == self.entry, "restart during boot")
        super().run(start, stop, limit)

    def initialize(self, reason):
        m, s = self.m, self.sym
        before = [digest(m.mem_read(a, n)) for a, n in RAM]
        retained = self.retained()
        data, bss = self.section(".data"), self.section(".bss")
        # Model system reset by restoring only the CPU context and the MMIO
        # backing. In particular, keep the same dirty SRAM and all peer state.
        m.context_restore(self.reset_context)
        for at, raw in self.mmio:
            m.mem_write(at, raw)
        require(before == [digest(m.mem_read(a, n)) for a, n in RAM], "reset changed retained SRAM")
        self.enabled, self.init_calls, self.writers = set(), [], set()
        self.runtime_ready = self.bound = self.cut = False
        self.cursor = self.turns = 0
        self.source, self.copied, self.cleared = s["_sidata"], s["_sdata"], s["_sbss"]
        require(self.vectors == struct.unpack("<179I", m.mem_read(FLASH, 716)), "vector table changed")
        self.initializers = bytes(m.mem_read(s["_sidata"], len(data)))
        require(data != self.initializers and any(bss) and
                self.get(self.stream(self.tx)) == self.get(self.stream(self.rx)) == self.get(MDMA+0x4c) == 0,
                "expected dirty RAM and reset peripheral state")
        observer = m.hook_add(UC_HOOK_MEM_WRITE, self.startup_write, begin=s["_sdata"], end=s["_ebss"]-1)
        reader = m.hook_add(UC_HOOK_MEM_READ, self.startup_read, begin=self.source,
                            end=self.source+len(self.initializers)-1)
        m.reg_write(UC_ARM_REG_SP, self.vectors[0])
        self.snapshot = reason, before, retained, data, bss
        target = s["board_receive"] if self.expected == 8 else SPEC["success"]
        self.booting = True
        try:
            # The single normal execution interval covers Reset_Handler,
            # generated main, its call site and all guest binding decisions.
            self.run(self.entry, target)
        finally:
            self.booting = False
            m.hook_del(reader)
            m.hook_del(observer)
        ok = self.expected == 8
        require(self.starts == 1 and self.pc() == target & ~1 and len(self.boots) == 1 and
                [row["function"] for row in self.visits] == (FLOW if ok else FLOW[:1]) and
                self.get(s["fixture_outcome"]) == self.expected, "unexpected guest branch")
        require(bytes(m.mem_read(s["fixture_input"], 20)) ==
                (b"\xff"*20 if self.roster is None else struct.pack("<5I", *self.roster)), "identity data changed")
        expected = [("requested_node", self.identity, 3), ("bound_node", self.identity, 6)] if ok else []
        require([(a["name"], a["value"], a["calls"]) for a in self.assignments] == expected, "wrong guest stores")
        self.boots[0].update(starts=self.starts, calls=self.visits, stopped_at=self.pc(), stores=self.assignments,
                             input_words=self.roster, outcome=self.get(s["fixture_outcome"]))
        if not ok:
            require(not self.calls and not self.irq_calls and not any(self.words()) and
                    self.get(s["bound_node"]) == self.get(s["requested_node"]) == UNSET and
                    not self.get(self.stream(self.rx)) & 1 and not self.get(self.stream(self.tx)) & 1
                    and not self.get(MDMA+0x4c) & 1 and not self.get(OSPI) & 4 and retained == self.retained(),
                    "rejected identity reached a peripheral or changed pool data")

    def handoff(self):
        # Node.reboot invokes this observer only *after* the guest entered the
        # service. It neither calls a guest function nor sets a return address.
        require(self.expected == 8 and self.pc() == self.sym["board_receive"] & ~1 and
                self.words()[:4] == (0x5349414e, self.identity, 3, 0), "console not listening")
        self.check_setup()
        after = self.retained()
        before = self.boots[0]["retained"]
        require(not any(self.section(".valid")) and all(before[k] == after[k] for k in before if k != ".valid"),
                "binding did not clear validity or changed live data")
        require(self.get(self.stream(self.rx)+4) == self.rx["bytes"] and not self.get(UART+8) & 0x80 and
                not self.get(self.stream(self.tx)) & 1, "unexpected UART startup")
        counters = {k: self.get(self.sym[k]) for k in ("consumed", "rx_turns", "tx_complete")}
        require(not any(counters.values()), "stale UART state")
        self.boots[0].update(node=self.identity, unset_rejected=True, valid_after_sha256=after[".valid"],
                             counters=counters, rx_ndtr=self.get(self.stream(self.rx)+4),
                             tx_ndtr=self.get(self.stream(self.tx)+4))
        self.bound = True
        self.tick(1)


class GuestCluster(live.Decode):
    def stats(self):
        result = super().stats()
        result["hal19"].update(handoff="generated_main_call", node_id_source="simulated_roster")
        return result


def invalid_starts():
    cases = {"missing": (None, 1), "bad_slot": ([4, 0, 1, 2, 3], 2),
             "bad_id": ([0, 0, 1, 2, 4], 3), "duplicate": ([0, 0, 1, 2, 2], 4),
             "wrong_slot": ([0, 1, 0, 2, 3], 5)}
    outcomes = {}
    for key, (roster, expected) in cases.items():
        cpu = Linked(0)
        cpu.roster, cpu.expected = roster, expected
        cpu.initialize("power_on")
        outcomes[key] = dict(expected=expected, observed=cpu.boots[0]["outcome"], boot=cpu.boots[0],
                             io=dict(cpu.calls), irq=dict(cpu.irq_calls), memory=cpu.proof())
    return outcomes


def main():
    live.Console, live.Processor, live.Decode = Linked, xe.Measured, GuestCluster
    check_guard()
    live.check_double()
    cfg = json.loads((live.BASE/"config.json").read_bytes())
    driver = live.load_driver(live.BASE/"peer.so")
    with redirect_stdout(sys.stderr):
        invalid = invalid_starts() if xe.TINY else {}
        arm = live.run(driver, cfg, True)
        reference = live.run(driver, cfg, False)
        negatives = {}
        if xe.TINY:
            for fault in ("denied", "stale", "short"):
                try:
                    live.run(driver, cfg, True, fault)
                except live.Blocked as blocked:
                    negatives[fault] = blocked.args[0]
                else:
                    raise ValueError(f"{fault} reached completion")
    print(json.dumps(dict(arm=arm, c=reference, negatives=negatives, identity_checks=invalid), allow_nan=False))


if __name__ == "__main__":
    main()
