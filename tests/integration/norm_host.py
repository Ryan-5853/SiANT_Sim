#!/usr/bin/env python3
"""Drive W8 paired residual reuse on the unmodified C firmware.
The active decoder never sees a reference stream or future token IDs. At
each normalization, separately read the producer's DDR output and compare the
new result with a scalar implementation. Neither observation is a work frame.
"""
from argparse import ArgumentParser
from collections import deque
from hashlib import sha256
import json
import math
from pathlib import Path
from struct import Struct, unpack_from
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import packed_host as peer
import firmware_512 as run
from firmware_512 import require

BASE = "b17ce38accfd334e47cac49fa737214cca6244fc0a39284501e133f70f6b9cb4"
FIRST = ("7e4ff4ce48830baf21f094f28534263d1a93db6c38faa263937a4d0fd8ca799b",
         "b382e5d82587f9301aba8ca7b7d5e53b9e1b13d72774b7414894516e40fbfcf0")
LANES = 576
ROW, FLOAT, INST = Struct("<576f"), Struct("<f"), Struct("<8I")
BYTES = ROW.size
NORMALIZATIONS = 61


def f32(x):
    return FLOAT.unpack(FLOAT.pack(x))[0]


EPS = f32(1e-5)
EPS_BITS = int.from_bytes(FLOAT.pack(EPS), "little")


def expected_row(src, gain):
    # Python operands are binary64. Round every intermediate to binary32
    # explicitly, preserving the original left-to-right reduction order.
    values = ROW.unpack(src)
    total = 0.0
    for x in values:
        total = f32(total+f32(x*x))
    v = f32(f32(total/LANES)+EPS)
    require(math.isfinite(v) and v > 0, "invalid residual variance")
    scale = f32(1.0/f32(math.sqrt(v)))
    out = [f32(f32(x*scale)*g) for x, g in zip(values, gain, strict=True)]
    require(all(map(math.isfinite, out)), "invalid normalized row")
    return ROW.pack(*out)


# Locked W8 layout. Two buffers of 113*576 bytes precede X,G,Y (1536 floats).
W = 0x01000000
X, G, Y = (W+2*113*576+i*6144 for i in range(3))
S = W+222080-6144


def norms(offsets, file):
    for n in range(NORMALIZATIONS):
        layer, post = divmod(n, 2)
        activation = "input" if n == 0 else f"model.layers.{layer}.h" if post else f"model.layers.{layer-1}.x"
        weight = "post_attention_layernorm.weight" if post else "input_layernorm.weight"
        gain = "model.norm.weight" if n == 60 else f"model.layers.{layer}."+weight
        output = "final" if n == 60 else "u"
        file.seek(offsets[gain])
        result = file.read(BYTES)
        require(len(result) == BYTES, "truncated gain")
        yield offsets[activation], offsets[gain], offsets[output], ROW.unpack(result)


def check_chain(frames, ordinal, recipe):
    """The ADD (or embedding), its store, and all four new work requests."""
    a, w, y, _ = recipe
    require(len(frames) == 6, "truncated activation producer")
    producer, src, gain, reserve, compute, done = frames
    require([buf[5] for buf in frames] == [0,128,128,128,0,128]
            and [len(buf) for buf in frames] == [84,52,52,52,116,52], "missing frame at local reuse")
    for before, after in ((producer,compute),(src,gain),(gain,reserve),(reserve,done)):
        require(unpack_from("<I",before,12)[0]+1 == unpack_from("<I",after,12)[0], "intervening write")
    incoming = Y if ordinal else X
    op = (0x123,Y,X,G,576,0,0,0) if ordinal else (0x22b,X,W,S,1,576,0,0)
    read_gen = INST.unpack_from(src, 16)[2]
    dest_gen = read_gen+1
    coeff_gen = INST.unpack_from(gain, 16)[2]
    require(read_gen and coeff_gen and INST.unpack_from(producer,16) == op and
            INST.unpack_from(producer,48) == (17,incoming,0,read_gen,BYTES,0,0,0) and
            INST.unpack_from(src,16) == (130,0,read_gen,a,0,BYTES,0,0), "residual never published")
    require(INST.unpack_from(gain,16) == (128,4,coeff_gen,w,0,BYTES,0,0) and
            INST.unpack_from(reserve,16) == (129,0,dest_gen,BYTES,0,0,0,0) and
            INST.unpack_from(compute,16) == (16,G,4,coeff_gen,BYTES,0,0,0) and
            INST.unpack_from(compute,48) == (0x126,Y,incoming,G,1,LANES,EPS_BITS,0) and
            INST.unpack_from(compute,80) == (17,Y,0,dest_gen,BYTES,0,0,0) and
            INST.unpack_from(done,16) == (130,0,dest_gen,y,0,BYTES,0,0), "gain, alias or output mismatch")


