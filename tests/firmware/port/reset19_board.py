"""One persistent M7. A reset restores model CPU/MMIO state, never SRAM or the C peer."""
from collections import Counter
from hashlib import sha256
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
from boot_model import (make_m7, FLASH, END, DTCM, AXI, RCC, UART, UC_PROT_READ, UC_PROT_EXEC,
                        UC_HOOK_MEM_READ, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP,
                        UC_ARM_REG_PRIMASK, UC_ARM_REG_R0)
from hal19_model import (Generated, Combined, Linear, WINDOWS, OSPI, OSPIM, INIT, h723_clock,
                         UC_HOOK_CODE, UC_HOOK_MEM_WRITE, MDMA, INVALIDATE, CLEAN, BOTH, Model,
                         SPEC, IMAGE, require)

CODE = FLASH + 524288
BOOT = ["Reset_Handler", *INIT[:2], "__libc_init_array", "_init", "main", "HAL_Init",
        "SystemClock_Config", *INIT[3:]]
CALLS = ("HAL_UART_Receive_DMA", "HAL_UART_Transmit_DMA", "HAL_OSPI_Command", "HAL_MDMA_Start_IT",
         "HAL_OSPI_Receive_DMA", "HAL_OSPI_Transmit_DMA", "HAL_MDMA_IRQHandler", "HAL_OSPI_IRQHandler",
         "board_send", "fw_kernel", "fw_ospi_bind", "lab_decide")
RAM = ((0, 65536), (DTCM, 131072), (AXI, 327680), (0x30004000, 16384))


def digest(data):
    return sha256(data).hexdigest()


class StopDuringTransfer(Exception):
    """A deliberate reset boundary. No UART response is synthesized."""


class Board(Generated):
    def __init__(self):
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
        m.mem_map(CODE, 524288, UC_PROT_READ | UC_PROT_EXEC)
        for base, size in RAM:
            m.mem_map(base, size)
            m.mem_write(base, b"\x6b"*size)
        self.seed_peripherals()
        self.put(0x52002000, 0x37)
        for load in SPEC["loads"]:
            p = load["offset"]
            payload = IMAGE[p:p+load["bytes"]]
            require(digest(payload) == load["sha256"] and
                    (load["lma"] >= CODE or (load["lma"] == FLASH and len(payload) == 716)), "wrong CPU load")
            m.mem_write(load["lma"], payload)
        self.vectors = struct.unpack("<179I", m.mem_read(FLASH, 716))
        self.entry = self.vectors[1]
        require(self.entry == self.sym["Reset_Handler"] >= CODE and self.vectors[0] == DTCM+131072,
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

    def section(self, key):
        s = SPEC["sections"][key]
        return bytes(self.m.mem_read(s["base"], s["bytes"]))

    def retained(self):
        return {name: digest(self.section(name)) for name in
                (".axi_pool", ".dtcm_pool", ".valid", ".dma_rx", ".dma_tx")}

    def called(self, m, addr, size, name):
        if name in CALLS:
            self.calls[name] += 1
            if name == "lab_decide":
                require(self.get(self.sym["lab_status"]) == 3, "grant was not fail-closed by default")
            require(self.init_calls == BOOT, "service called before HAL initialization " + name)
            return
        self.init_calls.append(name)
        require(self.init_calls == BOOT[:len(self.init_calls)], "wrong initialization order " + name)
        if name == "Reset_Handler":
            require(m.reg_read(UC_ARM_REG_SP) == self.vectors[0], "wrong initial SP")
        if name == "__libc_init_array":
            require(self.source == self.sym["_sidata"] + len(self.initializers) and
                    self.copied == self.sym["_edata"] and self.cleared == self.sym["_ebss"] and
                    self.section(".data") == self.initializers and not any(self.section(".bss")),
                    "invalid .data or .bss before C initialization")
            self.runtime_ready = True

    def startup_read(self, m, access, at, size, value, _):
        require(size == 4 and at == self.source and m.reg_read(UC_ARM_REG_PC) == self.sym["CopyDataInit"],
                "wrong startup source")
        self.source += 4

    def startup_write(self, m, access, at, size, value, _):
        if self.runtime_ready:
            return
        require(size == 4 and at % 4 == 0, "unexpected startup write width")
        if at < self.sym["_edata"]:
            index = at-self.sym["_sdata"]
            require(m.reg_read(UC_ARM_REG_PC) == self.sym["CopyDataInit"] + 2 and
                    self.source == self.sym["_sidata"] + index + 4 and
                    at == self.copied and self.cleared == self.sym["_sbss"] and
                    value == struct.unpack_from("<I", self.initializers, index)[0], "wrong startup copy")
            self.copied += 4
        else:
            require(m.reg_read(UC_ARM_REG_PC) == self.sym["FillZerobss"] and
                    at == self.cleared and self.copied == self.sym["_edata"] and value == 0,
                    "wrong startup zero fill")
            self.cleared += 4
        self.writers.add(m.reg_read(UC_ARM_REG_PC))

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
        try:
            self.run(self.entry, SPEC["success"])
        finally:
            m.hook_del(reader)
            m.hook_del(observer)
        require(self.pc() == SPEC["success"] and self.init_calls == BOOT and self.runtime_ready and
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
                               idle_pc=self.pc(), vtor=self.get(0xe000ed08), enabled=sorted(self.enabled)))

    def handoff(self):
        # Explicit model call only after the untouched vendor main has reached
        # its successful infinite loop. Preserve its actual SP and live handles.
        sp = self.m.reg_read(UC_ARM_REG_SP)
        before = self.retained()
        self.m.reg_write(UC_ARM_REG_LR, END | 1)
        self.run(self.sym["hal_prepare"], END)
        require(self.pc() == END and self.m.reg_read(UC_ARM_REG_R0) == 0 and self.m.reg_read(UC_ARM_REG_SP) == sp,
                "test handoff failed")
        after = self.retained()
        require(not any(self.section(".valid")) and all(before[k] == after[k] for k in before if k != ".valid"),
                "stale validity or pool data modified by bind")
        self.start()
        require(self.get(self.stream(self.rx)+4) == self.rx["bytes"] and not self.get(UART+8) & 0x80 and
                not self.get(self.stream(self.tx)) & 1 and self.retained() == after,
                "old DMA request at service startup")
        counters = {name: self.get(self.sym[name]) for name in ("consumed", "rx_turns", "tx_complete")}
        require(not any(counters.values()), "stale UART counters")
        self.boots[-1].update(handoff_sp=sp, valid_after_sha256=after[".valid"], counters=counters,
                              rx_ndtr=self.get(self.stream(self.rx)+4), tx_ndtr=self.get(self.stream(self.tx)+4))
        self.bound = True

    def exchange(self, data):
        if self.cut:
            self.feed(data)
            self.run(self.pc(), END, 300000)
            require(self.pc() == self.sym["lab_clock"] & ~1, "missed in-flight reset")
            raise StopDuringTransfer
        return super().exchange(data)


