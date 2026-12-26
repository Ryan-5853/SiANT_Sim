"""CPU-only regression fixture. Registers below are synthetic readiness flags,
not a timing, electrical or silicon model. There is no device access."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
import zlib

sys.path.insert(0, "/package")
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_MEM_READ, UC_HOOK_CODE, UC_PROT_READ, UC_PROT_EXEC
from unicorn.arm_const import UC_CPU_ARM_CORTEX_M7, UC_ARM_REG_SP, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_PRIMASK

FLASH = 0x08000000
AXI = 0x24000000
DTCM = 0x20000000
DMA = 0x40020000
UART = 0x40004800
PWR = 0x58024800
RCC = 0x58024400
END = FLASH + 0x7fffc


def make_m7():
    # In Unicorn 2.1.4 UC_MODE_MCLASS overrides an explicit M7 with M33
    # at CPU initialization. Select M7 directly, verify after first mapping.
    m = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    m.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M7)
    m.mem_map(FLASH, 524288, UC_PROT_READ | UC_PROT_EXEC)
    if m.ctl_get_cpu_model() != UC_CPU_ARM_CORTEX_M7:
        raise RuntimeError("Expected the Cortex-M7 CPU model")
    return m


def check_double():
    """Detect an accidental single-precision CPU even when a command image uses no F64."""
    from unicorn.arm_const import UC_ARM_REG_S0, UC_ARM_REG_D0
    m = make_m7()
    m.mem_write(FLASH, bytes.fromhex("b7eec00a"))  # vcvt.f64.f32 d0, s0 from the Q8 kernel
    m.reg_write(UC_ARM_REG_S0, 0x3fc00000)  # 1.5f
    m.emu_start(FLASH | 1, FLASH + 4, timeout=500000, count=2)
    if m.reg_read(UC_ARM_REG_PC) != FLASH + 4 or m.reg_read(UC_ARM_REG_D0) != 0x3ff8000000000000:
        raise RuntimeError("Cortex-M7 VCVT.F64.F32 self-check failed")


class Board:
    def __init__(self, name):
        self.name = name
        self.spec = json.loads(Path(f"/fixtures/{name}.json").read_text())
        self.sym = self.spec["symbols"]
        self.diagnostic = self.sym["siant_diagnostic"]
        self.resource = self.spec["resources"]
        self.rx, self.tx = (self.resource["dma"][d] for d in ("rx", "tx"))
        self.m = m = make_m7()
        binary = Path(f"/fixtures/{name}.bin").read_bytes()
        assert sha256(binary).hexdigest() == self.spec["sha256"]
        m.mem_write(FLASH, binary)
        memory = self.resource["memory"]
        for base, size in ((0, memory["itcm_bytes"]), (AXI, memory["pools"]["axi"]["region_bytes"]),
                           (DTCM, 131072), (0x30004000, 16384)):
            m.mem_map(base, size)
            m.mem_write(base, b"\xa5" * size)
        self.cursor = self.turns = self.frames = self.ticks = 0
        self.vectors = struct.unpack_from("<179I", binary)
        self.entry = self.vectors[1]
        m.reg_write(UC_ARM_REG_SP, self.vectors[0])
        self.map_peripherals()
        self.seed_peripherals()
        self.break_at = END
        for label in ("board_receive", "board_send", "board_fatal", "supply_fault"):
            if label in self.sym:
                address = self.sym[label] & ~1
                self.m.hook_add(UC_HOOK_CODE, self.breakpoint, begin=address, end=address)

    def breakpoint(self, cpu, address, _size, _user):
        if address == self.break_at:
            cpu.emu_stop()

    def map_peripherals(self):
        for base in (0x40004000, DMA, 0x52002000, 0x58020000, 0x58024000, 0xe000e000):
            self.m.mem_map(base, 4096)

    def seed_peripherals(self):
        memory = self.resource["memory"]
        self.put(PWR + 4, 1 << 13)
        self.put(PWR + 0x18, 1 << 13)
        self.put(0x52002070, int(memory["partition"], 2))
        self.put(UART + 0x1c, 3 << 21)
        self.m.hook_add(UC_HOOK_MEM_READ, self.ready, begin=RCC, end=RCC + 0x10)

    def get(self, address):
        return int.from_bytes(self.m.mem_read(address, 4), "little")

    def put(self, address, value):
        self.m.mem_write(address, struct.pack("<I", value))

    def ready(self, _cpu, _access, addr, _size, _value, _user):
        current = self.get(addr)
        if addr == RCC:
            self.put(addr, current | ((current & 0x05010000) << 1))
        elif addr == RCC + 0x10:
            self.put(addr, current | ((current & 7) << 3))

    def run(self, start, stop, limit=3000000):
        try:
            self.break_at = stop & ~1
            self.m.emu_start(start | 1, END, timeout=5000000, count=limit)
        except Exception:
            print(self.name, hex(self.pc()), self.words(), file=sys.stderr)
            raise

    def pc(self):
        return self.m.reg_read(UC_ARM_REG_PC)

    def words(self):
        return struct.unpack("<7I", self.m.mem_read(self.diagnostic, 28))

    def boot(self):
        self.run(self.entry, self.sym["board_receive"])
        assert self.pc() == (self.sym["board_receive"] & ~1), (hex(self.pc()), self.words())
        assert self.words()[2:5] == (3, 0, 3 if self.spec["selftest"] else 1), self.words()
        assert bytes(self.m.mem_read(self.diagnostic + 28, 64)).decode() == self.spec["build_id"]
        if self.spec["selftest"]:
            evidence = struct.unpack("<8I", self.m.mem_read(self.diagnostic + 96, 32))
            assert evidence == (0, 36, 8, 8, 3, 1, 0x41100000, 0x41200000), evidence
        self.check_setup()

    @staticmethod
    def stream(channel):
        return DMA + 0x10 + channel["stream"] * 0x18

    def check_setup(self):
        assert self.m.reg_read(UC_ARM_REG_PRIMASK) == 0
        assert self.get(0xe000ed08) == FLASH
        assert self.get(0xe000ed88) & 0xf00000 == 0xf00000
        assert self.get(0xe000e014) + 1 == self.resource["clock"]["cpu_hz"] // 1000
        assert self.get(0xe000e010) == 7
        assert self.get(0xe000ed20) >> 24 == 0xf0
        assert self.m.mem_read(0xe000e400 + 39, 1)[0] == self.resource["uart"]["irq_priority"] << 4
        assert self.get(UART + 12) == self.resource["uart"]["brr"] and self.get(UART) == 13
        assert self.get(RCC + 0x54) & 7 == int(self.resource["clock"]["uart_source"] == "PLL2_Q")
        assert self.get(0x52002000) & 63 == 0x33
        for name, channel in (("rx", self.rx), ("tx", self.tx)):
            stream = self.stream(channel)
            rx = name == "rx"
            assert self.get(DMA + 0x800 + channel["stream"] * 4) == channel["request_id"]
            assert self.get(stream + 8) == UART + (0x24 if rx else 0x28)
            irq = channel["irq_number"]
            assert self.m.mem_read(0xe000e400 + irq, 1)[0] == channel["irq_priority"] << 4
            assert self.get(stream + 12) == channel["address"]
            assert (self.get(stream) & 1) == rx
            if rx:
                assert self.get(stream + 4) == channel["bytes"]
            pin = self.resource["uart"][name]["pin"]
            base, index = 0x58020000 + (ord(pin[1]) - 65) * 1024, int(pin[2:])
            assert (self.get(base) >> (2 * index)) & 3 == 2
            assert (self.get(base + 8) >> (2 * index)) & 3 == 2
            assert (self.get(base + 12) >> (2 * index)) & 3 == 1
            assert (self.get(base + 32 + 4 * (index // 8)) >> (4 * (index % 8))) & 15 == 7
        for name in (".axi_pool", ".dtcm_pool", ".valid", ".dma_rx", ".dma_tx"):
            item = self.spec["sections"][name]
            assert not any(self.m.mem_read(item["base"], item["bytes"])), name

    def irq(self, vector):
        # No NVIC model. Run the real vector's code as a bounded subroutine,
        # retaining its memory side effects, then restore the interrupted CPU.
        saved = self.m.context_save()
        self.m.reg_write(UC_ARM_REG_LR, END | 1)
        self.run(self.vectors[vector], END, 500)
        assert self.pc() == END, (vector, hex(self.pc()))
        self.m.context_restore(saved)

    def tick(self, count):
        before = self.get(self.sym["milliseconds"])
        for _ in range(count):
            self.irq(15)
        self.ticks += count
        assert self.get(self.sym["milliseconds"]) == (before + count) & 0xffffffff

    def dma_irq(self, channel, flags):
        index = channel["stream"]
        status = DMA + 4 * (index // 4)
        value = flags << (0, 6, 16, 22)[index % 4]
        self.put(status, value)
        self.irq(16 + channel["irq_number"])
        assert self.get(status + 8) == value
        self.put(status, 0)

    def feed(self, data):
        # Deliver exactly these bytes into the compiled DMA ring and update
        # NDTR. DMA reload and interrupt timing are driven by this fixture.
        while data:
            n = min(self.rx["bytes"] - self.cursor, len(data))
            self.m.mem_write(self.rx["address"] + self.cursor, data[:n])
            data = data[n:]
            self.cursor = (self.cursor + n) % self.rx["bytes"]
            self.put(self.stream(self.rx) + 4, self.rx["bytes"] - self.cursor)
            if not self.cursor:
                self.dma_irq(self.rx, 32)
                self.turns += 1

    def transmit(self, data):
        self.feed(data)
        self.run(self.pc(), self.sym["board_send"], 300000)
        assert self.pc() == self.sym["board_send"] & ~1, (hex(self.pc()), self.words())
        expected = bytes(self.m.mem_read(self.m.reg_read(UC_ARM_REG_R0), 52))
        self.put(UART + 0x1c, 3 << 21)
        self.run(self.pc(), END, 2500)  # Allow the blocking send loop to start.
        stream = self.stream(self.tx)
        assert self.get(stream) & 1 and self.get(stream + 4) == 52
        assert self.get(UART + 0x20) == 64
        reply = bytes(self.m.mem_read(self.get(stream + 12), 52))
        assert reply == expected and zlib.crc32(reply[:48]) == int.from_bytes(reply[48:], "little")
        return reply

    def exchange(self, data):
        reply = self.transmit(data)
        stream = self.stream(self.tx)
        self.put(stream, self.get(stream) & ~1)
        self.put(stream + 4, 0)
        self.dma_irq(self.tx, 32)
        self.run(self.pc(), self.sym["board_receive"], 250)
        # Even with DMA complete the service must wait for the UART TC flag.
        assert self.pc() != self.sym["board_receive"] & ~1
        self.put(UART + 0x1c, (3 << 21) | 64)
        self.run(self.pc(), self.sym["board_receive"], 5000)
        assert self.pc() == self.sym["board_receive"] & ~1
        self.frames += 1
        return reply

    def packet(self, op, seq, epoch=1):
        node_id = self.spec["vectors"]["node_id"]
        p = struct.pack("<2s4BHII", b"SA", 0, 1, 1, node_id, 1, epoch, seq) + bytes([op]) + bytes(31)
        return p + struct.pack("<I", zlib.crc32(p))

    def exercise(self):
        self.boot()
        report = self.exchange(self.packet(3, 0, 0))
        assert struct.unpack_from("<3I", report, 28) == (0, 0, 0)
        self.feed(b"SA" + bytes([0, 1, 1, 0, 16, 0]))
        self.run(self.pc(), END, 3000)
        self.tick(self.resource["uart"]["timeout_ms"])
        self.run(self.pc(), END, 500)
        assert self.words()[-1] == 1  # Partial-frame timeout before RESET.
        samples = self.spec["vectors"]["samples"]
        for j, sample in enumerate(samples):
            request = bytes.fromhex(sample["request"])
            if j == 1:
                request = request[:-1] + bytes([request[-1] ^ 1]) + request
            assert self.exchange(request).hex() == sample["response"]
        assert self.words()[5:] == (2, 1), self.words()  # RESET cleared the earlier timeout.
        assert bytes(self.m.mem_read(DTCM, 32)) == bytes.fromhex(self.spec["vectors"]["expected_copy_hex"])
        # Repeat the most recent COPY through two independent ring reloads.
        for _ in range(2 * self.rx["bytes"] // 52 + 1):
            assert self.exchange(bytes.fromhex(samples[2]["request"])).hex() == samples[2]["response"]
        assert self.turns >= 2 and self.words()[5] == 2
        reply = self.exchange(self.packet(0x21, 3))
        assert struct.unpack_from("<HHII", reply, 16) == (5, 0, 0, 0x21) and self.words()[5] == 2
        reply = self.exchange(self.packet(1, 4))
        assert reply[4] == 0x81 and self.words()[5] == 3
        reply = self.exchange(self.packet(3, 0, 0))
        assert struct.unpack_from("<3I", reply, 28) == (3, 1, 5)
        assert self.exchange(self.packet(2, 0, 2))[4] == 0x81
        assert self.words()[5:] == (0, 0)
        print(json.dumps(dict(name=self.name, cpu_model=self.m.ctl_get_cpu_model(), sha256=self.spec["sha256"], frames=self.frames,
                              turns=self.turns, ticks=self.ticks, self_test=self.words()[4],
                              scope="synthetic_mmio", hardware_verified=False, deployable=False)))


    def expect_fault(self, start, reason, limit=3000000):
        self.run(start, self.sym["board_fatal"], limit)
        assert self.pc() == self.sym["board_fatal"] & ~1, (hex(self.pc()), reason)
        assert self.m.reg_read(UC_ARM_REG_R0) == reason
        self.run(self.pc(), END, 32)
        assert self.words()[3] == reason, self.words()


def failures():
    checked = []
    board = Board("command")
    board.put(PWR + 4, 0)
    board.run(board.entry, board.sym["supply_fault"], 27000000)
    assert board.pc() == board.sym["supply_fault"] & ~1
    assert bytes(board.m.mem_read(DTCM, 131072)) == b"\xa5" * 131072
    checked.append("supply_before_ram")
    for name, address, value, reason in (("partition", 0x52002070, 1, 1),
                                         ("boost", 0x52002070, 4, 1),
                                         ("cache", 0xe000ed14, 1 << 16, 2),
                                         ("mpu", 0xe000ed94, 1, 2),
                                         ("dma_busy", DMA + 0x10, 1, 9)):
        board = Board("command")
        board.put(address, value)
        board.expect_fault(board.entry, reason)
        checked.append(name)
    board = Board("loop")
    # A CPU model fault injected after the first two loads must prevent UART
    # startup. Corrupt a single operand right at the arithmetic engine entry.
    def corrupt(_cpu, _addr, _size, _user):
        board.put(AXI, 0)
    kernel = board.sym["fw_kernel"] & ~1
    board.m.hook_add(UC_HOOK_CODE, corrupt, begin=kernel, end=kernel)
    board.expect_fault(board.entry, 0x20008)
    assert board.words()[2:5] == (1, 0x20008, 1)
    assert board.get(board.diagnostic + 96) == 8 and not board.get(UART)
    assert not any(board.m.mem_read(AXI, 96))
    checked.append("ram_operand_corruption")
    for name in ("rx_overflow", "uart_error", "rx_error", "tx_error", "tx_timeout"):
        board = Board("loop")
        board.boot()
        if name == "rx_overflow":
            board.feed(bytes(board.rx["bytes"]))
            code = 11
        elif name == "uart_error":
            board.put(UART + 0x1c, 3 << 21 | 8)
            board.irq(16 + 39)
            assert board.get(UART + 0x20) == 8
            code = 0x408
        elif name in ("rx_error", "tx_error"):
            board.dma_irq(board.rx if name == "rx_error" else board.tx, 8)
            code = 0x208 if name == "rx_error" else 0x308
        else:
            board.put(board.sym["milliseconds"], 0xfffffff8)
            board.transmit(board.packet(2, 0))
            board.tick(board.resource["uart"]["timeout_ms"])
            code = 13
        board.expect_fault(board.pc(), code)
        checked.append(name)
    print(json.dumps(dict(failures_checked=checked, scope="synthetic_mmio", hardware_verified=False)))


if __name__ == "__main__":
    check_double()
    for case in ("command", "loop", "remapped"):
        Board(case).exercise()
    failures()
