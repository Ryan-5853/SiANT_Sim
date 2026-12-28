"""Dual-epoch Tiny exercise. Same CPUs and C peer across a failed STORE."""
from collections import Counter
from contextlib import redirect_stdout
from hashlib import sha256
import json
import struct
import sys
from zlib import crc32

sys.path[:0] = ["/", "/fixtures"]
import auto19_model as boot
from auto19_model import live, require, digest
from stack_model import Trace
import firmware_feedback as controller
from firmware_feedback import fw

FIRST_STORE = (1, 61, 0, 61, 128, 0, 0)


def u32(data, at):
    return struct.unpack_from("<I", data, at)[0]


def replace(data, at, *words):
    require(u32(data, len(data)-4) == crc32(data[:-4]), "invalid original CRC")
    raw = bytearray(data)
    struct.pack_into("<"+"I"*len(words), raw, at, *words)
    struct.pack_into("<I", raw, len(data)-4, crc32(raw[:-4]))
    return bytes(raw)


def epoch2(data):
    require(u32(data, 8) == 1, "unexpected source epoch")
    return replace(data, 8, 2)


def header(req, reply):
    require(len(reply) == 52 and reply[:4] == req[:4] and reply[5] == req[5] and reply[8:16] == req[8:16]
            and u32(reply, 48) == crc32(reply[:48]), "wrong response identity or CRC")


class Interrupted(RuntimeError):
    pass


class AcrossReset(Trace):
    """Keep the first canary and all CPU store observations, including the second startup."""
    def enable(self):
        if self.active:
            self.report()
        else:
            super().enable()


class Reused(boot.Linked):
    def initialize(self, reason):
        if reason != "power_on":
            require(reason == "after_short_store" and len(self.boots) == 1 and self.bound and
                    self.trace.active and not self.booting, "unexpected second startup")
            # The original startup checks describe one boot. Archive that
            # observation interval and start a fresh log, leaving all SRAM,
            # registers, CPU hooks and the hardware state to the real fixture.
            self.history = dict(boot=self.boots[0], uart_received=self.received, replies=self.frames,
                                calls=dict(self.calls), irq=dict(self.irq_calls), memory=self.proof(),
                                current=self.retained(), diagnostic=self.words(), clock=self.registers)
            self.starts = self.frames = self.received = self.ticks = 0
            self.visits, self.assignments, self.boots = [], [], []
            self.calls, self.irq_calls = Counter(), Counter()
        super().initialize(reason)

    def handoff(self):
        super().handoff()
        if hasattr(self, "history"):
            require(self.history["current"] == self.boots[0]["retained"] and self.history["clock"] == self.registers
                    and self.history["current"][".valid"] != self.boots[0]["valid_after_sha256"]
                    and self.boots[0]["old_bss_sha256"] != self.history["boot"]["old_bss_sha256"],
                    "dirty state lost or retained as valid")


