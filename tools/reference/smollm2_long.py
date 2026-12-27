#!/usr/bin/env python3
"""Offline D5 audit of two frozen Transformers routes on the same F32 greedy history."""
import argparse
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import torch
import transformers
from transformers.models.llama.modeling_llama import apply_rotary_pos_emb

import smollm2_cpu as cpu
import smollm2_greedy as greedy
import smollm2_quality as quality
from siant_image import CONFIG, REVISION, SOURCES, checked_open, read_json, require
from smollm2_reductions import FIXED, IMAGE, NATIVE, ORDERED
from smollm2_zero import ARCHIVES

TEACHER = "93ac969/teacher.json"
LONG = "53155b3/greedy/canonical-f32/full"
SHORT = "d4273f8/canonical/f32-forced/run"
LOCK = {
    TEACHER: "369f6121e64814379cb9f8f631a3519db4c6b36d76692afcd9b21421c335637e",
    "53155b3/greedy/canonical-f32/context-report.json":
        "84fa766d68efdfea7369ffa4a7ca7090ad5dd282e43a72276310d2cf22ca6df3",
    "dc076eb/long/canonical-f32-pipeline.json":
        "dc26811b5f1a5dd44eb21448760592450d439ac2bec8d58e6fa06723b6e21b30",
    "dc076eb/long/canonical-f32-paired.json":
        "d8ffa368a0b382cec66a0aa9fb6bca3ccd18fe45681269b6c36121bcc965afc9",
}
ORACLES = {
    "smollm2_cpu.py": "e6f61459d6810e1dc14c7f661f90659e0e21ee8074942874662174bb14ea79e9",
    "smollm2_quality.py": "6b0b62fe67584810c64c55fa277bf4b17cea45062aafd34467911ab8ad57972a",
    "smollm2_greedy.py": "b8e6b0d1313a53b51ea7d51ff6d1a4f1806ced39600e56b72df51b9a40087900",
}
ATOL, RTOL = 0.0001, 0.001
FIELDS = cpu.FIELDS
WIDTH = sum(FIELDS.values())
HIDDEN = WIDTH*30
VOCAB = 49152
SIZE = HIDDEN+VOCAB
BLOCKS = ((0, 128), (128, 256), (256, 384), (384, 512))
BOUNDARIES = (0, 4, 5, 6, 127, 128, 255, 256, 383, 384, 510, 511)


def checked(path, expected):
    with checked_open(path, limit=8 << 20) as stream:
        raw = stream.read()
    require(sha256(raw).hexdigest() == expected, f"archive changed: {path.name}")
    return read_json(raw)


def ordered_source(runs, name, ids):
    length, raw_sha, cert_sha = ARCHIVES[name]
    cert = checked(runs/name/"reference-check.json", cert_sha)
    require(cert["image_sha256"] == IMAGE and cert["validation_sha256"] == raw_sha and
            cert["input_ids"] == ids and cert["numeric_valid"] is True and
            cert["differing_binary32"] == 0 and cert["elements"] == SIZE*length,
            "incorrect ordered reference binding")
    data = cpu.Validation(runs/name/"validation.json")
    require(data.digest == raw_sha and len(data) == len(ids) == length, "modified ordered trace")
    return data


def pack(step, i, token):
    """Field-major K then V inside each layer, as in the original seven-input diagnosis."""
    require((step["position"], step["input_id"], step["past_after"]) == (i, token, i+1) and
            len(step["layers"]) == 30, "position, ID or layer count")
    arrays = []
    for j, layer in enumerate(step["layers"]):
        require(layer["layer"] == j, "layer order")
        for field, size in FIELDS.items():
            array = np.asarray(layer[field], dtype="<f4")
            require(array.shape == (size,), "wrong field width")
            arrays.append(array)
    logits = np.asarray(step["logits"], dtype="<f4")
    require(logits.shape == (VOCAB,), "logits shape")
    row = np.concatenate(arrays+[logits])
    require(np.isfinite(row).all(), "nonfinite checkpoint")
    return row


def firmware_bytes(row):
    """Same numerical positions, with K and V interleaved by KV head for firmware."""
    layers = row[:HIDDEN].reshape(30, WIDTH)
    kv = layers[:, 1152:1536].reshape(30, 2, 3, 64).transpose(0, 2, 1, 3)
    hidden = np.concatenate((layers[:, :1152], kv.reshape(30, 384), layers[:, 1536:]), axis=1)
    return hidden.tobytes()+row[HIDDEN:].tobytes()


