"""One isolated experimental prefill. No later prompt, reference bytes or board I/O."""
from collections import Counter
from contextlib import redirect_stdout
from hashlib import sha256
from pathlib import Path
import json
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zlib import crc32

sys.path[:0] = ["/", "/fixtures"]
import auto19_model as boot
import firmware_feedback as feedback
from firmware_feedback import fw, require

BASE = boot.live.BASE
ENGINE = BASE/"siant-packed-feedback"
IMAGE = BASE/"weights.bin"
STARTUP = 16


class Observed(boot.GuestCluster):
    """Tie each actual AXI write to a live ticket and a completed PREFETCH."""
    def __init__(self, *args):
        self.loads = [Counter() for _ in range(4)]
        self.first = [[] for _ in range(4)]
        self.ready, self.declared, self.current = {}, {}, None
        self.copies = []
        super().__init__(*args, fault=None)

    def frame(self, data):
        ep = data[5]
        ops = list(range(16, len(data)-4, 32))
        if ep < 4:
            require(not self.declared, "unmatched earlier MCU LOAD")
            for at in ops:
                op = data[at]
                if op in (0x10, 0x14):
                    dst, w, gen, n = struct.unpack_from("<4I", data, at+4)
                    require(w not in self.declared and w % 4 == ep, "aliased local window")
                    self.declared[w] = (op, dst, gen, n)
        reply = super().frame(data)
        require(reply[4] == 0x81 and not self.declared and self.current is None,
                "LOAD declaration, reply or completion differs")
        if ep >= 128:
            for at in ops:
                if data[at] == 0x80:
                    w, gen, src, n = struct.unpack_from("<IIQI", data, at+4)
                    require(w not in self.ready and w % 4 == ep-128, "busy or wrong PREFETCH")
                    self.ready[w] = (gen, src, n)
        return reply

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        if not load:
            return
        _, seq, w, gen, total, node, _ = self.lease
        if offset == 0:
            require(self.current is None and w in self.declared and w in self.ready, "unannounced load")
            begin, src, count = self.ready.pop(w)
            op, logical, wanted, size = self.declared.pop(w)
            require(begin == wanted == gen and count == size == total and
                    0x01000000 <= logical <= 0x01040000-total and logical+0x23000000 == local,
                    "PREFETCH, MCU operand or physical address mismatch")
            self.current = (self.lease, [node, seq, w, gen, op, src, logical, local, total], sha256())
            self.loads[node][total] += 1
        lease, copy, digest = self.current
        require(lease == self.lease and local == copy[7]+offset and n == min(4096, total-offset) and
                m.transfers[-1] == (True, local, w*65536+offset, n), "wrong OCTOSPI interval")
        actual = bytes(m.m.mem_read(local, n))
        require(actual == self.result[:n], "AXI differs from window")
        digest.update(actual)
        if total == 41472 and seq == (5 if node == 0 else 1):
            self.first[node].append(dict(size=n, local=local, ospi=w*65536+offset, sha256=sha256(actual).hexdigest()))
        if offset+n == total:
            self.copies.append(copy+[digest.hexdigest()])
            self.current = None

    def stats(self):
        require(not self.ready and not self.declared and self.current is None, "incomplete transfers")
        stats = super().stats()
        for node, row in enumerate(stats["hal19"]["nodes"]):
            row["load_sizes"] = dict(self.loads[node])
            row["first_weight_segments"] = self.first[node]
        stats["loads"] = self.copies
        return stats


class ShortRead(RuntimeError):
    """An actual guest error ends the experimental session early."""


