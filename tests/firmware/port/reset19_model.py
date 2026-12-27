"""Isolated reset tests. Only C-side DDR seed data enters this single persistent MCU."""
import json
from pathlib import Path
import struct
import sys
import zlib

sys.path[:0] = ["/", "/fixtures"]
from arm_cluster import ArmCluster
from boot_model import AXI, END, UART, check_double
from fw_replay import Cluster, load_driver, require
from model import record, LOGICAL as X, SPEC
from reset19_board import Node, StopDuringTransfer

SEED = {0: struct.pack("<6f", 1, 2, 3, -1, 0, 4), 32: struct.pack("<3f", 2, -1, 3)}
SIZES = [(0, 24), (32, 12), (64, 8)]
LAYOUT = dict(nodes=1, axi_bytes=262144, dtcm_bytes=98304, windows=8, window_bytes=65536, ddr_bytes=96,
              objects=[dict(offset=a, bytes=n, writable=a == 64) for a, n in SIZES])
LOCALS = [dict(address=X+a, bytes=n, allocated_bytes=32) for a, n in SIZES]
STORE = record(0x11, X+64, 7, 1, 8)
GEMV = [record(0x10, X, 0, 1, 24), record(0x14, X+32, 1, 1, 12, 1), record(4, 1),
        record(0x21, X+64, X, X+32, 2, 3, fmt=1)]


def packet(ep, epoch, seq, *ops):
    raw = struct.pack("<2s4BHII", b"SA", 0, 1, 1, ep, len(ops), epoch, seq) + b"".join(ops)
    return raw + struct.pack("<I", zlib.crc32(raw))