class Recorder(peer.Recorder):
    def __init__(self, device, offsets, count, traffic, series):
        super().__init__(device, offsets, count, traffic)
        self.recipes = series
        self.history = deque(maxlen=6)
        self.pending = False
        self.reset_step()

    def reset_step(self):
        self.ordinal = 0
        self.residuals = {}
        self.inputs = sha256()
        self.outputs = sha256()
        self.history.clear()

    def frame(self, data):
        reply = super().frame(data)
        self.history.append(data)
        if self.pending:
            require(self.ordinal < NORMALIZATIONS and self.peer.idle(), "not at an idle barrier")
            fields = self.recipes[self.ordinal]
            check_chain(self.history, self.ordinal, fields)
            src, _, dst, gain = fields
            before = self.peer.stats()
            # Both are committed DDR objects. The observations must be
            # side-effect free and never enter the firmware request stream.
            x, y = self.peer.observe(src, BYTES), self.peer.observe(dst, BYTES)
            require(self.peer.stats() == before and self.peer.idle(), "readback changed device state")
            require(expected_row(x,gain) == y, f"bad norm at {len(self.result['steps'])}/{self.ordinal}")
            if self.ordinal:
                require(src not in self.residuals, "duplicate residual")
                self.residuals[src] = x
            self.inputs.update(x)
            self.outputs.update(y)
            self.ordinal += 1
            self.pending = False
        elif data[5] == 0 and len(data) == 116 and data[48] == 0x26:
            self.pending = True
        return reply

    def observe(self, address, size):
        require(not self.pending and self.ordinal == NORMALIZATIONS, "position ended without all norms")
        data = super().observe(address, size)
        if address in self.residuals:
            require(data == self.residuals.pop(address), "changed residual after normalization")
        if not self.reads:
            require(not self.residuals, "missing residual checkpoints")
            self.result["steps"][-1].update(source_sha256=self.inputs.hexdigest(),
                                            norm_sha256=self.outputs.hexdigest(),
                                            independent_norms=self.ordinal)
            self.reset_step()
        return data


def live(engine, library, manifest, count):
    engine, library, manifest = (p.resolve(strict=True) for p in (engine, library, manifest))
    require(engine.name == "siant-norm-feedback" and library.name == "libsiant-fw-replay.so", "wrong executable")
    image = manifest.parent/"weights.bin"
    provenance, traffic = {}, {}
    start = time.monotonic()
    with run.deadline(43200, "bootstrap") as arm:
        arm("bootstrap", 600)
        assets, fw, client = run.modules(HERE.parents[1], provenance)
        spec = assets.load_manifest(manifest, verify_image=True)
        config = run.configuration(spec, "paired", count)
        require(spec["converter"] == run.CANON and config["precision"] == "w8a8", "wrong experiment")
        provenance.update(engine_sha256=run.file_hash(engine), library_sha256=run.file_hash(library),
                          manifest_sha256=run.file_hash(manifest), runner_sha256=run.file_hash(Path(__file__)),
                          feedback_sha256=run.file_hash(Path(run.__file__)), recorder_sha256=run.file_hash(Path(peer.__file__)))
        _, offsets, _ = run.plan(spec)
        with image.open("rb") as fp:
            series = tuple(norms(offsets, fp))
        driver = fw.load_driver(library)
        proxy = SimpleNamespace(**vars(fw))
        proxy.Cluster = lambda *args: Recorder(fw.Cluster(*args), offsets, count, traffic, series)
        args = [engine, "smollm2", "w8a8", "paired", "stream", image]
        run.progress("starting", positions=count, **config)
        with TemporaryDirectory(prefix="norm-c-") as d, run.engine_child(args, d) as proc:
            host = run.drive(proc, Path(d), proxy, client, driver, spec, config, count, arm, start)
    require(run.file_hash(engine) == provenance["engine_sha256"] and
            run.file_hash(library) == provenance["library_sha256"], "binary changed during run")
    return dict(schema="siant-norm-host-512-v1" if count == 512 else "siant-norm-host-smoke7-v1",
                host=host, transport="host", hardware_verified=False, deployable=False, timed=False,
                norm_policy="stream", converter=spec["converter"], config=config, traffic=traffic,
                provenance=provenance, baseline_sha256=BASE, extra_ddr_observations=122*count)


