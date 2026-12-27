"""Isolated vector-to-decoder test. No board, physical grant or stored replay."""
from collections import Counter
from contextlib import redirect_stdout
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
from zlib import crc32

sys.path[:0] = ["/", "/fixtures"]
from arm_cluster import ArmCluster
from boot_model import check_double
from fw_replay import load_driver, Cluster, require
from handoff19_model import Identified
from reset19_board import (Node, BOOT, MDMA, OSPI, WINDOWS, UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ,
                           UC_HOOK_CODE, INVALIDATE, CLEAN, BOTH)
import feedback_hal19_entry as direct
import firmware_feedback as live

BASE = Path("/fixtures")


class Console(Identified, direct.Service):
    """Cold startup and vectors, with the decoder's existing 5 s full-batch guard."""


class Processor(Node):
    # Keep the cold path's explicit grant and the decoder's multi-segment checks.
    submit = direct.Node.submit

    def __init__(self, instance, node, windows, segment, peer):
        # Instance hints alternate on the generic bus. Each private MCU here
        # uses its own vendor-configured OCTOSPI1 and MDMA channel 0.
        require((instance, windows, segment) == (1+node % 2, 8, 4096) and 0 <= node < 4, "bad route")
        self.serial = b = Console(node)
        self.m, self.sym = b.m, b.sym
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
        self.movement, self.mdma_digest = Counter(), sha256()
        self.reboot("power_on")

    def evidence(self):
        b, s = self.serial, self.state()
        rx = b.rx["stream"]
        expected = Counter({15: 1, 28: b.frames, 55: b.frames, 27+rx: b.turns})
        require(b.irq_calls == expected and b.init_calls == BOOT and not self.instructions and not self.cache,
                f"node {self.node} HAL interrupt or command mismatch")
        require((s[3], s[4]) == (self.movement["read"], self.movement["write"]) and
                self.get(self.sym["bound_node"]) == b.words()[1] == self.node and not any(s[5:7]),
                f"node {self.node} changed identity or lost a completion")
        return dict(node_id=self.node, uart_rx_stream=rx, uart_received=b.received, uart_replies=b.frames,
                    uart_wraps=b.turns, init=b.init_calls, clocks=b.clocks, clock_registers=b.registers,
                    bound=self.bound, enabled=sorted(b.enabled), irq_calls={str(k): v for k, v in b.irq_calls.items()},
                    hal_state=s, diagnostic=b.words(), commits=s[1], segments=s[7],
                    read_bytes=self.movement["read_bytes"], write_bytes=self.movement["write_bytes"],
                    register_trace_sha256=self.mdma_digest.hexdigest(), unset_node_rejected=True,
                    calls=dict(b.calls), boot=b.boots[0], interrupts={str(i): b.vectors[i] for i in expected})


class Blocked(RuntimeError):
    """Stop the live child immediately on the expected first negative reply."""


