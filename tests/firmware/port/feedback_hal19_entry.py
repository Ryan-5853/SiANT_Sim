"""Four separate M7 address spaces with CubeMX USART3, OCTOSPI1 and MDMA0 in each."""
from collections import Counter
from contextlib import redirect_stdout
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
from arm_cluster import ArmCluster
from boot_model import check_double, UC_HOOK_MEM_READ
from fw_replay import load_driver, require
from hal19_model import Combined, Generated, Linear, INIT, OSPI, WINDOWS
from model import (Model, SPEC, MDMA, INVALIDATE, CLEAN, BOTH, UC_HOOK_CODE, UC_HOOK_MEM_WRITE)
from native_uart import Console
import firmware_feedback

BASE = Path("/fixtures")


class Service(Generated):
    full_batch = False

    def start_node(self, node):
        self.run(self.sym["hal_service"], self.sym["board_receive"])
        require(self.pc() == self.sym["board_receive"] & ~1 and self.words()[:4] == (0x5349414e, node, 3, 0),
                "test UART node did not start")
        self.check_setup()
        self.tick(1)

    def run(self, start, stop, limit=3000000):
        # Keep the HAL initialization, command, interrupt and TX bounds.
        # Only the compute interval uses the existing native full-batch
        # watchdog (5 seconds per call, no fixed kernel instruction count).
        if self.full_batch and stop == self.sym["board_send"]:
            Console.run(self, start, stop, limit)
        else:
            super().run(start, stop, limit)

    def exchange(self, data):
        self.full_batch = len(data) > 52 or data[16] >= 0x10
        try:
            reply = super().exchange(data)
        finally:
            self.full_batch = False
        require(self.received == self.turns * self.rx["bytes"] + self.cursor, "circular RX accounting")
        return reply


