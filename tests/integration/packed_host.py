#!/usr/bin/env python3
"""Drive the experimental packed W4A8 planner against the unchanged C cluster.

Only the current ID is submitted. Load the original result *after* the live
session exits. Read every K/V row twice, once when written and once after the
last position. Hash the complete work frames in send order, excluding only
the 16 checked REPORT and RESET transactions.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import firmware_512 as run
from firmware_512 import require

BASELINE = "0dbe579b4090634bff235a0e66b9f60cc833bf407adae66ae5d2841115b4c9dd"
FIRST = ("11f873de5d05bb2e6aa1fff5dddc6bf995cb7f87cd8a996d540aac1f7fa6126c",
         "c32e9885f0b01bc1513e00c702e0c63a36a06955ee135d7be172824a8de792ad")
ROUTES = tuple(i for node in range(4) for i in (node, 128+node))
KV_BYTES = 30*3*2*256


class Traffic:
    def __init__(self):
        self.requests = sha256()
        self.replies = sha256()
        self.sent = {i: 0 for i in ROUTES}
        self.frames = {i: 0 for i in ROUTES}
        self.instructions = 0
        self.peak = 0

    def add(self, data, reply):
        route = data[5]
        count = int.from_bytes(data[6:8], "little")
        require(route in self.sent and 1 <= count <= 16 and len(data) == 20 + count*32
                and len(reply) == 52 and reply[5] == route, "wire size or endpoint")
        self.sent[route] += len(data)
        self.frames[route] += 1
        self.instructions += count
        self.peak = max(self.peak, count)
        self.requests.update(data)
        self.replies.update(reply)

    def digest(self):
        frames = sum(self.frames.values())
        require(frames and sum(self.sent.values()) == 20*frames + 32*self.instructions, "frame accounting")
        return dict(frames=frames, requests_sha256=self.requests.hexdigest(),
                    replies_sha256=self.replies.hexdigest(), request_bytes=sum(self.sent.values()),
                    reply_bytes=52*frames, records=self.instructions, peak=self.peak,
                    mcu_frames=sum(self.frames[i] for i in range(4)),
                    mcu_request_bytes=sum(self.sent[i] for i in range(4)),
                    by_endpoint={str(i): self.frames[i] for i in ROUTES})


def reread(peer, offsets, count):
    """Read the committed prefix in position/layer/head/K,V order, not contiguous DDR order."""
    require(peer.idle() and 1 <= count <= 512, "invalid final prefix")
    h = sha256()
    for pos in range(count):
        for group in range(90):
            offset = 256*(group*512+pos)
            for base in ("Kcache", "Vcache"):
                row = peer.observe(offsets[base]+offset, 256)
                require(len(row) == 256, "short final KV row")
                h.update(row)
    require(peer.idle(), "final prefix read changed state")
    return h.hexdigest()


class Recorder:
    def __init__(self, peer, offsets, count, result):
        self.peer = peer
        self.offsets = offsets
        self.count = count
        self.result = result
        result["steps"] = []
        self.boot = 0
        self.step = Traffic()
        self.all = Traffic()
        self.prefix = sha256()
        self.current = sha256()
        self.reads = self.kv_bytes = 0

    def __getattr__(self, key):
        return getattr(self.peer, key)

    def frame(self, data):
        require(not self.reads and len(self.result["steps"]) < self.count, "unexpected late frame")
        reply = self.peer.frame(data)
        if self.boot < 16:
            self.boot += 1
        else:
            self.step.add(data, reply)
            self.all.add(data, reply)
        return reply

    def observe(self, address, size):
        steps = self.result["steps"]
        require(self.boot == 16 and len(steps) < self.count, "unexpected read")
        data = self.peer.observe(address, size)
        if size == 256:  # CheckedPort separately matches every ordered span to the locked layout.
            self.prefix.update(data)
            self.current.update(data)
            self.kv_bytes += len(data)
        self.reads += 1
        if self.reads == run.READS:
            require(self.kv_bytes == KV_BYTES, "incomplete position KV coverage")
            steps.append(dict(position=len(steps), kv_sha256=self.current.hexdigest(), **self.step.digest()))
            self.reads = self.kv_bytes = 0
            self.current = sha256()
            self.step = Traffic()
            if len(steps) == self.count:
                final = reread(self.peer, self.offsets, self.count)
                require(final == self.prefix.hexdigest(), "old KV row changed")
                self.result.update(work=self.all.digest(), kv_sha256=final, kv_bytes=self.count*KV_BYTES)
        return data


def live(build, manifest, count):
    directory = build.resolve(strict=True)
    engine = directory/"bin/siant-packed-feedback"
    library = directory/"tests/firmware/libsiant-fw-replay.so"
    source, manifest = HERE.parents[1], manifest.absolute()
    image = manifest.parent/"weights.bin"
    provenance, traffic = {}, {}
    start = time.monotonic()
    with run.deadline(43200, "bootstrap") as arm:
        arm("bootstrap", 600)
        assets, fw, client = run.modules(source, provenance)
        spec = assets.load_manifest(manifest, verify_image=True)
        config = run.configuration(spec, "paired", count)
        require(spec["converter"] == run.CANON and config["precision"] == "w4a8", "wrong experiment")
        provenance.update(runner_sha256=run.file_hash(Path(__file__)), feedback_sha256=run.file_hash(Path(run.__file__)),
                          engine_sha256=run.file_hash(engine), library_sha256=run.file_hash(library),
                          manifest_sha256=run.file_hash(manifest))
        _, offsets, _ = run.plan(spec)
        driver = fw.load_driver(library)
        proxy = SimpleNamespace(**vars(fw))
        proxy.Cluster = lambda *args: Recorder(fw.Cluster(*args), offsets, count, traffic)
        args = [engine, "smollm2", "w4a8", "paired", "stream", image]
        run.progress("starting", positions=count, **config)
        with tempfile.TemporaryDirectory(prefix="packed-c-") as d, run.engine_child(args, d) as proc:
            host = run.drive(proc, Path(d), proxy, client, driver, spec, config, count, arm, start)
    return dict(schema="siant-packed-host-512-v1" if count == 512 else "siant-packed-host-smoke7-v1",
                host=host, transport="host", hardware_verified=False, deployable=False, timed=False,
                norm_policy="stream", converter=spec["converter"], config=config, traffic=traffic,
                provenance=provenance, baseline_sha256=BASELINE)


def compare(result, baseline, count):
    data = baseline.read_bytes()
    require(sha256(data).hexdigest() == BASELINE, "untrusted original C result")
    original = json.loads(data)["host"]
    new, traffic = result["host"], result["traffic"]
    fields = ("ok", "model_id", "precision", "schedule", "layout_sha256", "image_sha256",
              "seed_bytes", "ddr_bytes", "objects", "windows", "logits_address", "vocab", "nodes")
    require(all(new[k] == original[k] for k in fields) and new["ok"] is True, "layout changed")
    require(new["positions"] == count == len(new["steps"]) == len(traffic["steps"])
            and new["input_ids"] == original["input_ids"][:count]
            and new["generated_ids"] == original["generated_ids"][:count-4], "greedy path mismatch")
    head = traffic["steps"][0]
    require((head["requests_sha256"], head["replies_sha256"]) == FIRST, "first wire transcript")
    for i, (raw, old, tx) in enumerate(zip(new["steps"], original["steps"][:count], traffic["steps"], strict=True)):
        require(raw == dict(old, batches=tx["frames"]) and tx["position"] == i
                and 0 < tx["frames"] < old["batches"], f"packed differential mismatch at {i}")
    all_work = traffic["work"]
    require(all_work["by_endpoint"] == new["workload_by_endpoint"]
            and all_work["frames"] == new["workload_batches"]
            and all_work["mcu_request_bytes"] + 8*52 == new["mcu_bytes"]["received"]
            and all_work["mcu_frames"] + 8 == new["mcu_bytes"]["replies"], "invalid workload totals")
    require(all(all_work[k] == sum(t[k] for t in traffic["steps"])
                for k in ("frames", "request_bytes", "reply_bytes", "mcu_frames", "mcu_request_bytes", "records")),
            "position totals")
    if count == run.CAPACITY:
        require(all(new[k] == original[k] for k in ("checkpoints_sha256", "checkpoint_bytes", "checkpoints",
                    "load_bytes", "store_bytes", "prefetch_bytes", "flush_bytes")), "changed numerical or payload totals")
    return sum(t["batches"] for t in original["steps"][:count]) - all_work["frames"]


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("build", "manifest", "baseline", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--smoke", action="store_true", help="seven positions, distinct test schema")
    args = parser.parse_args()
    count = 7 if args.smoke else run.CAPACITY
    run.available(args.output)
    result = live(args.build, args.manifest, count)
    result["saved_work_frames"] = compare(result, args.baseline, count)
    run.publish(args.output, result)
    print(json.dumps(dict(ok=True, positions=count, sha256=run.file_hash(args.output),
                          saved=result["saved_work_frames"], work=result["traffic"]["work"])), flush=True)


if __name__ == "__main__":
    main()