def hidden_rows(graph, inputs):
    # Read the original Framework hooks; RoPE is reconstructed with the same
    # Transformers function used by Framework.checkpoints, outside the model.
    cos, sin = graph.rotary
    arrays = []
    for point in graph.points:
        q, k = [point[key].reshape(1, inputs, -1, 64).transpose(1, 2) for key in ("q", "k")]
        qr, kr = apply_rotary_pos_emb(q, k, cos, sin)
        arrays.extend((point["q"][0], qr.transpose(1, 2).reshape(inputs, -1),
                       kr.transpose(1, 2).reshape(inputs, -1), point["v"][0],
                       point["heads"][0], point["h"][0], point["x"][0]))
    result = torch.cat(arrays, dim=1).numpy()
    require(result.shape == (inputs, HIDDEN) and result.dtype == np.float32, "hook shapes")
    return result


def capture_greedy(graph):
    """Run the original free generation before reading any simulator-generated IDs.

    Keep only the native arrays in RAM (~287 MiB). The first four logits are
    not emitted with logits_to_keep=1. Leave them NaN and exclude them explicitly.
    """
    history = []
    rows = np.full((512, SIZE), np.nan, dtype="<f4")

    def capture(_model, _args, kwargs, output):
        p = len(history)
        n = 5 if p == 0 else 1
        tokens = kwargs["input_ids"][0].tolist()
        require(len(tokens) == n and p+n <= 512 and kwargs["use_cache"] is True and
                kwargs["cache_position"].tolist() == list(range(p, p+n)) and
                output.logits.shape == (1, 1, VOCAB), "unexpected generate call")
        history.extend(tokens)
        rows[p:p+n, :HIDDEN] = hidden_rows(graph, n)
        rows[p+n-1, HIDDEN:] = output.logits[0, 0].numpy()

    start = torch.tensor([greedy.PROMPT])
    config = transformers.GenerationConfig(
        max_new_tokens=greedy.LIMIT, do_sample=False, num_beams=1, use_cache=True,
        eos_token_id=greedy.EOS, bos_token_id=CONFIG["bos_token_id"], pad_token_id=greedy.EOS,
        repetition_penalty=1.0, no_repeat_ngram_size=0, output_logits=True,
        return_dict_in_generate=True)
    hook = graph.model.register_forward_hook(capture, with_kwargs=True)
    try:
        with torch.inference_mode():
            result = graph.model.generate(input_ids=start, attention_mask=torch.ones_like(start),
                                          generation_config=config)
    finally:
        hook.remove()
    path = result.sequences[0].tolist()
    require(len(path) == 513 and path[:-1] == history and path[:5] == greedy.PROMPT,
            "changed cache history")
    logits = torch.cat(result.logits, dim=0).numpy()
    require(np.isnan(rows[:4, HIDDEN:]).all() and
            logits.tobytes() == rows[4:, HIDDEN:].tobytes(), "incorrect captured logits")
    return history, path[5:], rows


def rank(logits):
    require(logits.shape == (VOCAB,) and np.isfinite(logits).all(), "bad score vector")
    top = int(logits.argmax())
    rest = logits.copy()
    rest[top] = -np.inf
    second = int(rest.argmax())
    return dict(top1=top, top2=second, gap=float(logits[top])-float(logits[second]),
                top1_f32le=logits[top].tobytes().hex(), top2_f32le=logits[second].tobytes().hex())


def locate(index):
    if index >= HIDDEN:
        return None, "logits", index-HIDDEN
    layer, j = divmod(index, WIDTH)
    for field, n in FIELDS.items():
        if j < n:
            return layer, field, j
        j -= n
    raise ValueError("missing coordinate")


def field_indices():
    indices = np.arange(SIZE, dtype=np.int32)
    matrix = indices[:HIDDEN].reshape(30, WIDTH)
    first = 0
    groups = {}
    for name, n in FIELDS.items():
        groups[name] = matrix[:, first:first+n].ravel()
        first += n
    groups["logits"] = indices[HIDDEN:]
    return groups


SLOTS = field_indices()


def separation(point):
    """Exact distance between two real acceptance intervals, using decimal constants."""
    u, v = Fraction(point["ordered"]), Fraction(point["native"])
    a, b = Fraction(1, 10000), Fraction(1, 1000)
    gap = abs(u-v)-(2*a+b*(abs(u)+abs(v)))
    require(gap > 0, "acceptance intervals intersect")
    return dict(**point, gap_numerator=gap.numerator, gap_denominator=gap.denominator,
                gap=float(gap))


