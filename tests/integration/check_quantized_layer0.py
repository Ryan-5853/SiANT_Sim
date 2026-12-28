#!/usr/bin/env python3
"""Verify the paired SmolLM2 layer-0 post-attention path from the frozen input trajectories."""
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]/"tools/reference")]
import check_quantized_attention as attention
import check_quantized_projection as scalar
import smollm2_cpu as ordered
from check_quantized_projection import image, lock, need, f32, packed, fields, same_hex

SAMPLES = (0, 1, 127, 128, 255, 256, 383, 384, 511)
# Raw ATT_END outputs from the all-query run, concatenated in position/head/lane order.
HEADS = {"w8a8": "adb97ec3762ac5f6b9368048698fab980b2fd4e418fbd7fc1acba7a7a6351f6f",
         "w4a8": "8ef956012716c15dacca31d5709fc4107e16af119145f67402c7496ea2073e6a"}
MATRICES = dict(o=scalar.LAYER+"self_attn.o_proj.weight", gate=scalar.LAYER+"mlp.gate_proj.weight",
                up=scalar.LAYER+"mlp.up_proj.weight", down=scalar.DOWN)


def all_heads(rows, precision):
    """Recompute from the model. Never feed probe outputs into the reference."""
    past, result = [], []
    digest = sha256()
    for pos, row in enumerate(rows):
        query = attention.rotate(row.q, row.rope_table)
        past.append((np.asarray(row.k_rope, dtype=np.float32), np.asarray(row.v, dtype=np.float32)))
        heads = ordered.attend(np.asarray(query, dtype=np.float32), past)
        need(heads.shape == (576,) and heads.dtype == np.float32 and np.isfinite(heads).all(),
             f"invalid attention output at {pos}")
        data = heads.astype("<f4", copy=False).tobytes()
        if pos in SAMPLES:
            _, independent = attention.online(query, rows[:pos+1])
            need(data == packed("f", independent), f"ordered/scalar attention at {pos}")
        digest.update(data)
        result.append(heads.tolist())
    need(len(rows) == 512 and digest.hexdigest() == HEADS[precision], "different ATT_END trajectory")
    return result


class Projection:
    """Only the integer dot products use vectorized arithmetic."""
    def __init__(self, layer, name):
        self.name = name
        rows, width = layer.tensors[name]["shape"]
        # Both decoders reject -128 and activation codes are clipped to [-127,127].
        # This absolute bound on every subset also covers a reassociated reduction.
        need(rows > 0 and width > 0 and width*127**2 < (1 << 31), name+" I32 bound")
        self.matrix = np.empty((rows, width), dtype=np.int32)
        for i in range(rows):
            self.matrix[i] = layer.row(name, i)[1]
        self.scales = layer.vector(name+".scale")
        need(len(self.scales) == rows, name+" scales")

    def apply(self, x, detail=None):
        need(len(x) == self.matrix.shape[1], self.name+" width")
        scale, codes = scalar.quantize(x)
        dots = np.matmul(self.matrix, np.asarray(codes, dtype=np.int32), dtype=np.int32)
        if detail is not None:
            for row, (w, dot) in enumerate(zip(self.matrix, dots, strict=True)):
                exact = sum(a*b for a, b in zip(w.tolist(), codes, strict=True))
                need(exact == int(dot), f"{self.name} row {row} I32 dot")
            detail.update(scale_f32le=scalar.F32.pack(scale).hex(),
                          codes_sha256=sha256(packed("b", codes)).hexdigest(),
                          dots_sha256=sha256(dots.astype("<i4", copy=False).tobytes()).hexdigest(),
                          first_dot=int(dots[0]), last_dot=int(dots[-1]))
        return [scalar.dequantize(dot, w, scale) for dot, w in zip(dots.tolist(), self.scales, strict=True)]


