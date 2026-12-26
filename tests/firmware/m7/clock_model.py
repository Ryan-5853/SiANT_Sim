"""CPU-only H723 clock and UART route checks. MMIO contents are synthetic."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
import zlib

sys.path[:0] = ["/", "/fixtures"]
from boot_model import (Board, RCC, PWR, UART, END, DTCM, UC_HOOK_MEM_READ, UC_ARM_REG_LR,
                        UC_ARM_REG_PC, UC_ARM_REG_SP, check_double, make_m7)
from h723_clock import REGISTERS, decode, snapshot, verify

FIELDS = ("cpu_hz", "axi_hz", "sysclk_hz", "ahb_hz", "apb1_hz", "apb2_hz", "apb3_hz",
          "apb4_hz", "uart_hz")


def st_reader(registers):
    """Run the pinned CMSIS and HAL getters in a second CPU with its own memory."""
    path = Path("/fixtures/reader.elf")
    desc = json.loads(path.with_suffix(".json").read_bytes())
    data = path.read_bytes()
    assert sha256(data).hexdigest() == desc["sha256"]
    m = make_m7()
    m.mem_map(DTCM, 131072)
    for address in {address & ~4095 for address in REGISTERS.values()}:
        m.mem_map(address, 4096)
    for key, address in REGISTERS.items():
        m.mem_write(address, struct.pack("<I", registers[key]))
    for section in desc["sections"].values():
        if not section["noload"]:
            start = section["offset"]
            m.mem_write(section["base"], data[start:start + section["bytes"]])
    m.reg_write(UC_ARM_REG_SP, DTCM + 131072)
    m.reg_write(UC_ARM_REG_LR, END | 1)
    m.emu_start(desc["entry"], END, timeout=500000, count=100000)
    assert m.reg_read(UC_ARM_REG_PC) == END
    assert snapshot(lambda a: int.from_bytes(m.mem_read(a, 4), "little")) == registers
    return dict(zip(FIELDS, struct.unpack("<9I", m.mem_read(desc["samples"], 36))))


def exercise(index, reader):
    board = Board(f"node{index}")
    board.boot()
    r = snapshot(board.get)
    source = "PCLK1" if index % 2 else "PLL2_Q"
    brr = {6: 16, 8: 65535}.get(index, 43 if index % 2 else 40)
    rates = verify(r, uart_source=source, brr=brr)
    recipe = board.resource["clock"]
    assert source == recipe["uart_source"]
    for name in ("cpu_hz", "axi_hz", "ahb_hz", "uart_hz", "pll1_in_hz", "pll1_vco_hz"):
        assert rates[name] == recipe[name]
    for name in ("apb1_hz", "apb2_hz", "apb3_hz", "apb4_hz"):
        assert rates[name] == recipe["apb_hz"]
    assert rates["partition"] == board.resource["memory"]["partition"] == f"{index % 4:02b}"
    uart = board.resource["uart"]
    assert uart["brr"] == brr and uart["actual_baud"] == rates["actual_baud"]
    assert board.get(RCC + 0xd8) & 1 and board.get(RCC + 0xdc) & (1 << 30)
    pins = {name: uart[name]["pin"] for name in ("tx", "rx")}
    for pin in pins.values():
        assert board.get(RCC + 0xe0) & (1 << (ord(pin[1]) - ord("A")))
    measured = st_reader(r) if reader else None
    if reader:
        assert measured == {k: rates[k] for k in FIELDS}, (measured, rates)
    for item in board.spec["vectors"]["samples"]:
        assert board.exchange(bytes.fromhex(item["request"])).hex() == item["response"]
    # Cross an RX reload boundary and dispatch the actual IRQ handlers of each
    # stream. Four unique full batches avoid counting replays as executions.
    for seq in range(3, 7):
        request = struct.pack("<2s4BHII", b"SA", 0, 1, 1, index, 16, 1, seq) + bytes(512)
        reply = board.exchange(request + struct.pack("<I", zlib.crc32(request)))
        assert reply[4] == 129 and struct.unpack_from("<I", reply, 20)[0] == 16
    assert board.turns == 1 and board.words()[5:] == (66, 0)
    assert snapshot(board.get) == r
    return dict(node_id=index, image_sha256=board.spec["sha256"], cpu_model=board.m.ctl_get_cpu_model(),
                pins=pins, rx=board.rx["stream"], tx=board.tx["stream"], registers=r,
                frequencies=rates, st_queries_hz=measured)


class Stuck(Board):
    """Clear one selected readback bit once and leave it clear during the firmware wait."""
    def __init__(self, address, bit, skip):
        self.address, self.mask, self.skip = address, 1 << bit, skip
        self.triggered = False
        super().__init__("node0")

    def seed_peripherals(self):
        # Replace the readiness hook so it can be removed before a long timeout.
        self.put(PWR + 4, 1 << 13)
        self.put(PWR + 0x18, 1 << 13)
        self.put(0x52002070, int(self.resource["memory"]["partition"], 2))
        self.put(UART + 0x1c, 3 << 21)
        self.handles = [self.m.hook_add(UC_HOOK_MEM_READ, self.intercept, begin=RCC, end=RCC + 0x10)]
        if not RCC <= self.address <= RCC + 0x10:
            self.handles.append(self.m.hook_add(UC_HOOK_MEM_READ, self.intercept,
                                               begin=self.address, end=self.address))

    def intercept(self, cpu, access, addr, size, value, user):
        if RCC <= addr <= RCC + 0x10:
            self.ready(cpu, access, addr, size, value, user)
        if addr != self.address or not self.get(addr) & self.mask:
            return
        if self.skip:
            self.skip -= 1
            return
        self.put(addr, self.get(addr) & ~self.mask)
        self.triggered = True
        for handle in self.handles:
            cpu.hook_del(handle)


def failures():
    # Failure reason, simulated register, missing bit, number of earlier reads to allow.
    cases = ((3, "PWR_CSR1", 13, 1), (4, "PWR_D3CR", 13, 1),
             (5, "FLASH_ACR", 0, 0), (6, "RCC_CR", 17, 0), (7, "RCC_CR", 27, 0),
             (8, "RCC_CFGR", 3, 0), (10, "USART3_ISR", 22, 0),
             (15, "RCC_D1CFGR", 3, 0), (16, "RCC_D2CFGR", 10, 0),
             (17, "RCC_D3CFGR", 6, 0), (18, "RCC_D2CCIP2R", 0, 0), (19, "USART3_BRR", 3, 0))
    observed = []
    addresses = dict(REGISTERS, USART3_ISR=UART + 0x1c)
    for code, key, bit, skip in cases:
        board = Stuck(addresses[key], bit, skip)
        # The firmware must naturally exhaust its own bounded wait. The CPU
        # still has a five-second wall limit, independent of simulated ticks.
        board.expect_fault(board.entry, code, 0)
        assert board.triggered and board.words()[2] == (2 if code in (10, 19) else 1)
        assert not board.get(board.stream(board.tx)) & 1
        if code != 10:
            assert not board.get(UART)
        observed.append(dict(cleared_bit=bit, register=key, diagnostic=board.words()[3]))
    return observed


def mutation_checks(default, alternate):
    # A HAL image may enable unused outputs and latch zero fractional fields.
    enabled = dict(default, RCC_PLLCFGR=default["RCC_PLLCFGR"] | 0x2e0011)
    assert verify(enabled) == verify(default)
    inactive = dict(alternate, RCC_PLL2DIVR=0, RCC_PLLCKSELR=alternate["RCC_PLLCKSELR"] & ~0x3f000,
                    RCC_CR=alternate["RCC_CR"] & ~0x0c000000)
    assert verify(inactive, uart_source="PCLK1", brr=43)["uart_hz"] == 130000000
    # Active path faults must never be hidden by the expected divisors.
    masks = (("RCC_CR", 18), ("RCC_CR", 17), ("RCC_CR", 25), ("RCC_CR", 26),
             ("RCC_CFGR", 0), ("RCC_CFGR", 3), ("RCC_PLLCFGR", 16), ("RCC_PLLCFGR", 20),
             ("RCC_PLLCFGR", 1), ("RCC_PLLCFGR", 7), ("RCC_PLLCKSELR", 1),
             ("RCC_PLLCKSELR", 4), ("RCC_PLLCKSELR", 12), ("RCC_PLL1DIVR", 0),
             ("RCC_PLL1DIVR", 9), ("RCC_PLL2DIVR", 16), ("RCC_PLL2DIVR", 0),
             ("RCC_D1CFGR", 11), ("RCC_D1CFGR", 3), ("RCC_D1CFGR", 6),
             ("RCC_D2CFGR", 6), ("RCC_D2CFGR", 10), ("RCC_D3CFGR", 6),
             ("RCC_D2CCIP2R", 0), ("RCC_APB1LENR", 18), ("PWR_CR3", 0), ("PWR_D3CR", 14),
             ("PWR_CSR1", 13), ("FLASH_ACR", 0), ("FLASH_ACR", 4), ("FLASH_OPTSR2_CUR", 2),
             ("USART3_CR1", 10), ("USART3_CR1", 15), ("USART3_CR2", 12),
             ("USART3_BRR", 1), ("USART3_PRESC", 1), ("SYST_CSR", 2), ("SYST_RVR", 2),
             ("RCC_PLL1FRACR", 3), ("RCC_PLL2FRACR", 3))
    for name, bit in masks:
        try:
            verify(enabled | {name: enabled[name] ^ (1 << bit)})
        except ValueError:
            continue
        raise AssertionError((name, bit))
    # Decode a valid, deliberately different tree rather than returning constants.
    divided = decode(default | {"RCC_D1CFGR": 0x848, "RCC_D2CFGR": 0x540})
    assert (divided["cpu_hz"], divided["ahb_hz"], divided["apb1_hz"], divided["apb2_hz"]) == (
        260000000, 130000000, 65000000, 32500000)
    return len(masks)


if __name__ == "__main__":
    check_double()
    reader = Path("/fixtures/reader.json")
    rows = [exercise(index, reader.exists()) for index in range(9)]
    for side in ("tx", "rx"):
        assert {x[side] for x in rows} == set(range(8))
    assert len({tuple(x["pins"].values()) for x in rows}) == 9
    rejected = mutation_checks(rows[0]["registers"], rows[1]["registers"])
    decoder = sha256(Path("/fixtures/h723_clock.py").read_bytes()).hexdigest()
    print(json.dumps(dict(scope="synthetic_mmio", hardware_verified=False, deployable=False,
                          decoder_sha256=decoder,
                          reader=json.loads(reader.read_bytes()) if reader.exists() else None,
                          matrix=rows, rejected_snapshots=rejected, faults=failures())))