class Recovering(boot.GuestCluster):
    def __init__(self, *args):
        super().__init__(*args, fault=None)
        self.recovered = False
        self.initial = self.handle, tuple(m.m for m in self.mcus)
        self.original, self.previous_reads = [], []
        self.first_flush = self.old_request = self.successful_flush = None
        self.plan = args[1:]
        self.seed_count = 0
        self.reports, self.resets, self.sequences = {}, {}, {}
        self.raw, self.restored = bytearray(), bytearray()
        self.boundary = {}
        self.transmitted = sha256()

    def close(self):
        # The first live generator exits on the bad reply. Keep its peer
        # until explicit teardown, even if any subsequent assertion fails.
        if not hasattr(self, "initial"):
            super().close()

    def seed(self, address, data):
        entry = (address, len(data), digest(data))
        if not self.recovered:
            super().seed(address, data)
            self.original.append(entry)
        else:
            require(self.original[self.seed_count] == entry, "immutable seed changed")
            require(not self.lib.replay_seed(self.handle, address, data, len(data)), "seed erroneously replaced")
            self.seed_count += 1

    def observe(self, address, size):
        data = super().observe(address, size)
        if not self.recovered:
            self.previous_reads.append((address, size))
        (self.restored if self.recovered else self.raw).extend(data)
        return data

    def visible(self):
        require(len(self.previous_reads) == 19, "incomplete previous position")
        return sum(self.lib.replay_observe(self.handle, a, self.result, n) for a, n in self.previous_reads)

    def old_ticket(self):
        return self.lib.replay_ticket(self.handle, 0, 0, *FIRST_STORE)

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        if self.lease == FIRST_STORE:
            require(not load and n == 127 and not offset and local == 0x24000400, "unexpected short STORE")
            self.short = dict(axi=local, source=bytes(m.m.mem_read(local, 128)).hex(),
                              staging=self.result[:n].hex())
        if self.lease == (2, *FIRST_STORE[1:]):
            require(not load and n == 128 and not offset and local == self.short["axi"] and
                    self.result[:n].hex() == self.short["source"], "restored STORE differs")
            self.redone = self.result[:n].hex()

    def ticket(self, m, args):
        if args[2:] != FIRST_STORE:
            return super().ticket(m, args)
        require(not self.recovered and m.node == 0, "old epoch returned")
        if args[0] == 1:
            rc = super().ticket(m, args)
            require(not rc and not m.transfers and self.lease == FIRST_STORE, "wrong fault target")
            self.before = fw.Cluster.stats(self)
            m.mode, m.fault_segment = "short", 1
            return rc
        if args[0] == 2:
            # At this point the guest is in the failed release callback.
            # The peer has actually moved 127 bytes. Nothing is published.
            require(not args[1] and self.offset == 127 and self.lease == FIRST_STORE and not m.active,
                    "unexpected commit or incomplete STORE")
            reset = epoch2(self.resets[128])
            code = self.lib.replay_frame(self.handle, reset, len(reset), self.result)
            forged = self.lib.replay_ticket(self.handle, 2, 0, *FIRST_STORE[:3], 62, *FIRST_STORE[4:])
            self.boundary = dict(held=self.lease, reset=code, wrong_generation=forged, observable=self.visible(),
                                 moved=self.offset, before=self.before, during=fw.Cluster.stats(self))
            require(code == -1 and forged == 1 and not self.boundary["observable"] and
                    self.boundary["during"] == dict(self.before, store_bytes=self.before["store_bytes"]+127,
                                                   dma_segments=self.before["dma_segments"]+1),
                    "lease bypass or failed write published")
        return super().ticket(m, args)


    def frame(self, data):
        ep, op = data[5], data[16]
        if not self.recovered:
            if op == 3:
                self.reports[ep] = data
            elif op == 2:
                self.resets[ep] = data
            else:
                self.sequences[ep] = u32(data, 12)
                if ep == 0 and self.sequences[ep] == 1:
                    self.old_request = data
                if ep == 128 and op == 0x82 and self.first_flush is None:
                    self.first_flush = data
            reply = super().frame(data)
            if reply[4] == 255:
                self.failed_store(data, reply)
                raise Interrupted()
            return reply
        if self.frames == 18:
            self.rejected_old_load(data)
        self.transmitted.update(data)
        if op == 3 and ep < 4:
            # The shadow C MCU has not suffered a hardware reset. It still
            # reports epoch 1 while the rebooted M7 must report true IDLE.
            shadow = fw.Cluster.frame(self, data)
            header(data, shadow)
            require(struct.unpack_from("<III", shadow, 28) == (1, 1, 1), "wrong peer history")
            actual = self.mcus[ep].serial.exchange(data)
            self.frames += 1
            self.operations[ep].update([3])
            self.counts["arm_frames"] += 1
            self.shadow.append(shadow.hex())
        else:
            actual = super().frame(data)
        if op in (2, 3):
            self.startup.append([data.hex(), actual.hex()])
            if self.frames == 16:
                self.no_old_values = not self.visible()
                require(self.no_old_values and self.old_ticket() == 1 and self.idle(), "stale DDR after epoch change")
        if ep == 128 and u32(data, 12) == 134:
            require(data == epoch2(self.flush_request) and actual[4] == 0x81, "restored FLUSH failed")
            self.successful_flush = [data.hex(), actual.hex()]
        return actual

    def rejected_old_load(self, incoming):
        # A fresh, fully valid epoch-2 window exists for *exactly* these
        # sequence, length and generation fields. Only the epoch is stale.
        require(incoming == epoch2(self.old_request) and incoming[16] == 16 and
                struct.unpack_from("<III", incoming, 24) == (0, 1, 32), "old LOAD no longer comparable")
        m = self.mcus[0]

        def snapshot():
            return (fw.Cluster.stats(self), m.state(), m.serial.retained()[".valid"], self.digest.digest(),
                    m.serial.calls["lab_decide"], m.serial.calls["HAL_OSPI_Command"])

        before = snapshot()
        reply = m.serial.exchange(self.old_request)
        header(self.old_request, reply)
        # Separately isolate epoch and generation checks in the C peer.
        probes = [self.lib.replay_ticket(self.handle, 0, 0, epoch, 1, 0, generation, 32, 0, 1)
                  for epoch, generation in ((2, 1), (1, 1), (2, 2), (2, 1))]
        require(probes == [0, 1, 1, 0] and reply[4] == 255 and before == snapshot() and
                struct.unpack_from("<HHII", reply, 16) == (3, 65535, 0, 1), "stale LOAD changed a live window")
        self.rejected = dict(incoming=incoming.hex(), old=self.old_request.hex(), reply=reply.hex(),
                             ticket_probes=probes, extra_uart_rx=len(incoming), extra_uart_tx=len(reply))

    def failed_store(self, data, reply):
        m = self.mcus[0]
        header(data, reply)
        require(data[5] == 0 and data[16:-4:32] == bytes((43, 17)) and u32(data, 12) == 61 and
                struct.unpack_from("<HHII", reply, 16) == (14, 1, 1, 4) and len(self.raw) == 1792 and
                not self.pending and not self.lease and not self.idle() and not self.visible(), "wrong partial failure")
        def snapshot():
            return dict(state=m.state(), pools=m.serial.retained()[".valid"], stats=fw.Cluster.stats(self),
                        ops=m.serial.calls["fw_kernel"], submitted=m.serial.calls["HAL_OSPI_Command"])
        before = snapshot()
        retry = m.serial.exchange(data)
        # Same sequence-zero RESET is stale here. It must not clear the
        # cached error, purge the poisoned window or restore access to DDR.
        repeat = m.serial.exchange(self.resets[0])
        header(self.resets[0], repeat)
        require(retry == m.serial.exchange(data) == reply and repeat[4] == 255 and
                struct.unpack_from("<HHII", repeat, 16) == (3, 65535, 0, 62) and
                self.old_ticket() == 1 and not self.visible() and not self.idle() and before == snapshot(),
                "same-epoch retry accepted or published")
        # Use the earlier real STORE destination. This is precisely the
        # command the successful rerun must produce at this point.
        self.sequences[128] += 1
        self.flush_request = replace(replace(self.first_flush, 12, self.sequences[128]), 24, 61)
        rejected = fw.Cluster.frame(self, self.flush_request)
        header(self.flush_request, rejected)
        require(rejected[4] == 255 and struct.unpack_from("<HHII", rejected, 16) == (11, 0, 0, 0)
                and before == snapshot() and not self.visible(), "poisoned window was flushed")
        self.boundary.update(flush=self.flush_request.hex(), refused=rejected.hex(), request=data.hex(), error=reply.hex(), retry=retry.hex(), old_reset=repeat.hex(),
                             partial=self.short, old_reset_request=self.resets[0].hex(), after=before, prefix_sha256=digest(self.raw))

    def joined_handles(self):
        require(self.handle == self.initial[0] and
                all(x.m is saved for x, saved in zip(self.mcus, self.initial[1])), "replaced machine")

    def joined(self, *args):
        require(self.recovered and (not args or args[1:] == self.plan), "changed plan")
        self.joined_handles()
        return self

    def eligible(self):
        return all(hasattr(m.serial, "history") and m.authorization is None and not any(m.state())
                   and m.serial.boots[0]["reason"] == "after_short_store" for m in self.mcus)

    def restart(self):
        require(self.boundary and not self.eligible() and not self.idle() and not self.lease and not self.pending,
                "bad pre-reset state")
        self.baseline = fw.Cluster.stats(self)
        self.initial_ops = [dict(n) for n in self.operations]
        self.shadow, self.startup, self.ready = [], [], [self.eligible()]
        for m in self.mcus:
            previous = m.bound
            m.reboot("after_short_store")
            require(m.bound == previous and not m.instructions and not m.active and
                    self.baseline == fw.Cluster.stats(self) and not self.visible(), "peer or binding changed")
            m.movement, m.mdma_digest = Counter(), sha256()
            self.ready.append(self.eligible())
        require(self.ready == [False]*4+[True] and not self.idle(), "partial reboot admitted")
        self.recovered = True
        self.counts, self.frames, self.digest = Counter(), 0, sha256()
        self.operations = [Counter() for _ in range(4)]


    def idle(self):
        if not self.recovered:
            return super().idle()
        if not fw.Cluster.idle(self) or self.lease is not None or self.pending:
            return False
        # The C fabric zeroes traffic on RESET but counts commits and
        # segments over the lifetime of the peer. Check both totals.
        commits = segments = 0
        for m in self.mcus:
            s = m.state()
            if (m.serial.words()[3] or m.serial.words()[5:] != (s[11], 0) or s[0] != s[1] or s[2] or
                    s[3]+s[4] != s[7] or s[7] != s[8] or s[9] or s[10] == 4 or any(s[12:16]) or
                    any(s[17:]) or m.isolated or m.active):
                return False
            commits += s[0]
            segments += s[7]
        stats = fw.Cluster.stats(self)
        return (commits == stats["dma_commits"]-self.baseline["dma_commits"] == self.counts["arm_commits"] and
                segments == stats["dma_segments"]-self.baseline["dma_segments"] == self.counts["arm_segments"] and
                stats["load_bytes"] == self.counts["arm_read_bytes"] and
                stats["store_bytes"] == self.counts["arm_write_bytes"])


