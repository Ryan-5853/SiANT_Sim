"""Isolated test adapter. The host C peer owns DDR and control endpoints.
All MCU commands execute on independent Cortex-M7 CPU models."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import time

from fw_replay import Cluster, load_driver, replay, require

BASE = Path("/fixtures")
AXI, LOGICAL = 0x24000000, 0x01000000


class ArmCluster(Cluster):
    def __init__(self, driver, layout, locals_, model):
        require(layout["nodes"] <= 4 and layout["windows"] <= 8 and layout["window_bytes"] == 65536
                and layout["axi_bytes"] == 262144 and layout["dtcm_bytes"] == 98304,
                "unsupported CPU test layout")
        super().__init__(driver, layout, locals_)
        self.pending = []
        self.lease = None
        self.counts = Counter()
        self.digest = hashlib.sha256()
        try:
            self.mcus = [model(instance=1 + j % 2, node=j, peer=self, windows=layout["windows"], segment=4096)
                         for j in range(layout["nodes"])]
            for m in self.mcus:
                require(m.status == 0 and m.sym["lab_axi"] == AXI, "unexpected ARM binding")
        except BaseException:
            self.close()
            raise

    def ticket(self, m, args):
        action, commit = args[:2]
        key = args[2:]
        require(key[5] == m.node and any(key == k for k, _ in self.pending), "ticket differs from request")
        if action:
            require(key == self.pending[0][0], "out-of-order transfer")
        status = self.lib.replay_ticket(self.handle, *args)
        if status:
            return status
        if action == 1:
            require(self.lease is None, "overlapping peer lease")
            self.lease, self.offset = key, 0
            self.digest.update(struct.pack("<7I", *key))
        elif action == 2:
            require(self.lease == key and (not commit or self.offset == key[4]), "invalid peer release")
            self.lease = None
            self.pending.pop(0)
            self.counts["arm_commits"] += commit
        else:
            self.counts["arm_probes"] += 1
        return 0

    def segment(self, m, window, load, local, offset, n):
        require(self.lease is not None and self.pending, "MDMA without lease")
        epoch, seq, w, g, size, node, direction = self.lease
        require((m.node, window, load) == (node, w, direction), "wrong peer window or direction")
        require(offset == self.offset and local == self.pending[0][1] + offset and
                m.active["n"] == min(m.segment, size - offset) and 0 < n <= m.active["n"],
                "MDMA bounds differ from requested AXI range")
        if not load:
            self.result[:n] = bytes(m.m.mem_read(local, n))
        status = self.lib.replay_segment(self.handle, node, window, load, offset, self.result, n)
        require(not status, f"peer rejected MDMA segment with status {status}")
        payload = self.result[:n]
        if load:
            m.m.mem_write(local, payload)
        self.digest.update(struct.pack("<3I", local, offset, n))
        self.digest.update(payload)
        self.offset += n
        self.counts["arm_segments"] += 1
        self.counts["arm_read_bytes" if load else "arm_write_bytes"] += n

    def frame(self, data):
        if data[5] >= 128:
            return super().frame(data)
        node, count, epoch, seq = struct.unpack_from("<BHII", data, 5)
        m = self.mcus[node]
        status = self.lib.replay_validate(self.handle, data, len(data))
        require(status == 0, f"invalid frame or local plan, status {status}")
        require(not self.pending and self.lease is None, "previous transfer incomplete")
        for j in range(count):
            start = 16 + 32 * j
            op = data[start]
            if op in (0x10, 0x11, 0x14, 0x15):
                addr, w, g, n = struct.unpack_from("<4I", data, start + 4)
                key = (epoch, seq, w, g, n, node, int(op in (0x10, 0x14)))
                self.pending.append((key, AXI + addr - LOGICAL))
        # Alternate simulated completion order independently on each node.
        m.mode = ("dma_first", "port_first", "busy_tail")[(node + seq) % 3]
        m.transfers.clear()
        if m.serial:
            actual = m.serial.exchange(data)
        else:
            m.m.mem_write(m.sym["lab_request"], data)
            length = m.call("lab_frame", len(data))
            require(length == 52, "missing ARM reply")
            actual = bytes(m.m.mem_read(m.sym["lab_reply"], length))
        self.counts["arm_frames"] += 1
        if data[16] in (2, 3):
            # Join host control and MCU startup state. No host MCU workload.
            require(actual == super().frame(data), "startup replies differ")
        else:
            self.counts["arm_workload_batches"] += 1
        if actual[4] == 0x81:
            require(not self.pending and self.lease is None and not m.active, "incomplete MCU transfer")
        return actual

    def stats(self):
        uart = {}
        if self.mcus[0].serial:
            links = [m.serial for m in self.mcus]
            uart = dict(console="native_usart3", uart_rx_stream=links[0].rx["stream"],
                        uart_resource_sha256=links[0].digest, uart_received=sum(x.received for x in links),
                        uart_replies=sum(x.frames for x in links), uart_wraps=sum(x.turns for x in links))
        return dict(super().stats(), **uart, **self.counts, transport_sha256=self.digest.hexdigest(),
                    cpu="cortex-m7", cpu_model=self.mcus[0].m.ctl_get_cpu_model(),
                    mmio="synthetic", control="host_c", deployable=False)

    def idle(self):
        if not super().idle() or self.lease is not None or self.pending:
            return False
        commits, segments = 0, 0
        for m in self.mcus:
            s = m.state()
            if m.serial and (m.serial.words()[3] or m.serial.words()[5:] != (s[11], 0)):
                return False
            if (s[0] != s[1] or s[2] or s[3] + s[4] != s[7] or s[7] != s[8] or s[9] or
                    s[10] == 4 or any(s[12:16]) or any(s[17:]) or m.isolated or m.active):
                return False
            commits += s[0]
            segments += s[7]
        stats = super().stats()
        return (commits == stats["dma_commits"] == self.counts["arm_commits"] and
                segments == stats["dma_segments"] == self.counts["arm_segments"] and
                stats["load_bytes"] == self.counts["arm_read_bytes"] and
                stats["store_bytes"] == self.counts["arm_write_bytes"])

    def observe(self, address, size):
        require(self.idle(), "checkpoint before ARM quiescence")
        return super().observe(address, size)


class ShortTransfer(ArmCluster):
    def ticket(self, m, args):
        status = super().ticket(m, args)
        if args[0] == 1 and not status:
            m.mode, m.fault_segment = "short", 2
        return status


class StaleGrant(ArmCluster):
    def ticket(self, m, args):
        # Probe a grant with a different window generation at the peer.
        if not args[0]:
            return self.lib.replay_ticket(self.handle, *args[:5], args[5] + 1, *args[6:])
        return super().ticket(m, args)


class Retry(ArmCluster):
    def frame(self, data):
        initial = super().frame(data)
        if data[5] == 0 and data[16] not in (2, 3):
            m = self.mcus[0]
            before = m.state()
            if m.serial:
                duplicate = m.serial.exchange(data)
            else:
                m.m.mem_write(m.sym["lab_request"], data)
                n = m.call("lab_frame", len(data))
                duplicate = bytes(m.m.mem_read(m.sym["lab_reply"], n))
            require(duplicate == initial and before == m.state(), "replayed request repeated side effects")
            self.counts["duplicates"] += 1
        return initial


class WrongLocal(ArmCluster):
    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local + 32, offset, n)


class CorruptResult(ArmCluster):
    def segment(self, m, window, load, local, offset, n):
        if not load and offset == 0 and m.node == 1:
            m.m.mem_write(local + 3, b"\xfa")
        super().segment(m, window, load, local, offset, n)


def run(model):
    start = time.monotonic()
    driver = load_driver(BASE / "peer.so")

    def play(cls, name="capture"):
        return replay(BASE / name, driver, 5, cluster=lambda *args: cls(*args, model))

    result = play(ArmCluster)
    if result["ok"] and (BASE / "self-check").is_file():
        assert result["arm_segments"] == 64 and result["arm_commits"] == 4
        short = play(ShortTransfer)
        assert not short["ok"] and short["first"]["line"] == 11 and short["first"]["code"] == 14, short
        assert short["dma_commits"] == 0 and short["flush_bytes"] == 0 and short["arm_segments"] == 2
        assert short["arm_read_bytes"] == 8191
        stale = play(StaleGrant)
        assert not stale["ok"] and stale["first"]["line"] == 11 and stale["first"]["code"] == 11, stale
        assert stale["dma_commits"] == stale["dma_segments"] == 0
        bad = play(WrongLocal)
        assert not bad["ok"] and bad["first"]["line"] == 11 and "MDMA bounds" in bad["error"], bad
        corrupt = play(CorruptResult)
        assert not corrupt["ok"] and corrupt["first"]["line"] == 20, corrupt
        assert corrupt["first"]["byte"] == 3 and corrupt["first"]["actual"] == "fa", corrupt
        result["fault_checks"] = ["short_second_segment", "stale_grant", "wrong_axi_address", "changed_store_byte"]
        matrix = play(Retry, "gemv")
        assert matrix["ok"] and matrix["duplicates"] == 2, matrix
        assert matrix["arm_commits"] == 3 and matrix["arm_read_bytes"] == 36
        assert matrix["arm_write_bytes"] == matrix["flush_bytes"] == matrix["checkpoint_bytes"] == 8
        assert matrix["checkpoints_sha256"] == hashlib.sha256(struct.pack("<2f", 9, 10)).hexdigest()
        result["gemv"] = dict(duplicates=2, commits=3, ddr=[9, 10], read=36, written=8, flushed=8,
                              checkpoints_sha256=matrix["checkpoints_sha256"],
                              transport_sha256=matrix["transport_sha256"])
        from capability import verify
        result["instruction_evidence"] = verify(play)
        if "console" in result:
            from native_uart import fault_checks
            from uart_load import verify as uart_load
            result["uart_fault_checks"] = fault_checks(model)
            result["uart_load"] = uart_load(model)
    result["host_elapsed_s"] = round(time.monotonic() - start, 3)
    print(json.dumps(result, sort_keys=True), flush=True)
    return int(not result["ok"])