def pick(totals, key, point, attr=None):
    if point is not None and (totals[key] is None or
                              (attr is not None and point[attr] > totals[key][attr])):
        totals[key] = point


class Audit:
    """Accumulate checkpoint statistics per field, layer and position in binary64."""
    def __init__(self, name):
        self.name = name
        self.steps = []
        self.fields = {key: dict(elements=0, outside=0, first=None, worst=None, max_abs=None)
                       for key in SLOTS}
        self.layers = np.zeros(30, dtype=np.int64)
        self.native_sha = sha256()
        self.ordered_sha = sha256()
        self.score_sha = sha256()
        self.witness = None

    def add(self, ordered, native, step):
        pos = len(self.steps)
        with_logits = self.name != "cached" or pos >= 4
        expected = SIZE if with_logits else HIDDEN
        require(step["position"] == pos and ordered.shape == (SIZE,) and native.shape == (expected,)
                and ordered.dtype == native.dtype == np.float32 and np.isfinite(ordered).all()
                and np.isfinite(native).all(), "wrong numerical input or shape")
        x, y = ordered[:expected].astype(np.float64), native.astype(np.float64)
        error = np.abs(x-y)
        allowance = ATOL + RTOL*np.abs(x)
        ratio = error/allowance
        bad = error > allowance
        separated = error - (allowance + (ATOL + RTOL*np.abs(y)))

        def describe(i):
            i = int(i)
            layer, field, index = locate(i)
            result = dict(position=pos, layer=layer, field=field, index=index,
                          ordered=float(x[i]), native=float(y[i]), allowed=float(allowance[i]),
                          absolute_error=float(error[i]), ratio=float(ratio[i]))
            if layer is not None:
                result["layer_producer_batch"] = step["layers"][layer]["producer_batch"]
                if field in ("q", "q_rope", "k", "v", "heads"):
                    result.update(head=index//64, lane=index % 64)
            return result

        counts = {}
        for key, slots in SLOTS.items():
            if key == "logits" and not with_logits:
                continue
            summary = self.fields[key]
            summary["elements"] += len(slots)
            indices = np.flatnonzero(bad[slots])
            counts[key] = int(indices.size)
            summary["outside"] += counts[key]
            if indices.size:
                pick(summary, "first", describe(slots[indices[0]]))
            pick(summary, "worst", describe(slots[ratio[slots].argmax()]), "ratio")
            pick(summary, "max_abs", describe(slots[error[slots].argmax()]), "absolute_error")
        self.layers += bad[:HIDDEN].reshape(30, WIDTH).sum(axis=1)
        outside = np.flatnonzero(bad)
        require(len(outside) == sum(counts.values()), "field counts disagree")
        i = int(separated.argmax())
        if separated[i] > 0 and (self.witness is None or separated[i] > self.witness["gap"]):
            self.witness = separation(describe(i))
        self.ordered_sha.update(ordered[:expected])
        self.native_sha.update(native)
        if with_logits and pos >= 4:
            self.score_sha.update(native[HIDDEN:])
        self.steps.append(dict(
            position=pos, input_id=step["input_id"], elements=expected,
            outside=len(outside), outside_by_field=counts,
            differing_binary32=int(np.count_nonzero(ordered[:expected].view("u4") != native.view("u4"))),
            first=describe(outside[0]) if len(outside) else None,
            worst=describe(ratio.argmax()), max_abs=describe(error.argmax()),
            ordered=rank(ordered[HIDDEN:]), native=rank(native[HIDDEN:]) if with_logits else None,
            native_sha256=sha256(native).hexdigest(), ordered_sha256=sha256(ordered[:expected]).hexdigest()))
        return bad

    def finish(self):
        rows = self.steps
        scored = [r for r in rows if r["native"] is not None]
        choices = [r for r in scored if r["position"] >= 4]
        total = sum(r["outside"] for r in rows)
        require(total == sum(f["outside"] for f in self.fields.values()) ==
                int(self.layers.sum()) + self.fields["logits"]["outside"], "aggregate mismatch")

        def group(rr):
            return dict(elements=sum(r["elements"] for r in rr), outside=sum(r["outside"] for r in rr),
                        positions_outside=sum(r["outside"] > 0 for r in rr),
                        logits_outside=sum(r["outside_by_field"].get("logits", 0) for r in rr))

        def margins(which):
            idx = min(choices, key=lambda r: r[which]["gap"])
            return dict(position=idx["position"], **idx[which])

        return dict(**group(rows), numeric_valid=(total == 0), fields=self.fields,
                    outside_by_layer=self.layers.tolist(), steps=rows,
                    first=next((r["first"] for r in rows if r["first"]), None),
                    worst=max((r["worst"] for r in rows), key=lambda rec: rec["ratio"]),
                    max_abs=max((r["max_abs"] for r in rows), key=lambda rec: rec["absolute_error"]),
                    disjoint_witness=self.witness,
                    native_sha256=self.native_sha.hexdigest(), ordered_sha256=self.ordered_sha.hexdigest(),
                    selection_logits_sha256=self.score_sha.hexdigest(), scored_positions=len(scored),
                    top1_equal=sum(r["native"]["top1"] == r["ordered"]["top1"] for r in scored),
                    selections=len(choices),
                    selection_matches=sum(r["native"]["top1"] == r["ordered"]["top1"] for r in choices),
                    min_native_gap=margins("native"), min_ordered_gap=margins("ordered"),
                    blocks=[dict(start=a, end=b-1, **group(rows[a:b])) for a, b in BLOCKS if len(rows) == 512],
                    boundary_indices=[p for p in BOUNDARIES if p < len(rows)])


def control(graph, runs, threads):
    """The historical seven-token audit used two intra-op threads. Never
    substitute a different thread count or a greedy continuation for that run."""
    torch.set_num_threads(threads)
    ordered = ordered_source(runs, SHORT, FIXED)
    audit = Audit("control")
    for i, obs in enumerate(graph.checkpoints(FIXED)):
        step = ordered.at(i)
        audit.add(pack(step, i, FIXED[i]), pack(obs, i, FIXED[i]), step)
    result = audit.finish()
    require(result["ordered_sha256"] == ORDERED and
            sha256(hidden_rows(graph, 7)).digest() == native_hidden_digest(graph, FIXED),
            "seven-position assembly differs from original checkpoints")
    if threads == 2:
        require(result["native_sha256"] == NATIVE and result["outside"] == 20,
                "the archived two-thread control did not reproduce")
    return dict(cpu_threads=threads, input_ids=FIXED, **result)


def native_hidden_digest(graph, ids):
    state = sha256()
    for i, obs in enumerate(graph.checkpoints(ids)):
        state.update(pack(obs, i, ids[i])[:HIDDEN])
    return state.digest()


def compare_original(obs, step, record):
    """Independently exercise the original per-field checker on every full row."""
    ref = dict(step, activation_scales={}, logits=np.asarray(step["logits"], dtype="<f4"),
               layers=[{k: np.asarray(layer[k], dtype="<f4") for k in FIELDS}
                       for layer in step["layers"]])
    other = cpu.checkpoint_report(obs, ref, None, atol=ATOL, rtol=RTOL)
    require(other["elements"] == SIZE and other["differing_binary32"] == record["differing_binary32"]
            and other["numeric_valid"] == (record["outside"] == 0) and
            max(other["max_abs_by_field"].values()) == record["max_abs"]["absolute_error"],
            "disagreement with original checkpoint_report")
    if record["first"]:
        first = other["first_mismatch"]
        require(all(first[k] == record["first"][k] for k in
                    ("position", "layer", "field", "index", "absolute_error", "allowed")),
                "first failure differs from original checker")


def verify_firmware(host, p, ordered, wire, step):
    row = host["steps"][p]
    require(row["position"] == p and row["input_id"] == step["input_id"] and
            row["sha256"] == sha256(wire).hexdigest() and
            row["logits_sha256"] == sha256(ordered[HIDDEN:]).hexdigest() and
            all(row[k] == step["ordered"][k] for k in ("top1", "top2", "top1_f32le", "top2_f32le")),
            f"firmware mismatch at position {p}")


def verify_teacher(report, teacher):
    require(report["selection_logits_sha256"] == teacher["logits_sha256"] and
            report["min_native_gap"]["gap"] == teacher["min_gap"] and
            report["min_native_gap"]["position"] == teacher["min_gap_index"]+4 and
            [s["native"]["top1"] for s in report["steps"][4:]] == teacher["top1"],
            "native teacher changed")


def evaluate(graph, runs):
    # Only the prompt enters generate. Simulation data is first read after the
    # unchanged Transformers model has chosen all 508 tokens with its own cache.
    ids, choices, cached_rows = capture_greedy(graph)
    teacher = checked(runs/TEACHER, LOCK[TEACHER])
    prior = teacher["runs"]["canonical-f32"]
    old, binding = greedy.compact(runs/"53155b3/greedy", "canonical-f32", teacher["corpus_sha256"])
    require(binding["context_sha256"] == LOCK["53155b3/greedy/canonical-f32/context-report.json"] and
            all(prior[k] == v for k, v in binding.items()) and
            old == choices == teacher["native"]["generated_ids"] and ids == greedy.PROMPT+old[:-1],
            "generated trajectory differs, no matched-history audit possible")
    ordered = ordered_source(runs, LONG, ids)
    hosts = [checked(runs/key, digest)["host"] for key, digest in LOCK.items() if key.startswith("dc076eb/")]
    require(len(hosts) == 2 and all(h["generated_ids"] == choices and h["input_ids"] == ids and
            h["image_sha256"] == IMAGE and len(h["steps"]) == 512 for h in hosts),
            "firmware history or image")
    combined = sha256()
    uncached, cached = Audit("uncached"), Audit("cached")
    shared = []
    for i, observation in enumerate(graph.checkpoints(ids)):
        step = ordered.at(i)
        ref = pack(step, i, ids[i])
        wire = firmware_bytes(ref)
        combined.update(wire)
        first = uncached.add(ref, pack(observation, i, ids[i]), step)
        record = uncached.steps[-1]
        compare_original(observation, step, record)
        for host in hosts:
            verify_firmware(host, i, ref, wire, record)
        last = HIDDEN if i < 4 else SIZE
        second = cached.add(ref, cached_rows[i, :last], step)
        shared.append(int(np.count_nonzero(first[:last] & second)))
        if i in BOUNDARIES:
            print(i, "outside", record["outside"], cached.steps[-1]["outside"], flush=True)
    require(len(shared) == 512 and all(combined.hexdigest() == h["checkpoints_sha256"] for h in hosts),
            "incomplete comparison or incorrect combined checkpoint hash")
    full, incremental = uncached.finish(), cached.finish()
    verify_teacher(full, teacher["native"]["uncached"])
    verify_teacher(incremental, teacher["native"]["cached"])
    return dict(input_ids=ids, generated_ids=choices, firmware_sha256=combined.hexdigest(),
                uncached=full, cached=incremental, common_outside_by_position=shared)


def run(source, runs):
    require(sys.byteorder == "little" and
            (torch.__version__, transformers.__version__, np.__version__) ==
            ("2.8.0+cpu", "4.52.4", "1.26.4"), "wrong CPU reference environment")
    for name, expected in ORACLES.items():
        require(sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() == expected,
                "changed reference source")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    graph = quality.Framework(source)
    require(graph.model.config._attn_implementation == "eager" and CONFIG["vocab_size"] == VOCAB and
            graph.encode("The capital of France is") == greedy.PROMPT, "framework configuration")
    result = evaluate(graph, runs)
    single = control(graph, runs, 1)
    historic = control(graph, runs, 2)
    torch.set_num_threads(1)
    return dict(schema="siant-d5-native-long-1", diagnostic_only=True, measured_hardware=False,
                numeric_valid=result["uncached"]["numeric_valid"], revision=REVISION,
                image_sha256=IMAGE, weights_sha256=SOURCES["model.safetensors"][1],
                torch=torch.__version__, transformers=transformers.__version__, numpy=np.__version__,
                cpu_threads=1, attention="eager", dtype="float32", reference="ordered-binary32",
                atol=ATOL, rtol=RTOL, field_widths={**FIELDS, "logits": VOCAB},
                archive_sha256=LOCK, references=ORACLES,
                validation={k: dict(positions=ARCHIVES[k][0], raw_sha256=ARCHIVES[k][1],
                                    reference_sha256=ARCHIVES[k][2]) for k in (SHORT, LONG)},
                control_1=single, control_2=historic,
                uncached_shape=dict(inputs=[512], use_cache=False, logits=512),
                cached_shape=dict(prefill=5, single_steps=507, use_cache=True, logits=508,
                                  missing_logits=[0, 1, 2, 3]), **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="local locked BF16 source")
    parser.add_argument("--runs", required=True, type=Path, help="root of the frozen Linux archives")
    parser.add_argument("--output", required=True, type=Path, help="new JSON file")
    args = parser.parse_args()
    require(not args.output.exists(), "refusing to overwrite output")
    result = run(args.source, args.runs)
    raw = (json.dumps(result, separators=(",", ":"), allow_nan=False, sort_keys=True)+"\n").encode()
    with args.output.open("xb") as output:
        output.write(raw)
    for name in ("control_2", "control_1", "uncached", "cached"):
        section = result[name]
        print(name, section["outside"], "/", section["elements"], "numeric_valid", section["numeric_valid"])
    print("sha256", sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