def compare(result, baseline, count):
    raw = baseline.read_bytes()
    require(sha256(raw).hexdigest() == BASE, "not the reference W8 paired session")
    ref = json.loads(raw)["host"]
    host, traffic = result["host"], result["traffic"]
    work, series = traffic["work"], traffic["steps"]
    common = ("model_id", "layout_sha256", "image_sha256", "ddr_bytes", "windows", "objects", "nodes",
              "precision", "schedule", "seed_bytes", "vocab", "logits_address")
    require(all(host[k] == ref[k] for k in common) and host["ok"] is True
            and host["positions"] == count == len(series) == len(host["steps"])
            and host["input_ids"] == ref["input_ids"][:count]
            and host["generated_ids"] == ref["generated_ids"][:count-4], "C history or layout mismatch")
    require((series[0]["requests_sha256"], series[0]["replies_sha256"]) == FIRST, "wrong first transcript")
    for i, (new, old, tx) in enumerate(zip(host["steps"], ref["steps"][:count], series, strict=True)):
        require(new == dict(old, batches=old["batches"]-122) and tx["position"] == i and
                tx["independent_norms"] == NORMALIZATIONS and tx["frames"] == new["batches"] and
                tx["peak"] <= 16, f"bad norm session at position {i}")
    require(work["frames"] == host["workload_batches"] == host["frames"]-16 and
            work["mcu_request_bytes"] == host["mcu_bytes"]["received"]-8*52 and
            work["mcu_frames"] == host["mcu_bytes"]["replies"]-8 and
            work["by_endpoint"] == host["workload_by_endpoint"], "C work counters")
    if count == run.CAPACITY:
        for key in ("store_bytes", "flush_bytes", "checkpoints_sha256", "checkpoint_bytes", "checkpoints"):
            require(host[key] == ref[key], "unexpected change in "+key)
        n = NORMALIZATIONS*count
        for key in ("dma_commits", "dma_segments"):
            require(ref[key]-host[key] == n, "changed number of "+key)
        for key in ("load_bytes", "prefetch_bytes"):
            require(ref[key]-host[key] == BYTES*n, "changed bytes for "+key)
        for key, frames in ref["workload_by_endpoint"].items():
            require(frames-work["by_endpoint"][key] == (n if key in ("0","128") else 0),
                    "changed unrelated queue "+key)
        now, then = host["mcu_bytes"], ref["mcu_bytes"]
        require(then["received"]-now["received"] == 52*n and then["replies"]-now["replies"] == n and
                now["by_node"][1:] == then["by_node"][1:], "unrelated UART traffic")
    return count*122


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("engine", "library", "manifest", "baseline", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    count = 7 if args.smoke else run.CAPACITY
    run.available(args.output)
    result = live(args.engine, args.library, args.manifest, count)
    result["saved_work_frames"] = compare(result, args.baseline, count)
    run.publish(args.output, result)
    print(json.dumps(dict(ok=True, sha256=run.file_hash(args.output), positions=count,
                          norms=count*NORMALIZATIONS, work=result["traffic"]["work"])), flush=True)


if __name__ == "__main__":
    main()