class Node(Combined):
    def __init__(self, instance, node, windows, segment, peer):
        # ArmCluster alternates instance hints for its generic fixture. Here
        # every MCU has independent MMIO at the same vendor-selected addresses.
        require(instance == 1 + node % 2 and 0 <= node < 4 and (windows, segment) == (8, 4096),
                "unexpected HAL19 topology")
        self.serial = board = Service()
        self.m, self.sym = board.m, board.sym
        self.ospi, self.dma, self.channel, self.req_id = OSPI, MDMA+0x40, 0, 22
        self.peer, self.node, self.segment = peer, node, segment
        self.windows = dict.fromkeys(WINDOWS)
        self.transfers, self.cache, self.instructions = [], [], []
        self.lanes = self.isolated = False
        self.mode, self.active, self.fault_segment = "dma_first", None, None
        self.movement, self.mdma_digest = Counter(), sha256()
        for addr in (self.dma+4, self.dma+12, OSPI, OSPI+0x24, INVALIDATE, CLEAN, BOTH):
            self.m.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=addr, end=addr)
        self.m.hook_add(UC_HOOK_MEM_WRITE | UC_HOOK_MEM_READ, self.command, begin=OSPI+0x50, end=OSPI+0x53)
        self.m.hook_add(UC_HOOK_MEM_WRITE, self.command, begin=OSPI+0x110, end=OSPI+0x113)
        board.initialize()
        # The linked wrapper must refuse an unset node *before* the real bind.
        # It has no valid default even in a CPU model.
        require(self.get(self.sym["requested_node"]) == 0xffffffff and self.call("hal_prepare") == 1 and
                self.get(self.sym["bound_node"]) == 0xffffffff and not any(board.words()),
                "unset test identity accepted")
        self.put(self.sym["requested_node"], node)
        for name, fn in (("lab_clock", self.clock), ("lab_isolate", self.isolate), ("lab_decide", self.ticket)):
            addr = self.sym[name] & ~1
            self.m.hook_add(UC_HOOK_CODE, fn, begin=addr, end=addr)
        self.status = self.call("hal_prepare")
        require(self.status == 0 and not self.instructions and self.get(self.sym["bound_node"]) == node,
                f"node {node} failed binding {self.status}")
        self.bound = Linear.readback(self)
        board.start_node(node)

    def submit(self, cr):
        # Model.submit checks the actual HAL command words, AXI aperture,
        # channel, request, widths and both endpoints before touching the peer.
        Model.submit(self, cr)
        read, local, at, n = self.transfers[-1]
        lease = self.peer.lease
        require(lease and lease[5] == self.node and lease[6] == read and lease[2] == self.active["window"]
                and at == lease[2]*65536 + self.peer.offset and n == min(4096, lease[4] - self.peer.offset)
                and at+n <= 1 << 19 and self.instructions == [0x5aa5 if read else 0xa55a],
                "command does not correspond to the live window lease")
        require(self.get(OSPI+8) >> 16 & 31 == 18 and self.get(OSPI+12) & 255 == 3 and
                self.get(OSPI+0x100) >> 12 & 3 == 2, "device, prescaler or wire width changed")
        self.movement["read" if read else "write"] += 1
        self.movement["read_bytes" if read else "write_bytes"] += n
        self.mdma_digest.update(struct.pack("<7I", self.instructions.pop(), local, at, n, self.get(self.dma+16),
                                            self.get(self.dma+24), self.get(self.dma+28)))

    def evidence(self):
        b, s = self.serial, self.state()
        rx = b.rx["stream"]
        expected = Counter({15: 1, 28: b.frames, 55: b.frames, 27+rx: b.turns})
        require(b.irq_calls == expected and b.init_calls == INIT and not self.instructions and not self.cache,
                f"node {self.node} HAL interrupt or command mismatch")
        require((s[3], s[4]) == (self.movement["read"], self.movement["write"]) and
                self.get(self.sym["bound_node"]) == b.words()[1] == self.node and not any(s[5:7]),
                f"node {self.node} changed identity or lost a completion")
        return dict(node_id=self.node, uart_rx_stream=rx, uart_received=b.received, uart_replies=b.frames,
                    uart_wraps=b.turns, init=b.init_calls, clocks=b.clocks, clock_registers=b.registers,
                    bound=self.bound, enabled=sorted(b.enabled), irq_calls={str(k): v for k, v in b.irq_calls.items()},
                    hal_state=s, diagnostic=b.words(), commits=s[1], segments=s[7],
                    read_bytes=self.movement["read_bytes"], write_bytes=self.movement["write_bytes"],
                    register_trace_sha256=self.mdma_digest.hexdigest(), unset_node_rejected=True)


class HalCluster(ArmCluster):
    scenario = "feedback"

    def __init__(self, driver, layout, locals_):
        require(layout["nodes"] == 4 and layout["windows"] == 8, "HAL19 requires four MCUs and eight windows")
        super().__init__(driver, layout, locals_, Node)

    def stats(self):
        require(self.idle() and len({id(m.m) for m in self.mcus}) == 4, "incomplete or shared CPU state")
        result = super().stats()
        nodes = [m.evidence() for m in self.mcus]
        for key in ("commits", "segments", "read_bytes", "write_bytes"):
            require(sum(item[key] for item in nodes) == result.get("arm_"+key, 0), "HAL/ARM mismatch " + key)
        result["console"] = "hal_usart3"
        result["hal19"] = dict(node_id_source="test_wrap", elf_sha256=SPEC["sha256"], startup=False,
                               physical_protocol=None, hardware_verified=False, deployable=False,
                               external_access=False, nodes=nodes)
        return result


def main():
    check_double()
    config = json.loads((BASE/"config.json").read_bytes())
    engine = BASE/"siant-feedback-engine"
    image = BASE/"weights.bin" if config["model"] == "smollm2" else None
    driver = load_driver(BASE/"peer.so")
    with redirect_stdout(sys.stderr):
        result = firmware_feedback.execute(engine, image, config, driver, HalCluster)
    require(type(result) is dict, "expected one controller result")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
