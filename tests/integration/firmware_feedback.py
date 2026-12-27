"""One live, functional generation session. The sampling source is the cluster's DDR.

The C++ child sees only the current input ID. Its copies of the expected reply
and state bytes are used by Tape.record for comparison. Never sample them.
This module also runs under python -I -S in the firmware test namespace.
"""
from hashlib import sha256
import math
from pathlib import Path
import struct
import subprocess
import tempfile
from zlib import crc32

import fw_replay as fw

require = fw.require
MODEL = "HuggingFaceTB/SmolLM2-135M"
PROMPTS = {"smollm2": [504, 3575, 282, 4649, 314], "tiny-dense": [2, 5, 7], "tiny-zero": [2, 5, 0]}
EOS = {"smollm2": 0, "tiny-dense": None, "tiny-zero": 0}


def validate(config, image):
    require(set(config) == {"model", "precision", "schedule", "prompt_ids", "max_new_tokens",
                            "eos_id", "image_sha256"}, "unknown feedback configuration")
    name = config["model"]
    require(name in PROMPTS and config["schedule"] in ("pipeline", "paired")
            and config["precision"] in ("f32", "w8a8", "w4a8"), "unsupported feedback profile")
    real = name == "smollm2"
    require(fw.number(config["max_new_tokens"], 3, 3) == 3
            and config["prompt_ids"] == PROMPTS[name]
            and all(type(i) is int for i in config["prompt_ids"])
            and type(config["eos_id"]) is type(EOS[name]) and config["eos_id"] == EOS[name],
            "unexpected prompt or termination policy")
    if real:
        require(image is not None and image.is_absolute() and image.is_file(), "image required")
        digest = sha256()
        with image.open("rb") as file:
            for chunk in iter(lambda: file.read(1 << 20), b""):
                digest.update(chunk)
        require(digest.hexdigest() == config["image_sha256"], "image digest mismatch")
    else:
        require(image is config["image_sha256"] is None, "unexpected image")
    return real


def sample(logits, vocab):
    """Largest finite binary32, lowest token ID on equal values (including signed zero)."""
    require(vocab > 1 and len(logits) == vocab * 4, "truncated logits")
    first = second = -math.inf
    winner = runner = None
    for i, (score,) in enumerate(struct.iter_unpack("<f", logits)):
        require(math.isfinite(score), "nonfinite logits")
        if score > first:
            first, second = score, first
            winner, runner = i, winner
        elif score > second:
            second, runner = score, i
    return dict(top1=winner, top2=runner, top1_f32le=logits[4*winner:4*winner+4].hex(),
                top2_f32le=logits[4*runner:4*runner+4].hex(), logits_sha256=sha256(logits).hexdigest())