class Node(Combined):
    """Reuse the HAL19 transport model with a real reset path and revocable test grants."""
    def __init__(self, instance, node, windows, segment, peer):
        require((instance, node, windows, segment) == (1, 0, 8, 4096), "unexpected topology")
        self.serial = board = Board()
        self.m, self.sym = board.m, board.sym
        self.ospi, self.dma, self.channel, self.req_id = OSPI, MDMA+0x40, 0, 22
        self.peer, self.node, self.segment = peer, node, segment
        self.windows = dict.fromkeys(WINDOWS)
        self.trace, self.transfers, self.cache, self.instructions = [], [], [], []
        self.lanes = self.isolated = False
        self.mode, self.active, self.fault_segment = "dma_first", None, None
        self.authorization = None
        for addr in (self.dma+4, self.dma+12, OSPI, OSPI+0x24, INVALIDATE, CLEAN, BOTH):
            self.m.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=addr, end=addr)
        self.m.hook_add(UC_HOOK_MEM_WRITE | UC_HOOK_MEM_READ, self.command, begin=OSPI+0x50, end=OSPI+0x53)
        self.m.hook_add(UC_HOOK_MEM_WRITE, self.command, begin=OSPI+0x110, end=OSPI+0x113)
        for name, callback in (("lab_clock", self.clock), ("lab_isolate", self.isolate)):
            pc = self.sym[name] & ~1
            self.m.hook_add(UC_HOOK_CODE, callback, begin=pc, end=pc)
        self.reboot("power_on")

    def reboot(self, reason):
        # Remove the model authorization independently of the peer lease.
        # Hardware reset cancels only the model-side peripheral transaction.
        if self.authorization is not None:
            self.m.hook_del(self.authorization)
            self.authorization = None
        self.active, self.fault_segment = None, None
        self.serial.initialize(reason)
        self.serial.handoff()
        binding = Linear.readback(self)
        require(len(self.serial.boots) == 1 or self.bound == binding, "OSPI binding changed after reset")
        self.bound = binding
        self.status = 0
        require(not any(self.state()) and not self.isolated, "stale firmware state after reset")

    def authorize(self):
        require(self.serial.bound and self.authorization is None and not self.peer.lease, "invalid test grant")
        pc = self.sym["lab_decide"] & ~1
        self.authorization = self.m.hook_add(UC_HOOK_CODE, self.ticket, begin=pc, end=pc)

    def command(self, *args):
        require(self.authorization is not None, "bus access without model permission")
        super().command(*args)

    def submit(self, cr):
        Model.submit(self, cr)
        read, local, address, size = self.transfers[-1]
        key = self.peer.lease
        require(key and key[6] == read and key[2]*65536 == address and key[4] == size and
                local == self.peer.pending[0][1] and len(self.instructions) == len(self.trace)+1,
                "wrong model transfer")
        self.trace.append(dict(epoch=key[0], seq=key[1], read=bool(read), local=local, address=address,
                               requested=size, moved=0, ir=self.instructions[-1], request=self.get(self.dma+40) & 63))

    def clock(self, *args):
        if self.serial.cut and self.active:
            self.m.emu_stop()
            return
        super().clock(*args)