class Wire(controller.Probe):
    def frame(self, request):
        return super().frame(request if request[16] == 3 else epoch2(request))


class Oracle(fw.Tape):
    """Bind generated expectations to wire epoch 2, preserving actual replies and every Tape check."""
    def record(self, line):
        rec = fw.decode(line)
        if not rec["command"].startswith(("R ", "W ")):
            frame = bytes.fromhex(rec["command"])
            expected = bytes.fromhex(rec["expected"])
            header(frame, expected)
            if frame[16] == 3:
                ep = frame[5]
                if ep >= 128:
                    require(struct.unpack_from("<III", expected, 28) == (0, 0, 0), "unexpected initial state")
                    expected = replace(expected, 28, 1, 1, 1+self.cluster.cluster.sequences[ep])
            else:
                expected = epoch2(expected)
            rec["expected"] = expected.hex()
            line = json.dumps(rec).encode()
        super().record(line)

def fail_once(args):
    sessions = []

    def setup(*values):
        require(not sessions, "second allocation")
        sessions.append(Recovering(*values))
        return sessions[0]

    try:
        controller.execute(*args, setup)
        raise ValueError("failed to interrupt the STORE")
    except Interrupted:
        cpu, = sessions
        return cpu
    except BaseException:
        for cpu in sessions:
            fw.Cluster.close(cpu)
        raise


