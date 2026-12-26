"""Collect runtime register states from freshly reconstructed H723 images under bwrap."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
from boot_model import Board, make_m7, check_double, UART, RCC, DMA, DTCM, AXI, FLASH, END
from hal_model import Cube
from unicorn import UC_HOOK_MEM_WRITE
from unicorn.arm_const import (UC_ARM_REG_BASEPRI, UC_ARM_REG_FAULTMASK, UC_ARM_REG_PRIMASK,
                               UC_ARM_REG_SP, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_LR)

FILES = Path("/fixtures")
GPIO = 0x58020000
ISER = 0xe000e100


def deny(_cpu, _access, address, *_):
    raise AssertionError(f"unexpected external OSPI access at {address:#x}")


class Hal(Cube):
    def map_peripherals(self):
        super().map_peripherals()
        for page in (0x52000000, 0x52005000, 0x5200a000, 0x5200b000):
            self.m.mem_map(page, 4096)
        for offset in (0x50, 0x110):
            start = 0x52005000 + offset
            self.m.hook_add(UC_HOOK_MEM_WRITE, deny, begin=start, end=start + 3)

    def seed_peripherals(self):
        super().seed_peripherals()
        self.put(0x52002000, 0x37)


class Vendor(Hal):
    """A vendor image reaches its empty main loop without the command ABI."""
    def __init__(self, name):
        self.name = name
        self.spec = json.loads((FILES / (name + ".json")).read_bytes())
        self.sym = self.spec["symbols"]
        binary = (FILES / (name + ".bin")).read_bytes()
        assert sha256(binary).hexdigest() == self.spec["sha256"]
        self.m = make_m7()
        self.m.mem_write(FLASH, binary)
        self.vectors = struct.unpack_from("<179I", binary)
        self.m.reg_write(UC_ARM_REG_SP, self.vectors[0])
        for base, size in ((0, 65536), (AXI, 327680), (DTCM, 131072), (0x30000000, 32768)):
            self.m.mem_map(base, size)
            self.m.mem_write(base, b"\xa5" * size)
        self.resource = {"memory": {"partition": "00"}}
        self.hse_ready = True
        self.map_peripherals()
        self.seed_peripherals()

    def boot(self):
        self.m.emu_start(self.vectors[1], self.spec["success"], timeout=5000000, count=3000000)
        assert self.pc() == self.spec["success"]


def words(board, base, keys):
    return {key: board.get(base + 4*i) for i, key in enumerate(keys.split())}


class Trace:
    """Observe enable/disable writes rather than treating ISER as normal writable RAM."""
    def __init__(self, board):
        self.board = board
        self.writes = []
        self.states = {}
        for address in (ISER, ISER + 0x80):
            board.m.hook_add(UC_HOOK_MEM_WRITE, self.control, begin=address, end=address + 31)

    def control(self, _cpu, _access, addr, size, value, _user):
        assert size == 4 and not addr % 4
        self.writes.append(dict(address=addr, mask=value & 0xffffffff))

    def capture(self, stage):
        b = self.board
        ports = {}
        for index, letter in enumerate("ABCDEFG" if isinstance(b, Hal) else "ABCD"):
            base = GPIO + 1024*index
            ports[letter] = words(b, base, "MODER OTYPER OSPEEDR PUPDR")
            ports[letter].update(words(b, base + 32, "AFRL AFRH"))
        channels = {}
        for index in range(16):
            base = DMA + 0x400*(index//8) + 16 + 24*(index % 8)
            stream = words(b, base, "CR NDTR PAR M0AR M1AR FCR")
            stream["MUX"] = b.get(DMA + 0x800 + 4*index)
            channels[str(index)] = stream
        self.states[stage] = dict(
            gpio=ports, dma=channels,
            rcc={name: b.get(RCC + offset) for name, offset in (
                ("AHB1ENR", 0xd8), ("AHB2ENR", 0xdc), ("AHB4ENR", 0xe0), ("APB1LENR", 0xe8))},
            uart=dict(words(b, UART, "CR1 CR2 CR3 BRR"), PRESC=b.get(UART + 0x2c)),
            irq=dict(writes=list(self.writes), vtor=b.get(0xe000ed08), grouping=b.get(0xe000ed0c) >> 8 & 7,
                     primask=b.m.reg_read(UC_ARM_REG_PRIMASK), basepri=b.m.reg_read(UC_ARM_REG_BASEPRI),
                     faultmask=b.m.reg_read(UC_ARM_REG_FAULTMASK),
                     priority={str(i): b.m.mem_read(0xe000e400+i, 1)[0] for i in (11, 12, 13, 39)}))


class RuntimeTrace:
    def transmit(self, data):
        response = super().transmit(data)
        self.trace.capture("transmitting")
        return response

    def dma_irq(self, channel, flags):
        super().dma_irq(channel, flags)
        if channel is self.tx:
            self.trace.capture("dma_complete")


class HalCommand(RuntimeTrace, Hal):
    pass


class NativeCommand(RuntimeTrace, Board):
    pass


def observe(kind, rx):
    name = kind + "-rx" + str(rx)
    vendor = kind in ("boards", "ospi")
    cls = Vendor if vendor else NativeCommand if kind.startswith("native") else HalCommand
    board = cls(name)
    board.trace = Trace(board)
    board.boot()
    board.trace.capture("boot")
    if not vendor:
        sample = board.spec["vectors"]["samples"][0]
        assert board.exchange(bytes.fromhex(sample["request"])).hex() == sample["response"]
        board.trace.capture("uart_complete")
    handlers = {k: v for k, v in board.sym.items() if k in
                ("Default_Handler", "USART3_IRQHandler", "DMA1_Stream0_IRQHandler",
                 "DMA1_Stream1_IRQHandler", "DMA1_Stream2_IRQHandler")}
    return dict(name=name, kind=kind, rx=rx, sha256=board.spec["sha256"], cpu=board.m.ctl_get_cpu_model(),
                states=board.trace.states, handlers=handlers,
                vectors={str(i): board.vectors[i+16] for i in (11, 12, 13, 39)})


def arm_tx(b):
    # Start a real HAL transfer as a bounded subroutine on the same model.
    # Only CPU context is restored. Peripheral and driver ownership stay live.
    saved = b.m.context_save()
    for reg, value in ((UC_ARM_REG_R0, b.sym["huart3"]), (UC_ARM_REG_R1, b.tx["address"]),
                       (UC_ARM_REG_R2, 17), (UC_ARM_REG_LR, END | 1)):
        b.m.reg_write(reg, value)
    b.put(UART + 0x1c, 3 << 21)
    b.run(b.sym["HAL_UART_Transmit_DMA"], END, 30000)
    assert b.pc() == END and b.m.reg_read(UC_ARM_REG_R0) == 0
    b.m.context_restore(saved)
    assert b.get(b.stream(b.tx)) & 1 and b.get(b.stream(b.tx) + 4) == 17


def perturb(b, mode, layout):
    tx = b.stream(b.tx)
    uart, dma = b.sym["huart3"], b.sym["hdma_usart3_tx"]

    def field(handle, key, expected, value):
        desc = layout[key]
        address = handle + desc["offset"]
        n = desc["size"]
        assert int.from_bytes(b.m.mem_read(address, n), "little") == expected
        b.m.mem_write(address, value.to_bytes(n, "little"))

    if mode in ("active", "awaiting_tc"):
        arm_tx(b)
        if mode == "awaiting_tc":
            b.put(tx, b.get(tx) & ~1)
            b.put(tx + 4, 0)
            b.dma_irq(b.tx, 32)
            assert b.get(UART) & 64
    elif mode == "en":
        b.put(tx + 4, 17)
        b.put(tx, b.get(tx) | 1)
    elif mode == "tcie":
        assert not b.get(UART) & 64
        b.put(UART, b.get(UART) | 64)
    elif mode == "dmat":
        assert not b.get(UART + 8) & 128
        b.put(UART + 8, b.get(UART + 8) | 128)
    elif mode == "gstate":
        field(uart, "gState", layout["uart_ready"], layout["uart_busy"])
    elif mode == "dma_state":
        field(dma, "State", layout["dma_ready"], layout["dma_busy"])
    elif mode == "dma_lock":
        field(dma, "Lock", layout["unlocked"], layout["locked"])
    elif mode == "instance":
        field(dma, "Instance", tx, b.stream(b.rx))
    elif mode == "null_tx":
        field(uart, "hdmatx", dma, 0)
    else:
        raise ValueError(mode)


def busy(name, mode, layout):
    b = Hal(name)
    b.boot()
    reset, fill, copy = b.spec["vectors"]["samples"]
    for case in (reset, fill):
        assert b.exchange(bytes.fromhex(case["request"])).hex() == case["response"]
    at, size, tx = b.tx["address"], b.tx["bytes"], b.stream(b.tx)
    marker = b"\x39" * size
    b.m.mem_write(at, marker)
    perturb(b, mode, layout)

    def capture():
        handles = {}
        for name in ("hdmatx", "gState", "Instance", "State", "Lock"):
            base = b.sym["huart3" if name in ("hdmatx", "gState") else "hdma_usart3_tx"]
            desc = layout[name]
            data = b.m.mem_read(base + desc["offset"], desc["size"])
            handles[name] = int.from_bytes(data, "little")
        return dict(source=bytes(b.m.mem_read(at, size)).hex(), handles=handles,
                    stream=words(b, tx, "CR NDTR PAR M0AR M1AR FCR"),
                    uart=words(b, UART, "CR1 CR2 CR3 BRR"))

    before = capture()
    assert before["source"] == marker.hex()
    writes = []

    def watch(_cpu, _access, address, width, value, _user):
        writes.append(dict(pc=b.pc(), address=address, bytes=width, value=value, enabled=b.get(tx) & 1))

    b.m.hook_add(UC_HOOK_MEM_WRITE, watch, begin=at, end=at + size - 1)
    b.m.hook_add(UC_HOOK_MEM_WRITE, watch, begin=tx, end=tx + 23)
    b.feed(bytes.fromhex(copy["request"]))
    b.run(b.pc(), END, 200000)
    return dict(mode=mode, before=before, after=capture(), write_count=len(writes),
                first_write=writes[0] if writes else None, diagnostic=b.words(),
                masked=b.m.reg_read(UC_ARM_REG_PRIMASK), dtcm32=bytes(b.m.mem_read(DTCM, 32)).hex())


if __name__ == "__main__":
    check_double()
    groups = ["native", "native-ram"]
    layout = None
    if (FILES / "layout.json").exists():
        layout = json.loads((FILES / "layout.json").read_bytes())
        groups.extend(["boards", "commands", "ram", "ospi"])
    images = [observe(kind, rx) for kind in groups for rx in (0, 2)]
    for row in images:
        if row["kind"] in ("commands", "ram"):
            row["injections"] = [busy(row["name"], mode, layout) for mode in (
                "active", "awaiting_tc", "en", "tcie", "dmat", "gstate", "dma_state", "dma_lock",
                "instance", "null_tx")]
    print(json.dumps(dict(images=images, hal_layout=layout, scope="synthetic_mmio", hardware_verified=False,
                          deployable=False, external_access=False)))