class PostAttention:
    def __init__(self, layer):
        self.layer = layer
        self.matrices = {name: Projection(layer, key) for name, key in MATRICES.items()}
        self.scales = layer.vector(image.EMBED+".scale")
        self.norm = layer.vector(scalar.LAYER+"post_attention_layernorm.weight")

    def step(self, token, heads, detail=None):
        def project(name, x):
            witness = detail.setdefault(name, {}) if detail is not None else None
            return self.matrices[name].apply(x, witness)

        _, row = self.layer.row(image.EMBED, token)
        need(self.scales[token] > 0, "embedding scale")
        embedding = [f32(v*self.scales[token]) for v in row]
        o = project("o", heads)
        h = [f32(a+b) for a, b in zip(embedding, o, strict=True)]
        post = scalar.norm(h, self.norm)
        gate = project("gate", post)
        up = project("up", post)
        silu = [scalar.silu(g) for g in gate]
        product = [f32(g*u) for g, u in zip(silu, up, strict=True)]
        down = project("down", product)
        x = [f32(a+b) for a, b in zip(h, down, strict=True)]
        return dict(embedding=embedding, heads=heads, o=o, h=h, post_norm=post,
                    gate=gate, up=up, silu=silu, product=product, down=down, x=x)


CORE = ("heads", "h", "x")
INTERMEDIATE = ("embedding", "o", "post_norm", "gate", "up", "silu", "product", "down")
WIDTHS = {k: 1536 if k in ("gate", "up", "silu", "product") else 576 for k in CORE+INTERMEDIATE}
DOWN_ZERO = {"w8a8": "5ee84c754d2c83c2f3a207be0034ab83df688019359a7e4f3cbe1b394752e567",
             "w4a8": "f1fb20e4dc849fcc126f5488bdfa048f9a1d2793fa99266d1c2544470819219b"}


