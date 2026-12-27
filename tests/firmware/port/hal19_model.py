"""Isolated M7 fixture. Run vendor initialization by symbol, then a separate test-only service."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
from boot_model import make_m7, check_double, FLASH, END, RCC, UART, DTCM, AXI, UC_HOOK_MEM_READ
from hal_model import Cube
import h723_clock
from model import (Model, SPEC, IMAGE, MDMA, INVALIDATE, CLEAN, BOTH, UC_ARM_REG_SP, UC_ARM_REG_LR,
                   UC_HOOK_MEM_WRITE, UC_HOOK_CODE)
from linear19_model import Linear, WINDOWS
from arm_cluster import ArmCluster
from fw_replay import Cluster, load_driver, replay, require

BASE = Path("/fixtures")
OSPI, OSPIM = 0x52005000, 0x5200b400
P = 64
INIT = ["ExitRun0Mode", "SystemInit", "main", "HAL_OSPI_Init", "HAL_OSPI_MspInit", "HAL_MDMA_Init",
        "HAL_UART_Init", "HAL_UART_MspInit"]
STEPS = []


class Generated(Cube):
    """Reuse Cube's readiness, receive ring and TX/TC checks without its reset loader."""
    def __init__(self):
        self.sym = dict(SPEC["symbols"], milliseconds=SPEC["symbols"]["uwTick"])
        self.diagnostic = self.sym["siant_diagnostic"]
        self.resource = SPEC["uart"]["resource"]
        self.rx, self.tx = (self.resource["dma"][name] for name in ("rx", "tx"))
        self.name = f"rx{self.rx['stream']}"
        self.digest = SPEC["uart"]["resource_sha256"]
        self.m = m = make_m7()
        self.entry = self.sym["main"]
        self.hse_ready = True
        self.io_check = None
        self.cursor = self.turns = self.frames = self.ticks = self.received = 0
        self.init_calls, self.irq_calls, self.enabled = [], Counter(), set()
        self.vectors = {15: self.sym["SysTick_Handler"], 55: self.sym["USART3_IRQHandler"]}
        for name, channel in self.resource["dma"].items():
            self.vectors[16 + channel["irq_number"]] = self.sym[SPEC["uart"]["handlers"][name]]
        self.map_peripherals()
        for addr, n in ((0, 64), (DTCM, 128), (AXI, 320), (0x30004000, 16),
                        (OSPI, 4), (MDMA, 4), (0x5200a000, 4), (0x5200b000, 4)):
            m.mem_map(addr, n << 10)
        self.seed_peripherals()
        self.put(0x52002000, 0x37)
        # Initial section contents and SP are provided directly by the model.
        # Never use a boot vector or a startup copy routine here.
        sections = SPEC["sections"]
        for s in sections.values():
            n = s["bytes"]
            data = bytes(n) if s["noload"] else IMAGE[s["offset"]:s["offset"]+n]
            m.mem_write(s["base"], data)
        self.spec = dict(selftest=False, sections={k: v for k, v in sections.items()
                                                 if v["noload"] and k != ".bss"})
        require(not any(m.mem_read(FLASH, 1024)), "unexpected reset vectors")
        m.reg_write(UC_ARM_REG_SP, DTCM + 131072)
        self.break_at = END
        for addr in (SPEC["success"], self.sym["board_receive"], self.sym["board_send"], self.sym["board_fatal"]):
            m.hook_add(UC_HOOK_CODE, self.breakpoint, begin=addr & ~1, end=addr & ~1)
        for name in INIT:
            addr = self.sym[name] & ~1
            m.hook_add(UC_HOOK_CODE, self.record_init, user_data=name, begin=addr, end=addr)
        m.hook_add(UC_HOOK_MEM_WRITE, self.enable_irq, begin=0xe000e100, end=0xe000e11f)

    def enable_irq(self, _m, _access, addr, size, value, _user):
        require(size == 4 and addr % 4 == 0, "unexpected NVIC write")
        self.enabled.update((addr - 0xe000e100)*8 + i for i in range(32) if value & (1 << i))

    def record_init(self, _m, _addr, _size, name):
        self.init_calls.append(name)
        require(self.init_calls == INIT[:len(self.init_calls)], "unexpected initialization " + name)

    def initialize(self):
        for name in ("ExitRun0Mode", "SystemInit"):
            self.m.reg_write(UC_ARM_REG_LR, END | 1)
            self.run(self.sym[name], END)
            require(self.pc() == END, name + " did not return")
        self.run(self.entry, SPEC["success"])
        require(self.pc() == SPEC["success"] and self.init_calls == INIT, "incomplete vendor initialization")
        require(self.get(UART+8) & 0xc0 == 0 and not self.get(self.stream(self.rx)) & 1,
                "unexpected DMA before test service")
        require(self.enabled == {39, self.rx["irq_number"], self.tx["irq_number"]}, "unexpected NVIC enables")
        require(self.get(RCC+0xd4) & 0x204001 == 0x204001 and not self.get(RCC+0x4c) & 0x30,
                "OSPI clocks")
        require(self.get(OSPIM+4) == 0x03010101 and len(SPEC["pads"]) == 10, "OSPI routing")
        for pin, af in SPEC["pads"].items():
            group, bit = ord(pin[1])-65, int(pin[2:])
            gpio = 0x58020000 + group * 1024
            require(self.get(gpio) >> (2*bit) & 3 == 2 and not (self.get(gpio+4) >> bit & 1)
                    and self.get(gpio+8) >> (2*bit) & 3 == 3 and self.get(gpio+12) >> (2*bit) & 3 == 0
                    and self.get(gpio+32+4*(bit//8)) >> (4*(bit % 8)) & 15 == af, "bad pad " + pin)
        self.registers = h723_clock.snapshot(self.get)
        self.clocks = h723_clock.verify(self.registers)

    def start(self):
        self.run(self.sym["hal_service"], self.sym["board_receive"])
        require(self.pc() == self.sym["board_receive"] & ~1 and self.words()[:4] == (0x5349414e, 0, 3, 0),
                "test service not waiting for RX")
        self.check_setup()
        self.tick(1)

    def feed(self, data):
        self.received += len(data)
        super().feed(data)

    def irq(self, vector):
        require(vector == 15 or vector - 16 in self.enabled, "unconfigured IRQ")
        super().irq(vector)
        self.irq_calls[vector] += 1


class Combined(Model):
    def __init__(self, instance, node, windows, segment, peer):
        require((instance, node, windows, segment) == (1, 0, 8, 4096), "unexpected layout")
        self.serial = board = Generated()
        self.m, self.sym = board.m, board.sym
        self.ospi, self.dma, self.channel, self.req_id = OSPI, MDMA + 0x40, 0, 22
        self.peer, self.node, self.segment = peer, node, segment
        self.windows = dict.fromkeys(WINDOWS)
        self.trace, self.transfers, self.cache, self.instructions = [], [], [], []
        self.lanes = self.isolated = False
        self.mode, self.active, self.fault_segment = "dma_first", None, None
        for addr in (self.dma+4, self.dma+12, OSPI, OSPI+0x24, INVALIDATE, CLEAN, BOTH):
            self.m.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=addr, end=addr)
        # Data may move only through the checked MDMA model. A CPU access
        # to DR, including a read, is invalid in all three scenarios.
        self.m.hook_add(UC_HOOK_MEM_WRITE | UC_HOOK_MEM_READ, self.command, begin=OSPI+0x50, end=OSPI+0x53)
        self.m.hook_add(UC_HOOK_MEM_WRITE, self.command, begin=OSPI+0x110, end=OSPI+0x113)
        board.initialize()
        hooks = {"lab_clock": self.clock, "lab_isolate": self.isolate}
        if peer.scenario != "no_hook":
            hooks["lab_decide"] = self.ticket
        for symbol, fn in hooks.items():
            at = self.sym[symbol] & ~1
            self.m.hook_add(UC_HOOK_CODE, fn, begin=at, end=at)
        self.status = self.call("hal_prepare")
        require(self.status == 0 and not self.instructions, f"test binding failed {self.status}")
        self.bound = Linear.readback(self)
        board.start()

    def command(self, _m, _access, addr, size, value, _user):
        require(addr == OSPI+0x110 and size == 4 and self.peer.lease and self.peer.scenario != "no_hook",
                "OSPI data register access or command without a model lease")
        require(value == (0x5aa5 if self.peer.lease[-1] else 0xa55a), "wrong synthetic instruction")
        self.instructions.append(value)

    def submit(self, cr):
        super().submit(cr)
        read, local, addr, n = self.transfers[-1]
        require(self.peer.lease and self.peer.lease[2] * 65536 == addr and local == AXI and n == P
                and len(self.trace) + 1 == len(self.instructions), "wrong transfer or command count")
        self.trace.append(dict(read=bool(read), address=addr, bytes=n, ir=self.instructions[-1],
                               ccr=self.get(OSPI+0x100), ctcr=self.get(self.dma+16),
                               source=self.get(self.dma+24), destination=self.get(self.dma+28),
                               request=self.get(self.dma+40) & 63))


class Route(ArmCluster):
    def __init__(self, driver, layout, locals_, case):
        self.scenario = case
        self.releases, self.duplicates, self.checks = [], [], []
        self.challenge = json.loads((BASE/"challenge.json").read_bytes())
        super().__init__(driver, layout, locals_, Combined)

    def ticket(self, m, args):
        status = super().ticket(m, args)
        action, commit, _, seq, w, generation, size, _, load = args
        if not status and action == 1 and not load and seq == 4 and self.scenario == "short":
            m.mode, m.fault_segment = "short", 1
        if not status and action == 2:
            self.releases.append(dict(seq=seq, window=w, generation=generation, requested=size, read=bool(load),
                                      commit=bool(commit), moved=self.offset))
        return status

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        require(self.result[:n] == bytes(m.m.mem_read(local, n)), "transfer payload differs")
        m.trace[-1].update(moved=n, payload=self.result[:n].hex())

    def frame(self, data):
        reply = super().frame(data)
        if data[5] != 0 or data[16] not in (0x10, 0x11):
            return reply
        m = self.mcus[0]
        seq = struct.unpack_from("<I", data, 12)[0]
        if self.scenario == "no_hook":
            require(seq == 1 and reply.hex() == self.challenge["no_hook"], "unhooked response " + reply.hex())
            return reply
        if data[16] == 0x10:
            return reply

        def snapshot():
            return (m.state(), len(m.trace), len(m.instructions), len(self.releases),
                    self.digest.digest(), Cluster.stats(self), m.serial.words())

        # Exercise a real RX stream TC/IRQ once, then retry even a failed final STORE.
        before = snapshot()
        count = 34 if seq == 2 else 1
        for _ in range(count):
            duplicate = m.serial.exchange(data)
            require(duplicate == reply and before == snapshot(), "STORE retry changed reply or state")
        self.duplicates.append(dict(seq=seq, count=count, reply=reply.hex()))
        if self.scenario == "short" and seq == 4:
            require(reply.hex() == self.challenge["short"], "unexpected short STORE response " + reply.hex())
            for index, (request, expected) in enumerate(self.challenge["checks"]):
                actual = super().frame(bytes.fromhex(request))
                require(actual.hex() == expected, f"publication test {index}: {actual.hex()}")
                self.checks.append(actual)
        return reply

    def stats(self):
        m = self.mcus[0]
        b = m.serial
        return dict(Cluster.stats(self), **self.counts, cpu_model=b.m.ctl_get_cpu_model(),
                    transport_sha256=self.digest.hexdigest(), bound=m.bound, init=b.init_calls,
                    clock_registers=b.registers, clocks=b.clocks, uart_rx_stream=b.rx["stream"],
                    uart_tx_stream=b.tx["stream"], uart_sha256=b.digest, uart_received=b.received,
                    uart_replies=b.frames, uart_wraps=b.turns, enabled=sorted(b.enabled),
                    irq_calls={str(k): v for k, v in b.irq_calls.items()}, hal_state=m.state(),
                    diagnostic=b.words(), releases=self.releases, segments=m.trace, commands_ir=m.instructions,
                    duplicates=self.duplicates, publication_checks=len(self.checks),
                    publication_sha256=sha256(b"".join(self.checks)).hexdigest())


def run_case(driver, case):
    stage = dict(index=len(STEPS)+1, case=case, ok=False)
    STEPS.append(stage)
    result = replay(BASE/"capture", driver, 0, cluster=lambda *args: Route(*args, case))
    stage["result"] = result
    if case == "positive":
        require(result["ok"] and result["checkpoint_bytes"] == 2*P, "incomplete positive case")
    else:
        fail = result.get("first", {})
        expected = (8, 14, 3) if case == "no_hook" else (15, 14, 4)
        require(not result["ok"] and (fail.get("line"), fail.get("code"), fail.get("detail")) == expected,
                "unexpected rejection")
    attempts = 3 if case == "no_hook" else 41
    rx = result["uart_rx_stream"]
    wraps = int(case != "no_hook")
    require(result["uart_replies"] == attempts and result["uart_received"] == 52 * attempts and
            result["uart_wraps"] == wraps and result["diagnostic"][3] == result["diagnostic"][6] == 0,
            "HAL serial counts")
    irq = {"15": 1, "28": attempts, "55": attempts}
    if wraps:
        irq[str(27+rx)] = 1
    require(result["irq_calls"] == irq, "unexpected HAL interrupt counts")
    stage["ok"] = True


def main():
    check_double()
    driver = load_driver(BASE/"peer.so")
    for case in ("positive", "short", "no_hook"):
        run_case(driver, case)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps(dict(ok=False, steps=STEPS, error=type(exc).__name__ + ": " + str(exc)[:500])))
        sys.exit(1)
    print(json.dumps(dict(ok=True, steps=STEPS, elf_sha256=SPEC["sha256"])))