class ShortLast(boot.GuestCluster):
    """One missing byte in the eleventh DMA segment of node 0's first packed weight."""
    target = (1, 5, 4, 3, 41472, 0, 1)
    axis = 0x24000000

    def __init__(self, *args):
        super().__init__(*args, fault=None)
        self.counts_at_issue = self.saved = None
        self.sizes = []

    def ticket(self, m, args):
        rc = super().ticket(m, args)
        if not rc and args[0] == 1 and tuple(args[2:]) == self.target:
            require(self.counts_at_issue is None and self.pending[0][1] == self.axis, "wrong fault address")
            self.saved = m.m.mem_read(self.axis+41471, 1)[0]
            self.counts_at_issue = fw.Cluster.stats(self)
            self.kernels = m.serial.calls["fw_kernel"]
            m.mode, m.fault_segment = "short", len(m.transfers)+11
        return rc

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        if self.lease == self.target:
            require(local == self.axis+offset and n == min(4096, 41471-offset), "wrong truncation")
            self.sizes.append(n)

    def frame(self, data):
        reply = super().frame(data)
        if self.counts_at_issue is None:
            return reply
        m = self.mcus[0]
        code, index, done, detail = struct.unpack_from("<HHII", reply, 16)
        require(data[5] == 0 and data[16:-4:32] == bytes([0x10, 0x10, 0x2a]) and
                len(reply) == 52 and reply[:4] == data[:4] and reply[4:6] == bytes([255, 0]) and
                reply[8:16] == data[8:16] and crc32(reply[:-4]) == int.from_bytes(reply[-4:], "little")
                and (code, index, done, detail) == (14, 1, 1, 4), "wrong failed command")
        def snapshot():
            return dict(peer=fw.Cluster.stats(self), state=m.state(), memory=m.serial.retained(),
                        kernels=m.serial.calls["fw_kernel"], ospi=m.serial.calls["HAL_OSPI_Command"],
                        decisions=m.serial.calls["lab_decide"], transfer=self.digest.hexdigest())
        before = snapshot()
        baseline = self.counts_at_issue
        valid = bytes(m.m.mem_read(m.sym["aximap"], 41472//8))
        actual = bytes(m.m.mem_read(self.axis, 41472))
        require(not self.lease and not self.pending and self.sizes == [4096]*10+[511] and
                self.offset == 41471 and actual[-1] == self.saved and not any(valid) and
                self.kernels == before["kernels"] and before["peer"] ==
                dict(baseline, dma_segments=baseline["dma_segments"]+11, load_bytes=baseline["load_bytes"]+41471),
                "failed weight was used, committed or marked valid")
        stale = self.lib.replay_ticket(self.handle, 0, 0, *self.target)
        require(stale == 1 and not fw.Cluster.idle(self), "poisoned window became ready")
        # A real UART retry necessarily writes the circular receive buffer.
        # Predict its exact new bytes, then compare all other retained memory.
        ring = bytearray(m.serial.section(".dma_rx"))
        cursor, received = m.serial.cursor, m.serial.received
        for i, byte in enumerate(data):
            ring[(cursor+i) % len(ring)] = byte
        retry = m.serial.exchange(data)
        after = snapshot()
        original_rx = before["memory"].pop(".dma_rx")
        replay_rx = after["memory"].pop(".dma_rx")
        require(retry == reply and before == after and m.serial.received == received+len(data)
                and m.serial.cursor == (cursor+len(data)) % len(ring)
                and replay_rx == sha256(ring).hexdigest(), "repeat changed failed transfer")
        raise ShortRead(dict(request=data.hex(), reply=reply.hex(), retry=retry.hex(), segments=self.sizes,
                             code=code, index=index, completed=done, detail=detail, before=baseline, after=before,
                             rx=dict(cursor=cursor, received=received, bytes=len(data),
                                     before_sha256=original_rx, after_sha256=replay_rx),
                             valid_bytes=0, validity_sha256=sha256(valid).hexdigest(), stale_probe=stale,
                             lease_released=True, prefix_sha256=sha256(actual[:-1]).hexdigest(),
                             last_before=self.saved, last_after=actual[-1]))


class Traffic(feedback.Probe):
    def __init__(self, cluster, address):
        super().__init__(cluster, address, 49152)
        self.raw = bytearray()
        self.requests, self.answers = sha256(), sha256()
        self.opcodes = [Counter() for _ in range(4)]
        self.loads = [Counter() for _ in range(4)]
        self.first = [None]*4
        self.start_packets = [0]*4

    def observe(self, address, size):
        raw = super().observe(address, size)
        self.raw.extend(raw)
        return raw

    def frame(self, data):
        reply = super().frame(data)
        if not self.running:
            return reply
        self.requests.update(data)
        self.answers.update(reply)
        node = data[5]
        if node < 4:
            opcodes = data[16:-4:32]
            self.opcodes[node].update(opcodes)
            for i, op in enumerate(opcodes):
                if op in (0x10, 0x14):
                    n = struct.unpack_from("<I", data, 32+32*i)[0]
                    self.loads[node][n] += 1
            if opcodes == bytes([0x10, 0x10, 0x2a]):
                local, w, g, n = struct.unpack_from("<4I", data, 52)
                if local == 0x01000000:
                    self.start_packets[node] += 1
                    if self.first[node] is None:
                        self.first[node] = dict(request=data.hex(), reply=reply.hex(),
                                                seq=int.from_bytes(data[12:16], "little"),
                                                local=local, window=w, generation=g, bytes=n)
        return reply


def stream(proc, directory, driver, cluster):
    ready = fw.decode(feedback.line(proc.stdout))
    layout, signature = fw.read_config(directory/"layout.json")
    address = fw.number(ready["logits_address"])
    require(ready == dict(stream="ready", model_id=feedback.MODEL, precision="w4a8", schedule="paired",
                          norm_policy="stream", locals=ready["locals"], vocab=49152, logits_address=address),
            "wrong experimental engine profile")
    require(layout["nodes"] == 4 and layout["windows"] == 8 and layout["window_bytes"] == 65536
            and address+49152*4 <= fw.number(layout["ddr_bytes"], 1 << 30)
            and layout["objects"].count(dict(offset=address, bytes=49152*4, writable=True)) == 1,
            "wrong paired layout")
    peer = cluster(driver, layout, ready["locals"])
    try:
        probe = Traffic(peer, address)
        out = dict(commands=0, frames=0, workload_batches=0, seed_bytes=0,
                   checkpoints=0, checkpoint_bytes=0, positions=0, layout_sha256=signature)
        tape = fw.Tape(ready, layout, out, driver, lambda *_: probe)
        digest = sha256()
        feedback.exchange(proc, tape, digest, stream="seeded")
        require(out["frames"] == tape.startup == STARTUP and out["seed_bytes"] > 0
                and not out["positions"], "bad REPORT/RESET or image seed")
        probe.begin()
        feedback.submit(proc, "prefill 504")
        feedback.exchange(proc, tape, digest, stream="position", input_id=504, phase="prefill")
        step = probe.finish()
        require(out["positions"] == 1 and out["workload_batches"] > 0 and tape.last_kind == "R", "no prefill")
        feedback.submit(proc, "stop")
        proc.stdin.close()
        done = fw.decode(feedback.line(proc.stdout))
        require(done == dict(stream="done", positions=1) and type(done["positions"]) is int and
                not proc.stdout.read(1) and proc.wait() == 0 and peer.idle(), "unfinished prefill or child")
        out.update(step=step, mcu_bytes=probe.counts(), first_weight=probe.first, start_packets=probe.start_packets,
                   work_requests_sha256=probe.requests.hexdigest(), work_replies_sha256=probe.answers.hexdigest(),
                   replay_sha256=digest.hexdigest(), replies_sha256=tape.replies.hexdigest(),
                   checkpoints_sha256=tape.checkpoints.hexdigest(), workload_by_endpoint=tape.sequences,
                   operations=[dict(row) for row in probe.opcodes], loads=[dict(row) for row in probe.loads])
        return dict(common=out, observations=peer.stats()), bytes(probe.raw)
    finally:
        peer.close()


def run(driver, cluster):
    args = [ENGINE, "smollm2", "w4a8", "paired", "stream", IMAGE]
    with TemporaryDirectory(prefix="packed-w4-") as temp, \
            subprocess.Popen(args, cwd=temp, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            return stream(proc, Path(temp), driver, cluster)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def main():
    cfg = fw.decode((BASE/"config.json").read_bytes())
    engine = sha256(ENGINE.read_bytes()).hexdigest()
    require(engine in {"1b59b75ebf55754e1a5d64eed708fb4414c9fb578cba0cc096597ccdd3ce9274",
                       "0218247979a3ba5857d687eb9118e61b7ce99196738311d5f6799831d1449271"} and
            cfg == dict(model="smollm2", precision="w4a8", schedule="paired", mode="packed_first",
                        image_sha256="5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c",
                        engine_sha256=engine), "unapproved packed profile")
    image = sha256()
    with IMAGE.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            image.update(block)
    require(image.hexdigest() == cfg["image_sha256"], "changed packed image")
    boot.check_guard()
    boot.live.check_double()
    boot.live.Console, boot.live.Processor = boot.Linked, boot.xe.Measured
    driver = fw.load_driver(BASE/"peer.so")
    with redirect_stdout(sys.stderr):
        host, baseline = run(driver, fw.Cluster)
        arm, actual = run(driver, Observed)
        require(actual == baseline and arm["common"] == host["common"], "experimental C/M7 runs differ")
        try:
            run(driver, ShortLast)
        except ShortRead as failed:
            fault = failed.args[0]
        else:
            raise ValueError("last DMA fault did not abort")
    print(json.dumps(dict(c=host, arm=arm, raw=actual.hex(), fault=fault), allow_nan=False))


if __name__ == "__main__":
    main()