class Probe:
    """Count actual wire traffic and observe the very same reads that Tape compares."""
    def __init__(self, cluster, address, vocab):
        self.cluster = cluster
        self.address = address
        self.vocab = vocab
        self.received = [0] * 4
        self.replies = 0
        self.running = False

    def begin(self):
        require(not self.running, "unfinished position")
        self.running = True
        self.digest = sha256()
        self.logits = bytearray()
        self.size = self.reads = 0

    def finish(self):
        require(self.running and self.cluster.idle(), "position not committed")
        require((self.reads, self.size) == ((19, 1792) if self.vocab == 64 else (333, 588288)),
                "wrong checkpoint coverage")
        self.running = False
        return dict(bytes=self.size, checkpoints=self.reads, sha256=self.digest.hexdigest(),
                    **sample(self.logits, self.vocab))

    def seed(self, address, data):
        require(not self.running, "unexpected seed")
        self.cluster.seed(address, data)

    def observe(self, address, size):
        require(self.running, "early checkpoint")
        end = self.address + self.vocab*4
        # Exactly one trailing, contiguous, complete read of the logits object.
        if address < end and address + size > self.address:
            require(address == self.address + len(self.logits) and size == min(fw.CHUNK, end - address),
                    "misaligned logits read")
        else:
            require(not self.logits, "trailing checkpoint after logits")
        data = self.cluster.observe(address, size)
        require(len(data) == size, "short checkpoint")
        if self.address <= address < end:
            self.logits.extend(data)
        self.reads += 1
        self.size += size
        self.digest.update(data)
        return data

    def frame(self, data):
        require(not self.running or not self.reads, "frame during checkpoints")
        require(data[:5] == b"SA\x00\x01\x01" and
                len(data) == 20 + 32 * int.from_bytes(data[6:8], "little") and
                crc32(data[:-4]) == int.from_bytes(data[-4:], "little"), "bad request frame")
        actual = self.cluster.frame(data)
        require(len(actual) == 52 and actual[:5] == b"SA\x00\x01\x81" and actual[5] == data[5] and
                actual[8:16] == data[8:16] and crc32(actual[:-4]) == int.from_bytes(actual[-4:], "little"),
                "bad reply frame")
        if data[5] < 4:
            self.received[data[5]] += len(data)
            self.replies += 1
        return actual

    def counts(self):
        return dict(received=sum(self.received), by_node=self.received, replies=self.replies,
                    wraps=sum(n // 2048 for n in self.received))


def line(stream):
    data = stream.readline(fw.LINE + 1)
    require(len(data) <= fw.LINE and data.endswith(b"\n"), "missing, oversized or partial feedback line")
    return data


def exchange(proc, tape, digest, **marker):
    r = tape.result
    while True:
        raw = line(proc.stdout)
        if raw.startswith(b'{"stream":'):
            actual = fw.decode(raw)
            expected = {key: r[key] for key in ("positions", "commands", "workload_batches",
                                                "seed_bytes", "checkpoint_bytes")}
            expected.update(marker)
            require(actual == expected and all(type(actual[k]) is type(v) for k, v in expected.items()),
                    "wrong feedback boundary")
            return
        require(r["commands"] < 500000, "too many commands")
        tape.where = {"line": r["commands"] + 1}
        try:
            tape.record(raw)
        except ValueError as error:
            raise ValueError(f"{error} at {tape.where}") from error
        digest.update(raw)
        r["commands"] += 1


def submit(proc, message):
    proc.stdin.write((message + "\n").encode("ascii"))
    proc.stdin.flush()


def generate(proc, tape, config, digest):
    out = tape.result
    probe = tape.cluster
    prompt, limit = config["prompt_ids"], config["max_new_tokens"]
    exchange(proc, tape, digest, stream="seeded")
    require(out["frames"] == tape.startup and out["seed_bytes"] > 0 and not out["positions"],
            "incomplete bootstrap")
    steps, inputs, emitted = [], [], []
    while len(emitted) < limit:
        pos = len(steps)
        phase = "prefill" if pos < len(prompt) else "decode"
        token = prompt[pos] if pos < len(prompt) else emitted[-1]
        probe.begin()
        before = out["workload_batches"]
        submit(proc, f"{phase} {token}")
        exchange(proc, tape, digest, stream="position", input_id=token, phase=phase)
        state = probe.finish()
        require(out["positions"] == pos + 1 and out["workload_batches"] > before and
                tape.last_kind == "R", "missing position")
        inputs.append(token)
        steps.append(dict(position=pos, phase=phase, input_id=token,
                          batches=out["workload_batches"] - before, **state))
        if pos + 1 >= len(prompt):
            emitted.append(state["top1"])
            if emitted[-1] == config["eos_id"]:
                break
    submit(proc, "stop")
    proc.stdin.close()
    done = fw.decode(line(proc.stdout))
    require(done == dict(stream="done", positions=len(inputs)) and type(done["positions"]) is int
            and not proc.stdout.read(1) and proc.wait() == 0, "feedback child failed or trailed")
    require(inputs == prompt + emitted[:-1] and probe.cluster.idle(), "feedback chain broken")
    out.update(input_ids=inputs, generated_ids=emitted, steps=steps, mcu_bytes=probe.counts(),
               stop_reason="eos" if emitted[-1] == config["eos_id"] else "max_new_tokens",
               replay_sha256=digest.hexdigest(), replies_sha256=tape.replies.hexdigest(),
               checkpoints_sha256=tape.checkpoints.hexdigest(),
               workload_by_endpoint={str(k): v for k, v in tape.sequences.items()})
    out.update(probe.cluster.stats())
    out["ok"] = True
    return out


def execute(engine, image, config, driver, factory):
    """Run the pinned test profile. The caller supplies an outer process timeout."""
    real = validate(config, image)
    args = [engine, config["model"], config["precision"], config["schedule"], "stream", image or "-"]
    with tempfile.TemporaryDirectory(prefix="siant-feedback-") as directory, \
            subprocess.Popen(args, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        peer = None
        try:
            ready = fw.decode(line(proc.stdout))
            layout, layout_hash = fw.read_config(Path(directory)/"layout.json")
            vocab = 49152 if real else 64
            model_id = MODEL if real else config["model"]
            require(ready == dict(stream="ready", model_id=model_id, precision=config["precision"],
                                  schedule=config["schedule"], norm_policy="stream", locals=ready["locals"],
                                  vocab=vocab, logits_address=ready["logits_address"]), "unexpected stream profile")
            address = fw.number(ready["logits_address"])
            require(layout["nodes"] == 4 and layout["windows"] == 8 and layout["window_bytes"] == fw.CHUNK and
                    address + 4*vocab <= fw.number(layout["ddr_bytes"], 1 << 30) and
                    layout["objects"].count(dict(offset=address, bytes=4*vocab, writable=True)) == 1,
                    "unexpected layout or logits extent")
            out = dict(ok=False, hardware_verified=False, deployable=False, commands=0, frames=0,
                       workload_batches=0, seed_bytes=0, checkpoints=0, checkpoint_bytes=0, positions=0,
                       layout_sha256=layout_hash, model_id=model_id, precision=config["precision"],
                       schedule=config["schedule"], image_sha256=config["image_sha256"], nodes=layout["nodes"],
                       ddr_bytes=layout["ddr_bytes"], windows=layout["windows"], objects=len(layout["objects"]),
                       logits_address=address, vocab=vocab, sampling="host_greedy_cluster_ddr_f32le")
            peer = factory(driver, layout, ready["locals"])
            probe = Probe(peer, address, vocab)
            tape = fw.Tape(ready, layout, out, driver, lambda *_: probe)
            return generate(proc, tape, config, sha256())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if peer is not None:
                peer.close()
