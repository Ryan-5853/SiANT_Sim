#!/usr/bin/env python3
"""Linux, trusted SiANT source/build only. Host C firmware feedback at 512 positions.

A single SmolLM2 engine receives the current ID only. The controller has no
reference path and no input for future IDs. The short feedback protocol is
neither patched nor used for driving this fixed-length experiment.
"""
import argparse
import contextlib
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import time
import types

sys.dont_write_bytecode = True
MODEL = "HuggingFaceTB/SmolLM2-135M"
REV = "93efa2f097d58c2a74874c7e644dbc9b0cee75a2"
PROMPT = (504, 3575, 282, 4649, 314)
VOCAB = 49152
CAPACITY = 512
SEED_CAP = 20000  # includes 8 REPORT and 8 RESET
BATCH_CAP = 65536
READS, READ_BYTES = 333, 588288
STEP_CAP = BATCH_CAP + READS
TOTAL_CAP = SEED_CAP + CAPACITY * STEP_CAP
CHUNK, LINE = 65536, 135168
COUNTERS = ("positions", "commands", "workload_batches", "seed_bytes", "checkpoint_bytes")
WEIGHTS = {"f32": 538060032, "w8a8": 135439104, "w4a8": 82354944}
CANON = "siant-bf16-v1"
BALANCED = "siant-channel-pow2-v1"
PINS = {
    (CANON, "f32"): "9056f31801140a6c7063b7ae535a19adf6fc5c913be712f3ba5c170c9ae3a694",
    (CANON, "w8a8"): "4a6089732f84f0c8a6ecebe06d1a74fb2a2cb5fccacc6de405dad23ba19dbd70",
    (CANON, "w4a8"): "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c",
    (BALANCED, "w8a8"): "8d3cd85956afd9d41077a799fc4c933df93cf1643c3173fa491273d932b74d7c",
    (BALANCED, "w4a8"): "43d1161aa898153eb8e0f5b739be81dee189b17917accfb5e4c978fb7c2f72d7",
    ("siant-row-fit-v1", "w4a8"): "434b4a81ca10b2a7d13018853d8a252a4d454f20d5334a8e6db5b98634ff5220",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def progress(event, **values):
    print(json.dumps(dict(event=event, **values), separators=(",", ":")), file=sys.stderr, flush=True)


def file_hash(path):
    digest = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def module(path, name, provenance):
    # Use the exact trusted source bytes identified in the report, never cached bytecode.
    data = path.read_bytes()
    provenance[name + "_sha256"] = sha256(data).hexdigest()
    obj = types.ModuleType(name)
    obj.__file__ = str(path)
    sys.modules[name] = obj
    exec(compile(data, str(path), "exec"), obj.__dict__)
    return obj


def modules(source, provenance):
    assets = module(source/"tools/models/siant_image.py", "siant_image", provenance)
    fw = module(source/"tests/firmware/replay.py", "fw_replay", provenance)
    live = module(source/"tests/integration/firmware_feedback.py", "firmware_feedback", provenance)
    require((fw.CHUNK, fw.LINE) == (CHUNK, LINE) and live.fw is fw, "different wire helpers")
    return assets, fw, live


def configuration(spec, schedule, positions):
    p, converter = spec["precision"], spec["converter"]
    image = spec["image"]
    digest = PINS.get((converter, p))
    require(digest and image == dict(file="weights.bin", bytes=WEIGHTS[p], sha256=digest)
            and spec["model_id"] == MODEL and spec["revision"] == REV and spec["context"] == CAPACITY,
            "unpinned model, conversion or image")
    require(schedule in ("paired", "pipeline") and type(positions) is int and positions in (7, CAPACITY),
            "unsupported test length or schedule")
    return dict(model="smollm2", precision=p, schedule=schedule, prompt_ids=list(PROMPT),
                eos_id=0, max_new_tokens=positions - len(PROMPT) + 1, image_sha256=digest)


def plan(spec):
    # Reconstruct the locked stream layout, so the producer cannot select which
    # KV rows, hidden states or logit object are checked.
    spans, offsets, seeds = [], {}, []
    cursor = 0

    def add(name, size, writable=True):
        nonlocal cursor
        offsets[name] = cursor
        spans.append(dict(offset=cursor, bytes=size, writable=writable))
        if not writable:
            seeds.append((name, cursor, size))
        cursor += (size + 31) & ~31

    for t in spec["tensors"]:
        require(cursor == t["offset"] and t["bytes"] == t["allocated_bytes"], "unexpected image padding")
        add(t["name"], t["bytes"], False)
    require(cursor == spec["image"]["bytes"], "incomplete weights")
    add("rope", 131072, False)
    for name in ("Kcache", "Vcache"):
        add(name, 30 * 3 * CAPACITY * 256)
    for name in ("input", "u", "o", "down", "final"):
        add(name, 2304)
    for name in ("gate", "up", "product"):
        add(name, 6144)
    add("logits", 4 * VOCAB)
    for layer in range(30):
        for name in ("q", "q_rope", "heads", "h", "x", "k_raw", "v"):
            add(f"model.layers.{layer}.{name}", 768 if name in ("k_raw", "v") else 2304)
    return (dict(nodes=4, axi_bytes=262144, dtcm_bytes=98304, windows=8, window_bytes=CHUNK,
                 ddr_bytes=cursor, objects=spans), offsets, seeds)


def checkpoints(offsets, position):
    require(type(position) is int and 0 <= position < CAPACITY, "invalid KV position")
    prefix = f"p={position} "
    for layer in range(30):
        base = f"model.layers.{layer}."
        for name in ("q", "q_rope"):
            yield offsets[base + name], 2304, prefix + base + name + " +0"
        for head in range(3):
            row = ((3 * layer + head) * CAPACITY + position) * 256
            for key in ("K", "V"):
                yield (offsets[key + "cache"] + row, 256,
                       prefix + base + key.lower() + f" head={head} +0")
        for name in ("heads", "h", "x"):
            yield offsets[base + name], 2304, prefix + base + name + " +0"
    for i in range(0, VOCAB * 4, CHUNK):
        yield offsets["logits"] + i, CHUNK, prefix + f"logits +{i}"


def seed_records(seeds):
    for name, at, size in seeds:
        for i in range(0, size, CHUNK):
            yield at + i, min(CHUNK, size - i), f"seed {name} +{i}"


class CheckedPort:
    """Narrow independent memory expectations around the actual firmware Probe."""
    def __init__(self, peer, offsets, seeds, spec):
        self.peer, self.offsets, self.image = peer, offsets, spec["image"]
        self.records = seed_records(seeds)
        self.image_digest = sha256()
        self.position = None
        self.tape = None

    def check(self, address, size):
        expected = next(self.records, None)
        require(expected == (address, size, self.tape.where["label"]), f"expected span {expected}")

    def seed(self, address, data):
        require(self.position is None, "unexpected reseed")
        self.check(address, len(data))
        if address < self.image["bytes"]:
            self.image_digest.update(data)
        self.peer.seed(address, data)

    def seeded(self):
        require(next(self.records, None) is None and self.image_digest.hexdigest() == self.image["sha256"],
                "streamed image differs from manifest")

    def begin(self, index):
        self.position = index
        self.records = checkpoints(self.offsets, index)

    def observe(self, address, size):
        require(self.position is not None, "read before generation")
        self.check(address, size)
        return self.peer.observe(address, size)

    def frame(self, data):
        return self.peer.frame(data)

    def idle(self):
        return self.peer.idle() and next(self.records, None) is None


def same_marker(got, expected):
    require(got == expected and all(type(got[k]) is type(v) for k, v in expected.items()),
            "inconsistent stream boundary " + repr(expected))


def budget(cmd, relative, seeded):
    require(cmd < TOTAL_CAP and relative < (STEP_CAP if seeded else SEED_CAP), "command budget exceeded")


def exchange(proc, fw, live, tape, digest, position=None, **marker):
    out = tape.result
    start = out["commands"]
    before = out["workload_batches"]
    active = position is not None
    wire = 0
    cap = 96 << 20 if active else 2 * WEIGHTS[out["precision"]] + (16 << 20)
    while True:
        raw = live.line(proc.stdout)
        wire += len(raw)
        require(wire <= cap, "wire byte budget exceeded")
        if raw.startswith(b'{"stream":'):
            expected = {key: out[key] for key in COUNTERS}
            same_marker(fw.decode(raw), dict(expected, **marker))
            return
        budget(out["commands"], out["commands"] - start, active)
        if not active and out["frames"] == tape.startup:
            require(raw.startswith(b'{"command":"W '), "non-seed after RESET")
        if active and out["workload_batches"] - before >= BATCH_CAP:
            require(raw.startswith(b'{"command":"R '), "batch budget exceeded")
        tape.where = {"line": out["commands"] + 1}
        try:
            tape.record(raw)
            if tape.last_kind == "frame":
                ep, seq = tape.where["endpoint"], tape.where["seq"]
                if active:
                    head = f"p={position} batch={out['workload_batches']} "
                    label = tape.where["label"]
                    require(label.startswith(head) and label.endswith(f" ep={ep} seq={seq}"),
                            "unexpected position, batch or route")
                else:
                    phase = "REPORT" if out["frames"] <= 8 else "RESET"
                    require(tape.where["label"] == f"{phase} ep={ep} seq=0", "bad bootstrap")
            else:
                require(tape.last_kind == ("R" if active else "W"), "wrong memory phase")
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError(f"{error} at {tape.where}") from error
        digest.update(raw)
        out["commands"] += 1


def next_input(position, emitted):
    require(len(emitted) == max(0, position - len(PROMPT) + 1), "broken sampling chain")
    if position < len(PROMPT):
        return "prefill", PROMPT[position]
    return "decode", emitted[-1]


def accept(position, state, emitted):
    token = state["top1"]
    require(type(token) is int and 0 <= token < VOCAB, "bad top1")
    if position >= len(PROMPT) - 1:
        require(token != 0, f"EOS at position {position}, logits_sha256={state['logits_sha256']}")
        emitted.append(token)


def finish(proc, fw, live, positions):
    live.submit(proc, "stop")
    proc.stdin.close()
    same_marker(fw.decode(live.line(proc.stdout)), dict(stream="done", positions=positions))
    require(not proc.stdout.read(1), "output after done")
    require(proc.wait(timeout=10) == 0, "engine exit failure")


def accounting(tape, probe, peer, seeded, count):
    out, routes, stats = tape.result, tape.sequences, peer.stats()
    work = out["workload_batches"]
    require(out["positions"] == count and out["checkpoints"] == count * READS
            and out["checkpoint_bytes"] == count * READ_BYTES and tape.last_kind == "R"
            and out["frames"] == 16 + work and out["commands"] == seeded + work + count * READS
            and probe.replies == 8 + sum(routes[i] for i in range(4))
            and min(routes.values()) > 0 and sum(routes.values()) == work, "endpoint or read count mismatch")
    require(stats["load_bytes"] == stats["prefetch_bytes"] > 0
            and stats["store_bytes"] == stats["flush_bytes"] == count * 1468416
            and stats["dma_segments"] >= stats["dma_commits"] > 0, "DMA/Fabric mismatch")
    return stats


@contextlib.contextmanager
def deadline(seconds, phase):
    def expired(*_):
        raise TimeoutError(f"deadline exceeded at {phase}")

    def interrupted(sig, _frame):
        raise InterruptedError(f"signal {sig} at {phase}")

    signals = (signal.SIGALRM, signal.SIGTERM, signal.SIGHUP)
    previous = [signal.getsignal(s) for s in signals]
    limit = time.monotonic() + seconds
    try:
        signal.signal(signal.SIGALRM, expired)
        for s in signals[1:]:
            signal.signal(s, interrupted)

        def arm(label, budget_seconds):
            nonlocal phase
            phase = label
            left = min(limit - time.monotonic(), budget_seconds)
            if left <= 0:
                expired()
            signal.setitimer(signal.ITIMER_REAL, left)
        yield arm
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for s, old in zip(signals, previous):
            signal.signal(s, old)


@contextlib.contextmanager
def engine_child(args, directory):
    # Single-threaded Linux process. Only the trusted engine runs here.
    parent = os.getpid()
    libc = ctypes.CDLL(None)

    def setup():
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != parent:
            os._exit(125)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (8 << 20, 8 << 20))

    proc = subprocess.Popen(args, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            close_fds=True, start_new_session=True, preexec_fn=setup,
                            env={"LC_ALL": "C", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"})
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        proc.stdin.close()
        proc.stdout.close()


def generate(proc, fw, live, tape, checked, peer, positions, arm, started):
    out, probe = tape.result, tape.cluster
    digest = sha256()
    exchange(proc, fw, live, tape, digest, stream="seeded")
    checked.seeded()
    require(out["frames"] == tape.startup == 16 and out["positions"] == out["workload_batches"] == 0
            and out["seed_bytes"] == WEIGHTS[out["precision"]] + 131072 and peer.idle(),
            "incomplete bootstrap")
    seeded = out["commands"]
    progress("seeded", commands=seeded, seed_bytes=out["seed_bytes"], wall_s=round(time.monotonic()-started, 2))
    steps, inputs, emitted = [], [], []
    for pos in range(positions):
        arm(f"position {pos}", 600)
        phase, token = next_input(pos, emitted)
        before = out["workload_batches"]
        checked.begin(pos)
        probe.begin()
        try:
            live.submit(proc, f"{phase} {token}")
            exchange(proc, fw, live, tape, digest, pos, stream="position", input_id=token, phase=phase)
            state = probe.finish()
            batches = out["workload_batches"] - before
            require(0 < batches <= BATCH_CAP, "bad batch count")
            stats = accounting(tape, probe, peer, seeded, pos + 1)
            accept(pos, state, emitted)
        except Exception as exc:
            raise ValueError(f"position {pos} input {token} command {out['commands']}: {exc}") from exc
        inputs.append(token)
        steps.append(dict(position=pos, phase=phase, input_id=token, batches=batches, **state))
        progress("position", position=pos, positions=pos+1, target=positions, phase=phase,
                 input_id=token, top1=state["top1"], commands=out["commands"], batches=batches,
                 checkpoint_bytes=out["checkpoint_bytes"], wall_s=round(time.monotonic()-started, 2))
    arm("stop", 30)
    finish(proc, fw, live, positions)
    require(inputs == list(PROMPT) + emitted[:-1] and len(emitted) == positions - 4 and peer.idle()
            and sum(s["batches"] for s in steps) == out["workload_batches"], "feedback chain broken")
    out.update(input_ids=inputs, generated_ids=emitted, steps=steps, mcu_bytes=probe.counts(),
               stop_reason="max_new_tokens", replay_sha256=digest.hexdigest(),
               replies_sha256=tape.replies.hexdigest(), checkpoints_sha256=tape.checkpoints.hexdigest(),
               workload_by_endpoint={str(k): v for k, v in tape.sequences.items()}, **stats)
    out["ok"] = True
    return out


def drive(proc, directory, fw, live, driver, spec, config, positions, arm, started):
    ready = fw.decode(live.line(proc.stdout))
    layout, layout_hash = fw.read_config(directory/"layout.json")
    expected, offsets, seeds = plan(spec)
    require(layout == expected, "unexpected tensor layout")
    address = offsets["logits"]
    same_marker(ready, dict(stream="ready", model_id=MODEL, precision=config["precision"],
                            schedule=config["schedule"], norm_policy="stream", locals=ready["locals"],
                            vocab=VOCAB, logits_address=address))
    out = dict(ok=False, hardware_verified=False, deployable=False, commands=0, frames=0,
               workload_batches=0, seed_bytes=0, checkpoints=0, checkpoint_bytes=0, positions=0,
               layout_sha256=layout_hash, model_id=MODEL, precision=config["precision"],
               schedule=config["schedule"], image_sha256=config["image_sha256"], nodes=4,
               ddr_bytes=layout["ddr_bytes"], windows=8, objects=len(layout["objects"]),
               logits_address=address, vocab=VOCAB, sampling="host_greedy_cluster_ddr_f32le")
    peer = fw.Cluster(driver, layout, ready["locals"])
    try:
        checked = CheckedPort(peer, offsets, seeds, spec)
        probe = live.Probe(checked, address, VOCAB)
        tape = fw.Tape(ready, layout, out, driver, lambda *_: probe)
        checked.tape = tape
        return generate(proc, fw, live, tape, checked, peer, positions, arm, started)
    finally:
        peer.close()


def session(source, build, manifest, schedule, *, positions):
    """Only test_firmware_512.py selects the separately labelled seven-position smoke."""
    started = time.monotonic()
    source, build = source.resolve(strict=True), build.resolve(strict=True)
    engine, library = build/"bin/siant-feedback-engine", build/"tests/firmware/libsiant-fw-replay.so"
    manifest = manifest.absolute()
    image = manifest.parent/"weights.bin"
    provenance = {}
    with deadline(12 * 3600, "bootstrap") as arm:
        arm("bootstrap", 600)
        assets, fw, live = modules(source, provenance)
        spec = assets.load_manifest(manifest, verify_image=True)
        config = configuration(spec, schedule, positions)
        provenance.update(runner_sha256=file_hash(Path(__file__)), engine_sha256=file_hash(engine),
                          library_sha256=file_hash(library), manifest_sha256=file_hash(manifest))
        progress("starting", positions=positions, converter=spec["converter"], **config)
        driver = fw.load_driver(library)
        args = [engine, "smollm2", config["precision"], schedule, "stream", image]
        with tempfile.TemporaryDirectory(prefix="c512-") as d, engine_child(args, d) as proc:
            host = drive(proc, Path(d), fw, live, driver, spec, config, positions, arm, started)
    schema = "siant-firmware-feedback-512-v1" if positions == CAPACITY else "siant-firmware-feedback-smoke7-v1"
    bounds = dict(max_line_bytes=LINE, max_boot_commands=SEED_CAP, max_position_commands=STEP_CAP,
                  max_commands=TOTAL_CAP, max_position_s=600, max_session_s=43200, max_stop_s=30)
    return dict(schema=schema, config=config, converter=spec["converter"], transport="host",
                norm_policy="stream", host=host, provenance=provenance, limits=bounds,
                hardware_verified=False, deployable=False, timed=False)


def available(output):
    require(output.parent.is_dir() and not os.path.lexists(output), "output parent missing or output exists")


def publish(output, report):
    available(output)
    data = (json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")
    with tempfile.NamedTemporaryFile(mode="wb", dir=output.parent, prefix=".c512-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.link(tmp, output, follow_symlinks=False)
        finally:
            tmp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "build", "manifest", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--schedule", choices=("pipeline", "paired"), required=True)
    args = parser.parse_args()
    try:
        available(args.output)
        report = session(args.source, args.build, args.manifest, args.schedule, positions=CAPACITY)
        host = report["host"]
        require(host["ok"] is True and len(host["steps"]) == host["positions"] == CAPACITY
                and len(host["generated_ids"]) == 508, "incomplete session")
        publish(args.output, report)
    except (Exception, KeyboardInterrupt) as exc:
        progress("failed", ok=False, reason=type(exc).__name__, detail=str(exc)[:1400])
        return 1
    print(json.dumps(dict(ok=True, output=str(args.output), positions=CAPACITY, generated=508,
                          checkpoints_sha256=host["checkpoints_sha256"])), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
