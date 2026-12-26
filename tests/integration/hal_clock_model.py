"""Boot untouched and runtime-linked HAL images in CPU isolation. MMIO readiness is synthetic."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
from hal_model import Cube, check_double
from boot_model import (AXI, DMA, DTCM, FLASH, RCC, UART, UC_ARM_REG_SP, UC_ARM_REG_PRIMASK,
                        make_m7)
from clock_model import FIELDS, st_reader
from h723_clock import snapshot, verify
from unicorn import UC_HOOK_MEM_WRITE

OSPI, MDMA = 0x52005000, 0x52000040
F = Path("/fixtures")


def forbid(_cpu, _access, address, *_):
    raise AssertionError(f"unexpected external instruction/data write at {address:#x}")


class Controller(Cube):
    def observed_boot(self, flash_acr):
        # RM0468 FLASH_ACR resets to 0x37. Exercise an inherited WRHIGHFREQ=0 separately.
        self.put(0x52002000, flash_acr)
        switch = []

        def select_pll(_cpu, _access, address, size, value, _user):
            if value & 7 == 3 and not switch:
                switch.append(self.get(0x52002000))

        self.m.hook_add(UC_HOOK_MEM_WRITE, select_pll, begin=RCC+16, end=RCC+16)
        self.boot()
        assert len(switch) == 1, (self.name, switch)
        return switch[0]

    def map_peripherals(self):
        super().map_peripherals()
        for page in (0x52000000, OSPI, 0x5200a000, 0x5200b000):
            self.m.mem_map(page, 4096)
        for offset in (0x50, 0x110):
            self.m.hook_add(UC_HOOK_MEM_WRITE, forbid, begin=OSPI+offset, end=OSPI+offset+3)


class Vendor(Controller):
    """No diagnostic struct, command task, or linked SiANT code in unmodified CubeMX images."""
    def __init__(self, name):
        self.name = name
        self.spec = json.loads((F/(name+".json")).read_bytes())
        self.sym = self.spec["symbols"]
        binary = (F/(name+".bin")).read_bytes()
        assert sha256(binary).hexdigest() == self.spec["sha256"]
        self.m = make_m7()
        self.m.mem_write(FLASH, binary)
        self.vectors = struct.unpack_from("<179I", binary)
        assert self.vectors[0] == self.sym["_estack"] == DTCM+131072
        assert self.vectors[1] == self.sym["Reset_Handler"] | 1
        assert self.vectors[15] == self.sym["SysTick_Handler"] | 1
        self.entry = self.vectors[1]
        self.m.reg_write(UC_ARM_REG_SP, self.vectors[0])
        for base, size in ((0, 65536), (AXI, 327680), (DTCM, 131072), (0x30000000, 32768)):
            self.m.mem_map(base, size)
            self.m.mem_write(base, b"\xa5"*size)
        self.hse_ready = True
        self.resource = {"memory": {"partition": "00"}}
        self.map_peripherals()
        self.seed_peripherals()

    def boot(self):
        stop = self.spec["success"]
        self.m.emu_start(self.entry, stop, timeout=5000000, count=3000000)
        assert self.pc() == stop, (self.name, hex(self.pc()), hex(stop))
        assert self.m.reg_read(UC_ARM_REG_PRIMASK) == 0
        assert not self.get(UART+8) & 0xc0  # DMA configured but idle in CubeMX's empty main loop.


def inspect(kind, rx):
    name = kind+f"-rx{rx}"
    ctrl = kind in ("ospi", "bind")
    raw = kind in ("boards", "ospi")
    cls = Vendor if raw else Controller
    board = cls(name)
    transition = board.observed_boot(0x37)
    registers = snapshot(board.get)
    try:
        clocks = verify(registers)
    except ValueError:
        print(name, registers, file=sys.stderr)
        raise
    # HAL reduces 7 wait states to 3 only AFTER switching SYSCLK. WRHIGHFREQ must already be set.
    assert transition & 63 == 0x37, (name, hex(transition))
    inherited = cls(name)
    earlier = inherited.observed_boot(0x07)
    second = snapshot(inherited.get)
    if raw:
        # CubeMX programs LATENCY only. Do not credit an arbitrary bootloader handoff.
        assert earlier & 63 == 0x07 and second["FLASH_ACR"] & 63 == 0x03
        try:
            verify(second)
        except ValueError as exc:
            assert str(exc).endswith("FLASH_ACR"), exc
        else:
            raise AssertionError("accepted invalid flash signal delay")
        assert {**second, "FLASH_ACR": second["FLASH_ACR"] | 0x30} == registers
    else:
        assert earlier & 63 == 0x37 and second == registers
        assert verify(second) == clocks
    assert clocks["partition"] == "00" and clocks["actual_baud"] == 3000000
    assert board.get(board.sym["SystemCoreClock"]) == clocks["cpu_hz"]
    observed = st_reader(registers)
    assert observed == {k: clocks[k] for k in FIELDS}, (observed, clocks)
    assert board.get(board.sym["uwTick"]) == 0
    board.irq(15)
    assert board.get(board.sym["uwTick"]) == 1
    for stream, request in ((rx, 45), (1, 46)):
        assert board.get(DMA+0x800+stream*4) & 0x7f == request
        assert board.get(DMA+0x10+stream*24) & 1 == int(stream == rx and not raw)
    for pin in (8, 9):
        assert (board.get(0x58020c00) >> (pin*2)) & 3 == 2
        assert (board.get(0x58020c24) >> ((pin-8)*4)) & 15 == 7
    peripheral = None
    if ctrl:
        words = {k: board.get(a) for k, a in (("RCC_D1CCIPR", RCC+0x4c), ("RCC_AHB3ENR", RCC+0xd4),
                                               ("OCTOSPI1_DCR2", OSPI+12), ("MDMA_C0TBR", MDMA+0x28))}
        assert not words["RCC_D1CCIPR"] & 0x30 and words["RCC_AHB3ENR"] & 0x204001 == 0x204001
        assert words["MDMA_C0TBR"] & 63 == 22 and board.get(OSPI) & 1
        divisor = (words["OCTOSPI1_DCR2"] & 255)+1
        assert divisor == 4 and clocks["ahb_hz"] == 65000000*divisor
        peripheral = dict(registers=words, kernel="D1HCLK", divisor=divisor,
                          nominal_hz=clocks["ahb_hz"]//divisor, mdma_request=22)
    return dict(name=name, bin_sha256=board.spec["sha256"], cpu_model=board.m.ctl_get_cpu_model(),
                endpoint="main_loop" if raw else "board_receive", registers=registers,
                flash_acr_at_switch=transition, inherited_test=dict(initial=0x07, at_switch=earlier,
                    after=second["FLASH_ACR"], timing_valid=not raw),
                nominal=clocks, st_readback=observed, systick_irq_increment=1, octospi=peripheral)


check_double()
results = [inspect(group, stream) for group in ("boards", "commands", "ram", "ospi", "bind") for stream in (0, 2)]
assert all(x["nominal"] == results[0]["nominal"] for x in results)
print(json.dumps(results))