def protocol_only(args):
    """Distinct control cluster. Deliver legal RESETs, no modeled CPU or peripheral reset."""
    x = fail_once(args)
    try:
        def observe():
            return [dict(node=m.node, starts=m.serial.starts, grant_installed=m.authorization is not None,
                         diagnostic=m.serial.words(), state=m.state(), boot=m.serial.boots[0],
                         registers=m.serial.registers, calls=dict(m.serial.calls), irq=dict(m.serial.irq_calls),
                         received=m.serial.received, frames=m.serial.frames, pools=m.serial.retained(),
                         memory=m.serial.proof()) for m in x.mcus]

        rows, before = [], observe()
        for queue in (x.resets, x.reports):
            for ep, data in queue.items():
                cmd = epoch2(data) if queue is x.resets else data
                reply = live.ArmCluster.frame(x, cmd)
                header(cmd, reply)
                require(reply[4] == 129, "RESET or REPORT failed")
                rows.append([cmd.hex(), reply.hex()])
        after = observe()
        x.joined_handles()
        require(not x.idle() and fw.Cluster.idle(x) and not x.visible(), "missing protocol-only counterexample")
        return dict(before=before, after=after, replies=rows, cluster_idle=x.idle(), peer_idle=fw.Cluster.idle(x),
                    vector_restarted=x.eligible(), published=x.visible(), totals=fw.Cluster.stats(x),
                    boundary=x.boundary, kernels_after_reset=sum(b["calls"]["fw_kernel"]-a["calls"]["fw_kernel"]
                                                                  for a, b in zip(before, after)))
    finally:
        fw.Cluster.close(x)


