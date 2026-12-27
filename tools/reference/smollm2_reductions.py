#!/usr/bin/env python3
"""Compare three isolated projection reductions against *unchanged* eager and ordered models."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np
import torch
import transformers

from f32_reductions import FLAGS, METHODS, SOURCE, build, digest
from smollm2_cpu import FIELDS, Image, Sequence
from smollm2_quality import Framework, weight_check
from smollm2_rounding import diagnose, full_prefix64
from siant_image import EMBED, REVISION, require

CONFIG = Path(__file__).resolve().parents[2]/"configs/models"
CORPORA = {
    "smollm2-corpus.json": "06d0fa837309240ea57891f2a525b8da5a92e682bc8be1322a617386f1afef94",
    "channel-balance.json": "d012150724d6fb70fad7f32cfd9cbe6d5a8c016f25f00aa57830459fbb424dcc",
}
# Same order as smollm2_interventions.compare_bits, not the interleaved K/V firmware log.
FIXED = [504, 3575, 282, 4649, 314, 7042, 30]
NATIVE = "ad690a5197995d1ac471d87cbcaa595edc8470b1af78598ec05bcb1fd011effd"
ORDERED = "f40262732a0984880b3c3e33d39673014515b45551097a944d8ed55772d5d2d1"
IMAGE = "9056f31801140a6c7063b7ae535a19adf6fc5c913be712f3ba5c170c9ae3a694"
ATOL, RTOL = 1e-4, 1e-3
LAYER = sum(FIELDS.values())
POSITION = 30*LAYER + 49152
# Freeze representative complete rows, including the first ordered residual failure.
CAPTURE = {(0, "model.layers.0.self_attn.q_proj.weight"): 0,
           (0, "model.layers.12.mlp.down_proj.weight"): 116,
           (6, "model.layers.29.mlp.down_proj.weight"): 575,
           (6, EMBED): 49151}


class Projection:
    """Change the linear reduction only. Sequence still owns attention, cache and norm."""
    def __init__(self, image, matrix, method, examples):
        self.image, self.matrix, self.method = image, matrix, method
        self.embed, self.norm = image.embed, image.norm
        self.examples = examples
        self.position = self.calls = 0

    def linear(self, key, x, scales):
        w = self.image.tensors[key]
        require(not scales and w.ndim == 2 and x.shape == (w.shape[1],) and
                w.dtype == x.dtype == np.float32 and w.flags.c_contiguous and
                x.flags.c_contiguous and w.flags.aligned and x.flags.aligned, "bad projection")
        output = np.empty(w.shape[0], dtype=np.float32)
        require(self.matrix(w.ctypes.data, x.ctypes.data, output.ctypes.data, *w.shape,
                            METHODS.index(self.method)) == 1, f"projection failed at {key}")
        index = CAPTURE.get((self.position, key))
        if self.examples is not None and index is not None:
            self.examples.append(dict(method=self.method, position=self.position, key=key,
                                      index=index, width=w.shape[1], weight=w[index].tobytes().hex(),
                                      input=x.tobytes().hex(), output=output[index].tobytes().hex()))
        self.calls += 1
        return output

    def run(self, ids):
        sequence = Sequence(self)
        steps = []
        for pos, token in enumerate(ids):
            self.position = pos
            steps.append(sequence.step(token))
        require(self.calls == 211*len(ids), "missing projection")
        return steps


def flatten(steps, dtype=np.float32):
    arrays = []
    for step in steps:
        require(len(step["layers"]) == 30, "missing layer")
        for layer in step["layers"]:
            for key, size in FIELDS.items():
                value = layer[key]
                require(value.shape == (size,) and value.dtype == dtype, "bad checkpoint")
                arrays.append(value)
        require(step["logits"].shape == (49152,) and step["logits"].dtype == dtype, "bad logits")
        arrays.append(step["logits"])
    result = np.concatenate(arrays)
    require(result.size == POSITION*len(steps) and np.isfinite(result).all(), "nonfinite checkpoint")
    return result


def locate(index):
    p, rem = divmod(int(index), POSITION)
    if rem >= LAYER*30:
        return dict(position=p, layer=None, field="logits", index=rem-LAYER*30)
    layer, local = divmod(rem, LAYER)
    for field, width in FIELDS.items():
        if local < width:
            return dict(position=p, layer=layer, field=field, index=local)
        local -= width
    raise ValueError("bad offset")


def tol(values):
    return ATOL + RTOL*np.abs(values)


def top(values):
    return np.argmax(values.reshape(-1, POSITION)[:, -49152:], axis=1)


def compare(native, ordered, current, precise):
    """Freeze each original allowance, and check both conventional directions as well."""
    allowance = tol(ordered)
    old = np.abs(native-ordered) > allowance
    error = np.abs(native-current)
    ratio = error/allowance
    bad = error > allowance
    eager_drift = np.abs(native-precise) > tol(precise)
    trial_drift = np.abs(current-precise) > tol(precise)
    where = np.flatnonzero(bad)
    largest = int(np.argmax(ratio))
    best = top(current)

    def describe(index):
        return dict(**locate(index), native=float(native[index]), ordered=float(ordered[index]),
                    candidate=float(current[index]), fp64=float(precise[index]),
                    allowed=float(allowance[index]), absolute_error=float(error[index]),
                    ratio=float(ratio[index]), ordered_outside=bool(old[index]),
                    native_outside_fp64=bool(eager_drift[index]),
                    candidate_outside_fp64=bool(trial_drift[index]))

    return dict(
        elements=int(current.size), outside=int(where.size),
        native_to_candidate=int(np.sum(error > tol(current))),
        candidate_to_native=int(np.sum(error > tol(native))),
        candidate_to_fp64=int(np.sum(trial_drift)),
        removed=int(np.sum(old & ~bad)), retained=int(np.sum(old & bad)),
        introduced=int(np.sum(~old & bad)),
        also_native_outside_fp64=int(np.sum(bad & eager_drift)),
        also_candidate_outside_fp64=int(np.sum(bad & trial_drift)),
        over_half_budget=int(np.sum(ratio > .5)), over_twice_budget=int(np.sum(ratio > 2)),
        worst_ratio=describe(largest), max_abs_error=float(error.max()),
        max_logit_error=float(error.reshape(-1, POSITION)[:, -49152:].max()),
        top1=best.tolist(), top1_equal=int(np.sum(best == top(native))),
        outside_coordinates=[describe(i) for i in where])


def evaluate(group, i, ids, hf, image, matrix, rows):
    original = list(hf.checkpoints(ids))
    seq = Sequence(image)
    control = [seq.step(t) for t in ids]
    native, ordered = flatten(original), flatten(control)
    native_hash, ordered_hash = sha256(native).hexdigest(), sha256(ordered).hexdigest()
    if group == "fixed":
        require(ids == FIXED and native_hash == NATIVE and ordered_hash == ORDERED,
                "fixed checkpoint identity differs from the archived unmodified graph")
    reference = full_prefix64(image, ids)
    precise = flatten(reference, np.float64)
    native64, ordered64 = native.astype(np.float64), ordered.astype(np.float64)
    record = dict(group=group, sample=i, input_ids=ids, elements=native.size,
                  native_sha256=native_hash, ordered_sha256=ordered_hash,
                  native_top1=top(native).tolist(), fp64_top1=top(precise).tolist(),
                  native_to_fp64=diagnose(original, reference)["outside"], reductions={})
    for method in METHODS:
        result = Projection(image, matrix, method, rows).run(ids)
        values = flatten(result)
        if method == "ordered":
            require(np.array_equal(values.view(np.uint32), ordered.view(np.uint32)),
                    "C ordered control differs from independent ordered Sequence")
        comparison = compare(native64, ordered64, values.astype(np.float64), precise)
        require(comparison["native_to_candidate"] == diagnose(original, result)["outside"],
                "mismatch against existing diagnose()")
        comparison["checkpoint_sha256"] = sha256(values).hexdigest()
        record["reductions"][method] = comparison
    return record


def summarize(records):
    positions = sum(len(r["input_ids"]) for r in records)
    total = sum(r["elements"] for r in records)
    summary = dict(samples=len(records), positions=positions, elements=total,
                   native_to_fp64=sum(r["native_to_fp64"] for r in records), reductions={})
    for method in METHODS:
        runs = [r["reductions"][method] for r in records]
        bad = [p for row in runs for p in row["outside_coordinates"]]
        counts = {key: sum(r[key] for r in runs) for key in (
            "outside", "native_to_candidate", "candidate_to_native", "candidate_to_fp64",
            "retained", "removed", "introduced", "also_native_outside_fp64",
            "also_candidate_outside_fp64", "over_half_budget", "over_twice_budget", "top1_equal")}
        require(counts["outside"] == len(bad) == counts["retained"] + counts["introduced"],
                "inconsistent count")
        summary["reductions"][method] = dict(
            **counts, samples_outside=sum(bool(r["outside"]) for r in runs),
            within_frozen_budget=counts["outside"] == 0,
            max_abs_error=max(r["max_abs_error"] for r in runs),
            max_logit_error=max(r["max_logit_error"] for r in runs),
            max_ratio=max(r["worst_ratio"]["ratio"] for r in runs),
            by_field=dict(Counter(p["field"] for p in bad)),
            by_layer=dict(Counter(str(p["layer"]) for p in bad)),
            by_position=dict(Counter(str(p["position"]) for p in bad)))
    return summary


def corpus(hf, include_holdout):
    require(all(digest(CONFIG/key) == value for key, value in CORPORA.items()), "changed corpus")
    short = json.loads((CONFIG/"smollm2-corpus.json").read_bytes())
    held = json.loads((CONFIG/"channel-balance.json").read_bytes())["holdout"]
    require(short["prompt_ids"] + short["forced_ids"] == hf.encode(short["samples"][0]) == FIXED,
            "changed fixed prompt")
    yield "fixed", 0, FIXED
    if include_holdout:
        for i, sample in enumerate(short["samples"][1:], 1):
            yield "extra", i, hf.encode(sample)
        for i, sample in enumerate(held):
            yield "holdout", i, hf.encode(sample)


def write(path, record):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new directory")
    parser.add_argument("--holdout", action="store_true", help="include 7 extra and 24 held-out texts")
    args = parser.parse_args()
    require(sys.byteorder == "little" and torch.__version__ == "2.8.0+cpu" and
            transformers.__version__ == "4.52.4" and np.__version__ == "1.26.4", "wrong environment")
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    args.output.mkdir(parents=True, exist_ok=False)
    image = Image(args.model)
    require(image.precision == "f32" and image.spec["image"]["sha256"] == IMAGE, "expected locked F32")
    framework = Framework(args.source)
    report = dict(schema_version=1, kind="smollm2-f32-reductions", diagnostic_only=True,
                  measured_hardware=False, modifies_v01=False, revision=REVISION,
                  torch=torch.__version__, transformers=transformers.__version__, numpy=np.__version__,
                  compiler=subprocess.check_output(["gcc", "--version"], text=True).splitlines()[0],
                  flags=FLAGS, kernel_sha256=digest(SOURCE), corpora_sha256=CORPORA,
                  image_sha256=IMAGE, weight_check=weight_check(framework, image),
                  atol=ATOL, rtol=RTOL, frozen_allowance="atol + rtol * abs(ordered)",
                  field_order=list(FIELDS)+["logits"], summaries={}, samples=[])
    rows = []
    with TemporaryDirectory() as scratch:
        matrix = build(Path(scratch))
        for group, i, ids in corpus(framework, args.holdout):
            record = evaluate(group, i, ids, framework, image, matrix, rows if group == "fixed" else None)
            report["samples"].append(record)
            print(group, i, len(ids), {key: row["outside"] for key, row in record["reductions"].items()},
                  flush=True)
    for group in ("fixed", "extra", "holdout"):
        records = [r for r in report["samples"] if r["group"] == group]
        if records:
            report["summaries"][group] = summarize(records)
    # A successful diagnostic is not a passing result at the unchanged original gate.
    fixed = report["summaries"]["fixed"]
    report["numeric_valid"] = fixed["reductions"]["ordered"]["native_to_candidate"] == 0
    require(fixed["elements"] == 1029504 and fixed["reductions"]["ordered"]["outside"] == 20,
            "unexpected archived control")
    require(len(rows) == len(CAPTURE)*len(METHODS), "missing row witness")
    witness = args.output/"rows.json"
    write(witness, dict(kernel_sha256=digest(SOURCE), image_sha256=IMAGE, rows=rows))
    report["rows_sha256"] = digest(witness)
    write(args.output/"report.json", report)


if __name__ == "__main__":
    main()
