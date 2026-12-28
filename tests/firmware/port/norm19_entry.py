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

from unicorn.arm_const import UC_ARM_REG_R2

BASE = boot.live.BASE
ENGINE = BASE/"siant-norm-feedback"
IMAGE = BASE/"weights.bin"
STARTUP = 16
SITES = [9] + [175+288*(j//2)+128*(j%2) for j in range(60)]
SELECT = set(range(1, 5)) | {i for b in SITES for i in range(b-4, b+2)}
OBSERVE = {i for b in SITES for i in (b-3, b+1)}
X, G, Y = 16907392, 16913536, 16919680
SIZE, STRIDE = 2304, 6144
AXI = 0x23000000  # add to each logical bank-1 address


def digest(data):
    return sha256(data).hexdigest()


class Board(boot.Linked):
    """Inspect the actual Thumb call. Never change arguments or CPU state."""
    watch = None

    def called(self, m, addr, size, name):
        super().called(m, addr, size, name)
        if name != "fw_kernel" or self.watch is None:
            return
        item = self.watch
        # The 8-byte fw_check uses the hidden result pointer. R1 is the
        # endpoint and R2 points to the decoded 32-byte fw_instruction.
        ins = bytes(m.mem_read(m.reg_read(UC_ARM_REG_R2), 32))
        require(not item.get("pc") and addr == self.sym["fw_kernel"] & ~1 and
                ins == item["instruction"], "wrong RMSNORM dispatch")
        src = struct.unpack_from("<I", ins, 8)[0]
        for at in (src, G):
            valid = m.mem_read(self.sym["aximap"]+(at-0x1000000)//8, SIZE//8)
            require(all(b == 255 for b in valid), "invalid RMSNORM input")
        item.update(pc=addr, source=src, input=digest(m.mem_read(AXI+src, SIZE)),
                    gain=digest(m.mem_read(AXI+G, SIZE)), ordinal=self.calls["fw_kernel"])


class Observed(boot.GuestCluster):
    def __init__(self, *args):
        super().__init__(*args, fault=None)
        self.copies, self.kernels, self.snapshots = [], [], []

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        i = self.frames-STARTUP
        if i in SELECT:
            epoch, seq, w, g, total, node, direction = self.lease
            require(not node and not m.node and epoch == 1 and w == window and not offset
                    and total == n and m.transfers[-1] == (bool(load), local, 65536*w, n),
                    "unexpected MDMA descriptor")
            self.copies.append([i, seq, w, g, direction, local, 65536*w, n, digest(self.result[:n])])

    def frame(self, data):
        i = self.frames-STARTUP+1
        if i not in SITES:
            return super().frame(data)
        src = X if i == 9 else Y
        m = self.mcus[0]
        require(data[5] == 0 and data[16:-4:32] == b"\x10\x26\x11" and m.serial.watch is None,
                "wrong normalization frame")

        def guards():
            # Only the first 576 floats of G and Y can change.
            return [digest(m.m.mem_read(AXI+base+skip, STRIDE-skip))
                    for base, skip in ((X, 0), (G, SIZE), (Y, SIZE))]
        before = guards()
        original = digest(m.m.mem_read(AXI+src, SIZE))
        m.serial.watch = item = dict(batch=i, instruction=data[48:80])
        reply = super().frame(data)
        m.serial.watch = None
        require(before == guards() and original == item["input"] and
                item["source"] == src and digest(m.m.mem_read(AXI+G, SIZE)) == item["gain"],
                "changed residual, gain or guard bytes")
        item.update(guards=before, output=digest(m.m.mem_read(AXI+Y, SIZE)),
                    instruction=item["instruction"].hex())
        self.kernels.append(item)
        if len(self.kernels) in (1, 21, 41, 61):
            print(f"observed RMSNORM {len(self.kernels)}/61 at work frame {i}", file=sys.stderr, flush=True)
        return reply

    def boundary(self):
        return dict(peer=fw.Cluster.stats(self), transfer=self.digest.hexdigest(),
                    counts=dict(self.counts), frames=self.frames,
                    nodes=[[m.serial.ticks, m.serial.frames, m.serial.received, m.serial.pc(),
                            dict(m.serial.calls), dict(m.serial.irq_calls)] for m in self.mcus])

    def stats(self):
        return dict(super().stats(), copies=self.copies, norms=self.kernels, probes=self.snapshots)


class Rejected(RuntimeError):
    pass


class PartialAlias(Observed):
    """Shift just the destination of the first in-place norm. Stop on the real error."""

    def frame(self, data):
        if self.frames-STARTUP+1 != SITES[1]:
            return super().frame(data)
        require(data[5] == 0 and struct.unpack_from("<II", data, 52) == (Y, Y), "wrong fault site")
        wrong = bytearray(data[:-4])
        struct.pack_into("<I", wrong, 52, Y+4)
        sent = bytes(wrong)+struct.pack("<I", crc32(wrong))
        m = self.mcus[0]

        def state():
            memory = m.serial.retained()
            return dict(memory={k: memory[k] for k in (".axi_pool", ".dtcm_pool", ".valid")},
                        fabric=fw.Cluster.stats(self), kernels=m.serial.calls["fw_kernel"],
                        commands=m.serial.calls["HAL_OSPI_Command"], decisions=m.serial.calls["lab_decide"],
                        probes=self.counts["arm_probes"],
                        transport=self.digest.hexdigest())
        initial = state()
        calls = m.serial.calls["board_send"]
        response = boot.GuestCluster.frame(self, sent)
        require(len(response) == 52 and response[:4] == sent[:4] and response[4:6] == bytes([255, 0])
                and response[8:16] == sent[8:16] and crc32(response[:-4]) == int.from_bytes(response[-4:], "little")
                and struct.unpack_from("<HHII", response, 16) == (10, 1, 0, Y+4),
                "wrong partial-alias reply " + response.hex())
        # The one preceding LOAD performs a non-consuming window probe.
        checked = dict(initial, probes=initial["probes"]+1, decisions=initial["decisions"]+1)
        require(checked == state() and not self.lease, "partial-alias preflight side effect")
        retry = m.serial.exchange(sent)
        require(response == retry and state() == checked and m.serial.calls["board_send"] == calls+2 and
                not fw.Cluster.idle(self) and not self.lib.replay_observe(self.handle, 159165440, self.result, SIZE),
                "alias replay or pending output became visible")
        raise Rejected(dict(batch=SITES[1], original=data.hex(), request=sent.hex(), reply=response.hex(),
                            retry=retry.hex(), before=initial, after=state(), idle=False,
                            checkpoint_permitted=False, fresh_session=True))


class Traffic(feedback.Probe):
    def __init__(self, cluster, address):
        super().__init__(cluster, address, 49152)
        self.raw = bytearray()
        self.requests, self.answers = sha256(), sha256()
        self.opcodes = [Counter() for _ in range(4)]
        self.loads = [Counter() for _ in range(4)]
        self.frames = 0
        self.selected, self.published = [], []
        self.window = bytearray()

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
        self.frames += 1
        if self.frames in SELECT:
            self.selected.append([self.frames, data.hex(), reply.hex()])
        if self.frames in OBSERVE:
            require(data[5] == 128 and data[16] == 130 and self.cluster.idle(),
                    f"not quiescent after flush {self.frames}")
            address = struct.unpack_from("<Q", data, 28)[0]
            arm = isinstance(self.cluster, Observed)
            old = self.cluster.boundary() if arm else self.cluster.stats()
            raw = self.cluster.observe(address, SIZE)
            new = self.cluster.boundary() if arm else self.cluster.stats()
            require(old == new, "diagnostic read changed live counters")
            if arm:
                self.cluster.snapshots.append([self.frames, old["frames"], [n[0] for n in old["nodes"]],
                                               digest(json.dumps(old, sort_keys=True).encode())])
            self.published.append([self.frames, address, digest(raw)])
            self.window.extend(raw)
        return reply


def stream(proc, directory, driver, cluster):
    ready = fw.decode(feedback.line(proc.stdout))
    layout, signature = fw.read_config(directory/"layout.json")
    address = fw.number(ready["logits_address"])
    require(ready == dict(stream="ready", model_id=feedback.MODEL, precision="w8a8", schedule="paired",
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
        out.update(step=step, mcu_bytes=probe.counts(), path=probe.selected, published=probe.published,
                   work_requests_sha256=probe.requests.hexdigest(), work_replies_sha256=probe.answers.hexdigest(),
                   replay_sha256=digest.hexdigest(), replies_sha256=tape.replies.hexdigest(),
                   checkpoints_sha256=tape.checkpoints.hexdigest(), workload_by_endpoint=tape.sequences,
                   operations=[dict(row) for row in probe.opcodes], loads=[dict(row) for row in probe.loads])
        return dict(common=out, observations=peer.stats()), bytes(probe.raw), bytes(probe.window)
    finally:
        peer.close()


def run(driver, cluster):
    args = [ENGINE, "smollm2", "w8a8", "paired", "stream", IMAGE]
    with TemporaryDirectory(prefix="norm-w8-") as temp, \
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
    require(engine in {"5d4c362dc613bc1c8768829e302570d021228e6da68cb63b8f3e5e14bd6f15f0",
                       "ab0c3522df3e323b6825c06938fd45148f895425f678b7db2b52361ef5c0e168"} and
            cfg == dict(model="smollm2", precision="w8a8", schedule="paired", mode="norm_first",
                        image_sha256="4a6089732f84f0c8a6ecebe06d1a74fb2a2cb5fccacc6de405dad23ba19dbd70",
                        engine_sha256=engine), "unapproved norm profile")
    image = sha256()
    with IMAGE.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            image.update(block)
    require(image.hexdigest() == cfg["image_sha256"], "changed norm image")
    boot.check_guard()
    boot.live.check_double()
    boot.live.Console, boot.live.Processor = Board, boot.xe.Measured
    driver = fw.load_driver(BASE/"peer.so")
    with redirect_stdout(sys.stderr):
        host, baseline, reference = run(driver, fw.Cluster)
        print("C first position complete", file=sys.stderr, flush=True)
        arm, actual, published = run(driver, Observed)
        require(published == reference and actual == baseline and arm["common"] == host["common"],
                "experimental C/M7 runs differ")
        print("M7 first position complete", file=sys.stderr, flush=True)
        try:
            run(driver, PartialAlias)
        except Rejected as rejected:
            fault = rejected.args[0]
        else:
            raise ValueError("partial alias accepted")
    print(json.dumps(dict(c=host, arm=arm, raw=actual.hex(), windows=published.hex(), fault=fault),
                     separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
