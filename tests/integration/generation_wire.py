"""Post-run reconstruction of byte-level transcripts for the pinned decoder.

No model, HAL, C firmware, manager, sampler or simulator library is imported.
The only executable is a locally built *planner*. Feed it the IDs already
consumed by the historical Full run, parse every request, and independently
construct the one success reply allowed by the ISA on this path. To avoid
circular verification, never run this code in a numerical worker.
"""
from binascii import unhexlify
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import signal
import struct
import subprocess
from tempfile import TemporaryDirectory
from zlib import crc32

import resume_accounting as acc
import resume_reference as ref

need, equal = ref.need, acc.equal
ROUTES = tuple(i+j for i in range(4) for j in (0, 128))
HEADER = struct.Struct("<5sBHII")
CRC = struct.Struct("<I")
REQUEST = b"SA\x00\x01\x01"
REPLY = b"SA\x00\x01\x81"
SUCCESS = struct.Struct("<HH7I")
FIELDS = ("request_sha256", "replies_sha256", "frames", "request_bytes", "reply_bytes")


def frame(packet):
    return packet+CRC.pack(crc32(packet))


def acknowledge(ep, epoch, seq, count, a=0, b=0):
    body = SUCCESS.pack(0, 0xffff, count, 0, 0, 0, 0, a, b)
    return frame(HEADER.pack(REPLY, ep, 1, epoch, seq)+body)


class Ledger:
    def __init__(self):
        self.tx, self.rx = sha256(), sha256()
        self.frames = self.size = 0

    def add(self, request, answer):
        self.tx.update(request)
        self.rx.update(answer)
        self.frames += 1
        self.size += len(request)

    def phase(self):
        return dict(request_sha256=self.tx.hexdigest(), replies_sha256=self.rx.hexdigest(),
                    frames=self.frames, request_bytes=self.size, reply_bytes=52*self.frames)


def opening(ledger):
    # REPORT carries each endpoint's memory limits. RESET is in the next epoch.
    for epoch, opcode in enumerate((3, 2)):
        for ep in ROUTES:
            raw = HEADER.pack(REQUEST, ep, 1, epoch, 0) + bytes([opcode]) + bytes(31)
            cap = (8, 65536) if ep >= 128 else (262144, 98304)
            ledger.add(frame(raw), acknowledge(ep, epoch, 0, 1, *(cap if epoch == 0 else (0, 0))))
    start = ledger.phase()
    equal((start["request_sha256"], start["replies_sha256"]), acc.OPENING, "ISA opening")
    return start


def reply(request, sequences):
    """Check one command, updating the endpoint sequence only after all checks."""
    need(52 <= len(request) <= 532, "frame length")
    preamble, ep, n, epoch, seq = HEADER.unpack_from(request)
    need(preamble == REQUEST and ep in sequences and epoch == 1 and seq == sequences[ep]+1,
         "route, epoch or sequence")
    need(1 <= n <= (1 if ep >= 128 else 16) and len(request) == 20+32*n, "instruction count")
    need(crc32(request[:-4]) == CRC.unpack_from(request, len(request)-4)[0], "request CRC")
    if ep >= 128:
        need(request[16] in (128, 129, 130), "unexpected controller operation")
    else:
        need(all(3 < op < 128 for op in request[16:-4:32]), "unexpected MCU operation")
    answer = acknowledge(ep, epoch, seq, n)
    sequences[ep] = seq
    return answer


def marker(stream):
    line = stream.readline((1 << 16)+1)
    need(0 < len(line) <= 1 << 16 and line.startswith(b'{"stream":') and line.endswith(b"\n"),
         "missing or oversized planner marker")
    return ref.decode(line)


def frames(stream, n, seq, page, ledger, trace=None):
    for _ in range(n):
        line = stream.readline(1066)
        need(len(line) <= 1065 and line.endswith(b"\n"), "broken frame boundary")
        request = unhexlify(line[:-1])
        answer = reply(request, seq)
        page.add(request, answer)
        ledger.add(request, answer)
        if trace is not None:
            trace.add(request, answer)


@contextmanager
def child(planner, args):
    """A fresh, bounded local test process. No raw model files are supplied."""
    def expired(_number, _stack):
        raise TimeoutError("planner replay timed out")

    with TemporaryDirectory() as tmp:
        with subprocess.Popen([planner, *args], cwd=tmp, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env={"LC_ALL": "C"}, close_fds=True) as proc:
            previous = signal.signal(signal.SIGALRM, expired)
            try:
                signal.alarm(600)
                yield proc, Path(tmp)/"layout.json"
                need(not proc.stdout.read(1) and proc.wait(timeout=10) == 0, "unclean planner exit")
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, previous)
                if proc.poll() is None:
                    proc.kill()


def submit(proc, command):
    proc.stdin.write((command+"\n").encode("ascii"))
    proc.stdin.flush()