class Experiment(ArmCluster):
    def __init__(self, driver):
        self.scenario = "no_hook"
        self.frames, self.releases, self.resets = [], [], []
        super().__init__(driver, LAYOUT, LOCALS, Node)
        self.m = self.mcus[0]
        self.board = self.m.serial
        self.cpu = self.m.m
        self.fabric = self.handle

    def ticket(self, m, args):
        status = super().ticket(m, args)
        action, commit, epoch, seq, window, generation, size, node, load = args
        if not status and action == 1 and not load and self.scenario == "short":
            m.mode, m.fault_segment = "short", 1
        if not status and action == 2:
            self.releases.append(dict(epoch=epoch, seq=seq, window=window, read=bool(load),
                                      commit=bool(commit), moved=self.offset))
        return status

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        require(self.result[:n] == bytes(m.m.mem_read(local, n)), "segment payload mismatch")
        m.trace[-1].update(moved=n, payload=self.result[:n].hex())

    def issue(self, label, request, *, route="normal", error=0):
        # Retries, stale requests and probes while the peer is isolated are sent
        # to the real UART interpreter directly. No host MCU computes the answer.
        step = dict(label=label, command=request.hex(), route=route)
        self.frames.append(step)
        if route == "wire":
            reply = self.board.exchange(request)
        elif route == "pending_tx":
            reply = self.board.transmit(request)
        elif route == "cut":
            self.board.cut = True
            try:
                self.frame(request)
            except StopDuringTransfer:
                return
            raise ValueError("interrupted STORE unexpectedly completed")
        else:
            reply = self.frame(request)
        step["reply"] = reply.hex()
        require(len(reply) == 52 and reply[5:16] == request[5:6]+b"\1\0"+request[8:16] and
                zlib.crc32(reply[:48]) == int.from_bytes(reply[48:], "little") and
                reply[4] == (255 if error else 129) and struct.unpack_from("<H", reply, 16)[0] == error,
                label + " unexpected reply " + reply.hex())
        return reply

    def epoch(self, n):
        for ep in (0, 128):
            self.issue("reset", packet(ep, n, 0, record(2)))

    def setup_math(self, n):
        self.epoch(n)
        self.m.authorize()
        for seq, (at, size) in enumerate(SIZES[:2], 1):
            self.issue("prefetch", packet(128, n, seq, record(0x80, seq-1, 1, at, 0, size)))
        kernels = self.board.calls["fw_kernel"]
        self.issue("gemv", packet(0, n, 1, *GEMV))
        require(self.board.calls["fw_kernel"] == kernels+1, "GEMV did not execute")
        self.issue("reserve", packet(128, n, 3, record(0x81, 7, 1, 8)))

    def store(self, n, short=False):
        data = packet(0, n, 2, STORE)
        error = 14 if short else 0
        first = self.issue("store", data, error=error)

        def snapshot():
            return (self.m.state(), len(self.m.trace), len(self.releases), self.digest.digest(),
                    self.board.calls["lab_decide"], self.board.calls["fw_kernel"], Cluster.stats(self))

        before = snapshot()
        # One complete RX DMA wrap on the successful path. The resulting HAL
        # turn counter must be cleared by the next generated .bss initialization.
        for _ in range(1 if short else 32):
            retry = self.issue("retry", data, route="wire", error=error)
            require(retry == first and before == snapshot(), "replayed STORE changed state")
        self.issue("flush", packet(128, n, 4, record(0x82, 7, 1, 64, 0, 8)), error=11 if short else 0)

    def drain_rx(self, expected):
        # Leave the real service polling. No timeout advancement or synthetic reply.
        count = self.board.calls["board_send"]
        self.board.run(self.board.pc(), END, 50000)
        require(self.board.calls["board_send"] == count and self.m.state()[19] == expected,
                "unexpected reply or retained parser length")

    def restart(self, reason, suffix=b""):
        b, m = self.board, self.m
        d = dict(reason=reason, ram=b.retained(), diagnostic=b.words(), state=m.state(),
                 lab_args=struct.unpack("<9I", self.cpu.mem_read(m.sym["lab_args"], 36)),
                 consumed=m.get(m.sym["consumed"]), turns=m.get(m.sym["rx_turns"]),
                 tx_complete=m.get(m.sym["tx_complete"]), lab_status=m.get(m.sym["lab_status"]),
                 tx_cr=b.get(b.stream(b.tx)),
                 tx_ndtr=b.get(b.stream(b.tx)+4), rx_ndtr=b.get(b.stream(b.rx)+4),
                 uart_cr3=b.get(UART+8), mdma_ccr=m.get(m.dma+12), ospi_cr=m.get(m.ospi),
                 lease=self.lease, peer=Cluster.stats(self), issued=len(m.instructions))
        d["queued"] = d["turns"] * b.rx["bytes"] + b.rx["bytes"] - d["rx_ndtr"] - d["consumed"]
        require(d["turns"] == b.turns and 0 <= d["queued"] < b.rx["bytes"], "invalid HAL cursors")
        self.resets.append(d)
        self.scenario = "no_hook"
        m.reboot(reason)
        require(self.cpu is m.m is b.m and self.fabric == self.handle and d["lease"] == self.lease and
                d["peer"] == Cluster.stats(self) and d["issued"] == len(m.instructions) and
                d["ram"] == b.boots[-1]["retained"] and m.authorization is None,
                "reset substituted CPU, SRAM or C peer")
        self.drain_rx(0)
        if suffix:
            b.feed(suffix)
            self.drain_rx(0)
        self.issue("idle", packet(0, 0, 0, record(3)), route="wire")

    def exercise(self):
        b, m = self.board, self.m
        for ep in (0, 128):
            self.issue("report", packet(ep, 0, 0, record(3)))
        self.epoch(1)
        for at, payload in SEED.items():
            self.seed(at, payload)
        self.issue("prefetch", packet(128, 1, 1, record(0x80, 0, 1, 0, 0, 24)))
        self.issue("denied", packet(0, 1, 1, GEMV[0]), route="wire", error=14)
        require(not m.trace and not m.instructions and not self.lease, "unapproved transfer")

        self.scenario = "positive"
        self.setup_math(2)
        self.store(2)
        require(self.idle(), "peer not idle after FLUSH")
        actual = self.observe(64, 8)
        positive = dict(stats=Cluster.stats(self), state=m.state(), readback_f32le_hex=actual.hex())
        require(actual == bytes(self.cpu.mem_read(AXI+64, 8)), "published result differs from SRAM")

        # Retain both an incomplete parser frame and unconsumed bytes in the
        # DMA ring, plus an old valid result and a completed transfer handshake.
        raw = packet(0, 2, 3, record(0x13, X, 8, 0x33))
        b.feed(raw[:31])
        self.drain_rx(31)
        b.feed(raw[31:])
        require(any(b.section(".valid")) and m.state()[11] == 5, "missing retained validity or executions")
        self.restart("partial", raw[31:])
        self.issue("stale", packet(0, 2, 2, STORE), route="wire", error=3)
        self.epoch(3)
        self.issue("reserve", packet(128, 3, 1, record(0x81, 7, 1, 8)))
        self.issue("invalid_local", packet(0, 3, 1, STORE), route="wire", error=10)
        self.issue("prefetch", packet(128, 3, 2, record(0x80, 0, 1, 0, 0, 24)))
        self.issue("denied", packet(0, 3, 2, GEMV[0]), route="wire", error=14)
        require(actual == bytes(self.cpu.mem_read(AXI+64, 8)) and len(m.trace) == 3,
                "stale result changed or unauthorized DMA")

        # Cut the UART between HAL DMA launch and TX completion/USART TC.
        self.issue("tx_inflight", packet(0, 0, 0, record(3)), route="pending_tx")
        b.feed(raw)
        require(b.get(b.stream(b.tx)) & 1 and b.get(UART+8) & 128, "TX DMA not active")
        self.restart("tx_active")

        self.scenario = "short"
        self.setup_math(4)
        self.store(4, short=True)
        for i in range(8):
            self.issue("not_published", packet(128, 4, 5+i, record(0x80, 2, 1, 64+i, 0, 1)), error=10)
        require(not Cluster.stats(self)["flush_bytes"] and self.releases[-1]["moved"] == 7 and
                not self.releases[-1]["commit"], "short write committed")
        self.restart("short_store")

        self.scenario = "cut"
        self.setup_math(5)
        self.issue("mdma_inflight", packet(0, 5, 2, STORE), route="cut")
        require(m.active and self.lease and self.pending and self.offset == 0 and m.get(m.dma+12) & 1 and
                m.get(m.ospi) & 4, "missing active MDMA transfer")
        self.restart("mdma_active")
        self.issue("stale", packet(0, 5, 2, STORE), route="wire", error=3)
        # Do not acknowledge, drop or revoke a lease on behalf of a peer.
        # The real C-side guard must reject both recovery and publication.
        blocked = []
        for request in (packet(128, 5, 4, record(0x82, 7, 1, 64, 0, 8)), packet(128, 6, 0, record(2))):
            status = self.lib.replay_validate(self.handle, request, len(request))
            require(status == -1, "peer admitted command with unfinished lease")
            blocked.append(dict(command=request.hex(), status=status))
        require(not self.lib.replay_observe(self.handle, 64, self.result, 8) and self.lease and
                not self.idle() and not m.active and not m.cache, "interrupted STORE exposed")
        return dict(boots=b.boots, before_reset=self.resets, steps=self.frames, result=positive,
                    clocks=b.clocks, registers=b.registers, bound=m.bound, cpu_model=self.cpu.ctl_get_cpu_model(),
                    uart_sha256=b.digest, rx=b.rx["stream"], tx=b.tx["stream"], irq=dict(b.irq_calls),
                    received=b.received, replies=b.frames, calls=b.calls, segments=m.trace, releases=self.releases,
                    peer_held=self.lease, peer_blocked=blocked, mdma_sha256=self.digest.hexdigest(),
                    final_state=m.state(), diagnostic=b.words(), elf_sha256=SPEC["sha256"])


if __name__ == "__main__":
    experiment = None
    try:
        check_double()
        experiment = Experiment(load_driver(Path("/fixtures/peer.so")))
        print(json.dumps(experiment.exercise(), sort_keys=True, allow_nan=False))
    except Exception as exc:
        steps = experiment.frames if experiment else []
        print(json.dumps(dict(index=len(steps), last=steps[-1:] or None,
                              error=f"{type(exc).__name__}: {exc}"[:500])))
        raise
    finally:
        if experiment:
            experiment.close()