def main():
    boot.check_guard()
    live.check_double()
    boot.xe.Trace = AcrossReset
    live.Console, live.Processor = Reused, boot.xe.Measured
    base = live.BASE
    cfg = json.loads((base/"config.json").read_bytes())
    require((cfg["model"], cfg["precision"], cfg["schedule"]) == ("tiny-dense", "w4a8", "paired"),
            "wrong recovery profile")
    args = base/"siant-feedback-engine", None, cfg, live.load_driver(base/"peer.so")
    with redirect_stdout(sys.stderr):
        control = protocol_only(args)
        x = fail_once(args)
    try:
        with redirect_stdout(sys.stderr):
            require(control["boundary"] == x.boundary, "different fault inputs or effects")
            x.restart()
            # Local bindings in this disposable interpreter only. The
            # generator, Probe, CRC checks and Tape remain the reference.
            original_probe, original_tape = controller.Probe, fw.Tape
            controller.Probe, fw.Tape = Wire, Oracle
            try:
                arm = controller.execute(*args, x.joined)
            finally:
                controller.Probe, fw.Tape = original_probe, original_tape
            x.joined()
            require(x.seed_count == len(x.original) and x.idle(), "missing seeds or uncommitted result")
            require(x.successful_flush and x.restored.startswith(x.raw) and len(x.restored) == 8960, "invalid restored prefix")
            c = live.run(args[3], cfg, False)
            require(bytes.fromhex(c.pop("raw")) == x.restored, "cold C differs after recovery")
        print(json.dumps(dict(arm=arm, c=c, raw=x.restored.hex(), protocol_only=control,
                              boot_log=[m.serial.history for m in x.mcus],
                              rejected=x.rejected, completed=x.redone, successful_flush=x.successful_flush,
                              boundary=x.boundary, shadow=x.shadow, previous_ops=x.initial_ops, ready=x.ready,
                              no_old_values=x.no_old_values, startup=x.startup, sequences=x.sequences,
                              seed_count=x.seed_count, wire_requests_sha256=x.transmitted.hexdigest()), allow_nan=False))
    finally:
        fw.Cluster.close(x)


if __name__ == "__main__":
    main()