def reconstruct(planner, host, past, count, interval=None, *, trace=None):
    """A None interval starts a new cluster and restores only the given prefix."""
    segment = interval is None
    if segment:
        ref.interval(past, count)
    else:
        need(type(past) is int and past == 0 and type(count) is int and 1 <= count <= ref.LIMIT
             and type(interval) is int and interval in (8, 16), "invalid live span")
    args = [host["precision"], host["schedule"], *([str(past)] if segment else []), str(count)]
    seq = dict.fromkeys(ROUTES, 0)
    ledger, page = Ledger(), Ledger()
    phases = dict(startup=opening(ledger))
    pages = []
    first = past
    end = first+count
    with child(planner, args) as (proc, layout):
        ready = marker(proc.stdout)
        local = ready["locals"]
        equal(ready, dict(stream="ready", precision=host["precision"], schedule=host["schedule"],
                          norm_policy="stream", locals=local), "planner setup")
        need(local and len({item["id"] for item in local}) == len(local), "local object table")
        need(layout.stat().st_size < 2 << 20 and ref.digest(layout.read_bytes()) == host["layout_sha256"],
             "layout changed")
        if segment:
            n = 900*((past+127)//128)
            submit(proc, "restore")
            frames(proc.stdout, n, seq, page, ledger)
            equal(marker(proc.stdout), dict(stream="restored", past=past, frames=n), "restored marker")
            phases["restore"], page = page.phase(), Ledger()
        for i in range(past, end):
            signal.alarm(600)
            token, n = host["input_ids"][i], host["steps"][i]["batches"]
            submit(proc, f"step {token}")
            frames(proc.stdout, n, seq, page, ledger, trace)
            if trace is not None:
                trace.close_step(i)
            equal(marker(proc.stdout), dict(stream="step", frames=n, position=i, input_id=token),
                  f"step marker at {i}")
            if i+1 == end or (not segment and i+1-first == interval):
                phases["decode"] = page.phase()
                pages.append(dict(past=first, count=i+1-first, traffic=phases,
                                  sequences={str(k): v for k, v in seq.items()},
                                  requests_sha256=ledger.tx.hexdigest(), replies_sha256=ledger.rx.hexdigest()))
                first, phases, page = i+1, {}, Ledger()
        submit(proc, "stop")
        proc.stdin.close()
        tag = dict(past=end) if segment else dict(positions=end)
        equal(marker(proc.stdout), dict(stream="done", frames=ledger.frames-16, **tag), "stop marker")
    if not segment and end == ref.LIMIT:
        equal(pages[-1]["replies_sha256"], host["replies_sha256"], "old C replies")
        equal(pages[-1]["sequences"], host["workload_by_endpoint"], "old C sequences")
    return pages


def compare(expected, actual):
    """Only successful raw traffic belongs here. Numerical validation is separate."""
    segment = actual["schema"] == "siant-fw-resume-v1"
    need(segment or actual["schema"] == "siant-fw-steady-snapshot-v1", "unknown report kind")
    need(segment == ("restore" in expected["traffic"]), "unexpected restore")
    ledger = actual if segment else actual["cumulative"]
    equal([actual["past"], actual["count"]], [expected["past"], expected["count"]], "wire coordinates")
    equal(sorted(actual["traffic"]), sorted(expected["traffic"]), "traffic phases")
    for phase, record in expected["traffic"].items():
        equal({k: actual["traffic"][phase][k] for k in FIELDS}, record, f"{phase} wire")
    for key in ("requests_sha256", "replies_sha256"):
        equal(ledger[key], expected[key], "cumulative "+key)
    if not segment:
        equal(ledger["sequences"], expected["sequences"], "continuous sequences")


class Replay:
    """Reuse a post-hoc transcript only for the same inputs, never across schedules."""
    def __init__(self, build):
        self.build = build
        self.planners = {}
        self.traces = {}

    def pages(self, host, name, past, count, interval=None):
        kind = "resume" if interval is None else "steady"
        key = f"{name}/{host['schedule']}/{kind}/{past}/{count}/{interval or 0}"
        identity_fields = dict(image_sha256=host["image_sha256"], layout_sha256=host["layout_sha256"],
                               inputs_sha256=ref.digest(ref.encode(host["input_ids"][past:past+count])))
        if key not in self.traces:
            binary = (self.build/"bin"/f"siant-fw-{kind}-plan").absolute()
            need(binary.is_file() and not binary.is_symlink() and os.access(binary, os.X_OK),
                 "build the local firmware test planners")
            identity = ref.digest(binary.read_bytes())
            equal(self.planners.setdefault(kind, identity), identity, "mixed planner binaries")
            pages = reconstruct(binary, host, past, count, interval)
            equal(ref.digest(binary.read_bytes()), identity, "planner changed during replay")
            self.traces[key] = dict(identity_fields, pages=pages)
        record = self.traces[key]
        equal({k: record[k] for k in identity_fields}, identity_fields, "reused planner inputs")
        return record["pages"]

    def receipt(self, review):
        return dict(schema="siant-hal-wire-review-v1", review_sha256=ref.digest(ref.encode(review)),
                    full_sha256=ref.INDEX, planners=self.planners, traces=self.traces,
                    numerical_run=False, hardware_verified=False, deployable=False, timed=False)