class Decode(direct.HalCluster):
    def __init__(self, driver, layout, locals_, fault):
        require(layout["nodes"] == 4 and layout["windows"] == 8, "wrong geometry")
        self.fault = fault
        self.frames = 0
        self.operations = [Counter() for _ in range(4)]
        ArmCluster.__init__(self, driver, layout, locals_, Processor)

    def ticket(self, m, args):
        if self.fault == "stale" and not args[0]:
            return self.lib.replay_ticket(self.handle, *args[:5], args[5]+1, *args[6:])
        status = super().ticket(m, args)
        if self.fault == "short" and args[0] == 1 and status == 0:
            m.mode, m.fault_segment = "short", 1
        return status

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        require(self.result[:n] == bytes(m.m.mem_read(local, n)), "peer segment differs from AXI")

    def frame(self, data):
        if self.frames == 16:
            require(self.idle() and all(m.authorization is None and not m.serial.calls["HAL_OSPI_Command"]
                    and m.serial.frames == 2 for m in self.mcus), "expected startup before test grant")
            if self.fault != "denied":
                for m in self.mcus:
                    m.authorize()
        ep = data[5]
        self.frames += 1
        reply = super().frame(data)
        if ep < 4:
            self.operations[ep].update(data[16:-4:32])
        if reply[4] == 255 and self.fault:
            self.failed(data, reply)
        return reply

    def failed(self, data, reply):
        ep = data[5]
        m = self.mcus[ep]
        code, index, done, detail = struct.unpack_from("<HHII", reply, 16)
        require(reply[:4] == data[:4] and reply[5] == ep and reply[8:16] == data[8:16]
                and crc32(reply[:-4]) == int.from_bytes(reply[-4:], "little"), "wrong error identity")
        require(index == done == 0 and data[16] in (0x10, 0x14), "missed first LOAD")
        window = struct.unpack_from("<I", data, 24)[0]
        expected = {"denied": (14, 3), "stale": (11, window), "short": (14, 4)}
        require((code, detail) == expected[self.fault], f"{self.fault} unexpected error {reply.hex()}")
        count = int(self.fault == "short")

        def snapshot():
            ram = m.serial.retained()
            return (m.state(), ram[".valid"], self.lease, Cluster.stats(self), self.digest.digest(),
                    tuple(m.serial.calls[k] for k in ("HAL_OSPI_Command", "HAL_MDMA_Start_IT", "lab_decide")),
                    ram[".axi_pool"], ram[".dtcm_pool"])

        before = snapshot()
        stats = before[3]
        require(self.lease is None and before[5][:2] == (count, count) and before[5][2] > 0 and
                stats["dma_segments"] == count and stats["dma_commits"] == stats["flush_bytes"] == 0 and
                before[1] == m.serial.boots[0]["valid_after_sha256"], "failed transfer became visible")
        require(m.serial.exchange(data) == reply and before == snapshot(), "retry changed failed transfer")
        raise Blocked(dict(request=data.hex(), reply=reply.hex(), code=code, detail=detail, endpoint=ep,
                           retry_identical=True, grant=m.authorization is not None, peer=stats,
                           valid_sha256=before[1], ospi_commands=before[5][0]))

    def stats(self):
        require(all(m.authorization is not None and len(m.serial.boots) == 1 for m in self.mcus),
                "expected one test grant after one vector startup per node")
        result = super().stats()
        extra = result["hal19"]
        extra.update(startup=True, entry="vector", handoff="explicit_after_main_loop")
        for node, ops in zip(extra["nodes"], self.operations):
            node["operations"] = {str(k): v for k, v in ops.items()}
        return result


def run(driver, cfg, arm, fault=None):
    tiny = cfg["model"] == "tiny-dense"
    captured = bytearray()

    class LiveReadback(Decode if arm else Cluster):
        def observe(self, address, size):
            data = super().observe(address, size)
            if tiny:
                captured.extend(data)
            return data

    def factory(*args):
        return LiveReadback(*args, fault) if arm else LiveReadback(*args)

    engine = BASE/"siant-feedback-engine"
    if tiny:
        out = live.execute(engine, None, cfg, driver, factory)
        out["raw"] = captured.hex()
    else:
        import resume_entry
        current = cfg if arm else dict(cfg, mode="c", rx=None)
        out = resume_entry.execute(engine, BASE/"weights.bin", current, driver, factory)
        out["raw"] = out.pop("_checkpoints_hex")
    return out


def main():
    check_double()
    cfg = json.loads((BASE/"config.json").read_bytes())
    driver = load_driver(BASE/"peer.so")
    with redirect_stdout(sys.stderr):
        arm = run(driver, cfg, True)
        reference = run(driver, cfg, False)
        negatives = {}
        if cfg["model"] == "tiny-dense":
            for fault in ("denied", "stale", "short"):
                try:
                    run(driver, cfg, True, fault)
                except Blocked as blocked:
                    negatives[fault] = blocked.args[0]
                else:
                    raise ValueError(f"{fault} reached completion")
    print(json.dumps(dict(arm=arm, c=reference, negatives=negatives), allow_nan=False))


if __name__ == "__main__":
    main()