def coordinates(pos):
    # Four-node paired/stream plan, one-based batch within the current position.
    extra = 9*(pos//128)
    return dict(position=pos, batches=304+extra, silu_batch=249+extra)


def header(obs, precision, ids):
    total = sum(coordinates(p)["batches"] for p in range(512))
    fixed = dict(schema="siant-layer0-probe-1", scope="embedding-through-layer0-residual",
                 model_id=image.MODEL, precision=precision, nodes=4, schedule="paired", norm_policy="stream",
                 layer=0, positions=512, kv_block=128, hidden=576, intermediate=1536, batches=total)
    fields(obs, fixed, ("input_ids", "rows", "selections"), precision)
    need(lock.canonical(obs["input_ids"]) == lock.canonical(ids), "different input trajectory")
    for key in ("rows", "selections"):
        need(type(obs[key]) is list and len(obs[key]) == 512, "incomplete "+key)


def compare_row(pos, row, middle, expected):
    where = f"layer 0 position {pos}"
    fields(row, coordinates(pos), [k+"_f32le" for k in CORE], where)
    fields(middle, dict(position=pos), [k+"_f32le" for k in INTERMEDIATE], where+" intermediate")
    raw = {}
    for name, width in WIDTHS.items():
        need(len(expected[name]) == width, where+" reference width "+name)
        raw[name] = packed("f", expected[name])
        source = row if name in CORE else middle
        same_hex(source[name+"_f32le"], raw[name], where+" "+name, 4)
    return raw


def verify(obs, precision, ids, heads, layer):
    header(obs, precision, ids)
    model = PostAttention(layer)
    hashes = {k: sha256() for k in WIDTHS}
    samples = []
    for pos, (token, vector, row, extra) in enumerate(zip(ids, heads, obs["rows"], obs["selections"], strict=True)):
        detail = {} if pos in SAMPLES else None
        expected = model.step(token, vector, detail)
        raw = compare_row(pos, row, extra, expected)
        for name, data in raw.items():
            hashes[name].update(data)
        if detail is not None:
            channels = {k: dict(sha256=sha256(v).hexdigest(), first_f32le=v[:4].hex(), last_f32le=v[-4:].hex())
                        for k, v in raw.items()}
            samples.append(dict(**coordinates(pos), input_id=token, vectors=channels,
                                reference_only_integer_checks=detail))
    digest = {k: h.hexdigest() for k, h in hashes.items()}
    need(digest["heads"] == HEADS[precision], "changed attention input")
    need(samples[0]["vectors"]["down"]["sha256"] == DOWN_ZERO[precision], "changed initial Down")
    return dict(precision=precision, batches=obs["batches"], checked_binary32=512*sum(WIDTHS.values()),
                scalar_integer_dots=sum(len(model.matrices[k].scales) for k in MATRICES)*len(samples),
                tensors_sha256=digest, samples=samples)


def progress(*text):
    print(datetime.now(timezone.utc).isoformat(timespec="seconds"), *text, file=sys.stderr, flush=True)


def check(args, precision, plans):
    key = f"canonical-{precision}-paired"
    source = plans["cases"][key]
    ids = attention.stream_timing.evidence(args.timing/"sources", key, plans)["input_ids"]
    wire = "".join(f"{i}\n" for i in ids).encode("ascii")
    progress(precision, "start, stdin SHA-256", sha256(wire).hexdigest())
    folder = args.models/precision
    path = folder/"manifest.json"
    # history verifies the pinned manifest, image bytes and tokenizer.
    heads = all_heads(attention.history(path, precision, ids), precision)
    spec = image.load_manifest(path, verify_image=False)
    raw = subprocess.check_output([args.probe, "smollm2", precision, folder/"weights.bin"], input=wire)
    with image.checked_open(folder/"weights.bin", size=spec["image"]["bytes"]) as weights:
        layer = scalar.Layer(weights, spec["tensors"])
        report = verify(image.read_json(raw), precision, ids, heads, layer)
    report.update(manifest_sha256=lock.MANIFESTS[precision[:2]], weights_sha256=source["image_sha256"],
                  trajectory_sha256=source["vintage_host_sha256"], input_ids_sha256=source["steady"]["input_ids_sha256"],
                  probe_stdin_sha256=sha256(wire).hexdigest(), probe_stdout_sha256=sha256(raw).hexdigest())
    progress(precision, "complete, layer 1 input SHA-256", report["tensors_sha256"]["x"])
    return report


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", type=Path, required=True, help="93efa2f097d5 with w8a8/ and w4a8/")
    parser.add_argument("--timing", type=Path, required=True, help="f5277be/timing with sources/")
    parser.add_argument("--probe", type=Path, required=True, help="siant-layer0-probe executable")
    args = parser.parse_args()
    try:
        args.models = args.models.resolve(strict=True)
        args.probe = args.probe.resolve(strict=True)
        plans = attention.stream_timing.read(args.timing/"sources/plans.json", attention.PLANS)
        binary = image.file_digest(args.probe, args.probe.stat().st_size)
        cases = [check(args, p, plans) for p in ("w8a8", "w4a8")]
        files = [Path(p) for p in (__file__, ordered.__file__, scalar.__file__, attention.__file__)]
        report = dict(schema="siant-quantized-layer0-1", model_id=image.MODEL, revision=image.REVISION,
                      scope="embedding-through-layer0-residual", nodes=4, schedule="paired", norm_policy="stream",
                      layer=0, positions=512, kv_block=128, widths=WIDTHS,
                      plans_sha256=attention.PLANS, probe_sha256=binary, numpy=np.__version__,
                      reference_sha256={p.name: sha256(p.read_bytes()).hexdigest() for p in files},
                      ordered_bitwise_equal=True, measured_hardware=False, cases=cases)
        print(lock.canonical(report).decode())
    except (OSError, ValueError, OverflowError, subprocess.CalledProcessError, struct.error) as exc:
        parser.exit(1, f"layer-0 check failed: {exc}\n")


if __name__ == "__main__":
    main()
