"""Bridge the CPU-only HAL fixture to the actual native board.c UART code.
The harness calls IRQ handlers through ELF symbols. It never boots vectors."""
import struct
import zlib

from boot_model import Board, DMA, UART, RCC, END
from unicorn import UcError, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_PRIMASK


class Console(Board):
    def __init__(self, cpu, settings):
        self.m = cpu.m
        self.sym = cpu.sym
        self.name = f"compute-{cpu.node}"
        self.spec = {"vectors": {"node_id": cpu.node}}
        self.resource = settings["resource"]
        self.digest = settings["resource_sha256"]
        self.diagnostic = self.sym["siant_diagnostic"]
        self.rx, self.tx = (self.resource["dma"][d] for d in ("rx", "tx"))
        self.vectors = {15: self.sym["SysTick_Handler"], 16 + 39: self.sym["USART3_IRQHandler"]}
        for key in ("rx", "tx"):
            channel = self.resource["dma"][key]
            self.vectors[16 + channel["irq_number"]] = self.sym[settings["handlers"][key]]
        self.cursor = self.turns = self.frames = self.ticks = self.received = 0
        for base in (0x40004000, DMA, 0x52002000, 0x58020000, 0x58024000):
            self.m.mem_map(base, 4096)
        self.seed_peripherals()
        self.break_at = END
        for name in ("board_receive", "board_send", "board_fatal"):
            pc = self.sym[name] & ~1
            self.m.hook_add(UC_HOOK_CODE, self.breakpoint, begin=pc, end=pc)

    def start(self):
        self.run(self.sym["lab_service"], self.sym["board_receive"], 5000)
        assert self.pc() == self.sym["board_receive"] & ~1
        assert self.words()[1:4] == (self.spec["vectors"]["node_id"], 3, 0)
        assert self.m.reg_read(UC_ARM_REG_PRIMASK) == 0
        assert self.get(0xe000e014) + 1 == self.resource["clock"]["cpu_hz"] // 1000
        assert self.get(0xe000e010) == 7 and self.get(RCC + 0x54) & 7 == 1
        assert self.get(UART + 12) == self.resource["uart"]["brr"] and self.get(UART) == 13
        for channel in (self.rx, self.tx):
            stream = self.stream(channel)
            assert self.get(DMA + 0x800 + channel["stream"] * 4) == channel["request_id"]
            assert self.get(stream + 12) == channel["address"]
            assert self.get(stream + 8) == UART + (0x24 if channel is self.rx else 0x28)
            assert self.get(stream) & 1 == int(channel is self.rx)
        assert self.get(self.stream(self.rx) + 4) == self.rx["bytes"]

    def run(self, start, stop, limit=3000000):
        # The command image uses a small bound for one batch. Full compute
        # batches retain the CPU watchdog but have no fixed instruction cost.
        self.break_at = stop & ~1
        count = 0 if stop == self.sym["board_send"] else limit
        try:
            self.m.emu_start(start | 1, END, timeout=5000000, count=count)
        except UcError as exc:
            raise ValueError(f"CPU error at 0x{self.pc():08x}: {exc}") from exc

    def feed(self, data):
        self.received += len(data)
        super().feed(data)

    def exchange(self, data):
        response = super().exchange(data)
        assert self.turns * self.rx["bytes"] + self.cursor == self.received
        return response


def fault_checks(model):
    link = model().serial
    report = link.packet(3, 0, 0)
    expected = link.exchange(report)
    assert struct.unpack_from("<II", expected, 40) == (262144, 98304)
    # Leave a fragment in the actual RX stream, advance SysTick across wrap
    # and require a fresh REPORT to survive resynchronization.
    link.put(link.sym["milliseconds"], 0xfffffff9)
    link.feed(report[:8])
    link.run(link.pc(), END, 16000)
    link.tick(20)
    link.run(link.pc(), END, 12000)
    assert link.words()[6] == 1
    link.feed(report[:7])
    link.run(link.pc(), END, 14000)
    assert link.exchange(report[7:]) == expected
    bad = bytearray(report)
    bad[-1] ^= 0x40
    assert link.exchange(bytes(bad) + report) == expected
    assert link.words()[6] == 2
    assert link.exchange(link.packet(2, 0))[4] == 0x81
    raw = struct.pack("<2s4BHII", b"SA", 0, 1, 1, 0, 16, 1, 1) + bytes(16 * 32)
    raw += struct.pack("<I", zlib.crc32(raw))
    assert len(raw) == 532
    reply = link.exchange(raw)
    assert struct.unpack_from("<HHI", reply, 16) == (0, 65535, 16)
    for _ in range(4):
        assert link.exchange(raw) == reply
    assert link.turns and link.words()[5] == 16
    failures = ["partial_timeout", "split_report", "crc_then_report", "max_frame_duplicate"]
    for fault in ("overflow", "uart", "rx_dma", "tx_dma", "tx_timeout"):
        link = model().serial
        if fault == "overflow":
            link.feed(bytes(link.rx["bytes"]))
            reason = 11
        elif fault == "uart":
            link.put(UART + 0x1c, (3 << 21) | 8)
            link.irq(16 + 39)
            reason = 0x408
        elif fault == "rx_dma":
            link.dma_irq(link.rx, 8)
            reason = 0x208
        elif fault == "tx_dma":
            link.transmit(report)
            link.dma_irq(link.tx, 8)
            reason = 0x308
        else:
            link.transmit(report)
            link.tick(20)
            reason = 13
        link.expect_fault(link.pc(), reason)
        failures.append(fault)
    return failures
