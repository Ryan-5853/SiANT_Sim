#!/usr/bin/env python3
"""Trace actual eager attention invocations against the locked firmware byte layout.

No simulator, model converter, ordered evaluator or reference hooks are imported.
Use the pinned local CPU environment and the archived input files. Only the
observer is temporary. All original operators return their unmodified values.
"""
import argparse
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
from safetensors.torch import load_file
import torch
import transformers
from transformers.models.llama import modeling_llama as llama

CONFIG = "1d556eab73b69c7f11f64c557a2f9c6f440bd4c6b89bb2584a6b498c92603843"
WEIGHTS = "80521b40281d6ce74e35c9282c22539e75aa0ac8578892b2a59955ef78d55da1"
RAW = "8a83ae1a75569148a1673a5834dfe99f9e79f868eecd881ef452026391de68a8"
PROMPT = [504, 3575, 282, 4649, 314]
POSITIONS, LAYERS, STRIDE, HIDDEN, VOCAB = 512, 30, 3264, 97920, 49152
WIDTH = HIDDEN+VOCAB


def need(condition, text):
    if not condition:
        raise ValueError(text)


def sha(path):
    h = sha256()
    with path.open("rb") as fp:
        for block in iter(lambda: fp.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def layers(data):
    a = data[..., :HIDDEN].reshape(-1, LAYERS, STRIDE)
    kv = a[:, :, 1152:1536].reshape(-1, LAYERS, 3, 2, 64)
    return dict(q=a[:, :, :576], q_rope=a[:, :, 576:1152], k=kv[:, :, :, 0, :],
                v=kv[:, :, :, 1, :], heads=a[:, :, 1536:2112], h=a[:, :, 2112:2688], x=a[:, :, 2688:])


def capture(model, cached, ids):
    data = np.full((POSITIONS, WIDTH), np.nan, dtype="<f4")
    fields = layers(data)
    offsets = Counter()
    inputs, shapes, hooks = [], [], []
    turns = 0
    rotary = llama.apply_rotary_pos_emb

    def record(layer, field, value):
        start = offsets[layer, field]
        view = fields[field][:, layer]
        chunk = value.detach().cpu().numpy()
        need(chunk.dtype == data.dtype and chunk.shape[0] == 1, "expected batch-one F32")
        end = start+chunk.shape[1]
        view[start:end] = chunk.reshape((end-start, *view.shape[1:]))
        offsets[layer, field] = end

    def observe(q, k, *args, **kwargs):
        nonlocal turns
        output = rotary(q, k, *args, **kwargs)
        layer = turns % LAYERS
        turns += 1
        for key, tensor in (("q", q), ("q_rope", output[0]), ("k", output[1])):
            record(layer, key, tensor.transpose(1, 2))
        return output

    def ids_seen(_, args):
        inputs.extend(args[0][0].tolist())
        shapes.append(args[0].shape[1])

    try:
        llama.apply_rotary_pos_emb = observe
        hooks.append(model.model.embed_tokens.register_forward_pre_hook(ids_seen))
        for i, block in enumerate(model.model.layers):
            hooks.extend([
                block.self_attn.v_proj.register_forward_hook(lambda m, a, v, i=i: record(i, "v", v)),
                block.self_attn.o_proj.register_forward_pre_hook(lambda m, a, i=i: record(i, "heads", a[0])),
                block.post_attention_layernorm.register_forward_pre_hook(lambda m, a, i=i: record(i, "h", a[0])),
                block.register_forward_hook(lambda m, a, v, i=i: record(i, "x", v[0] if isinstance(v, tuple) else v))
            ])
        with torch.inference_mode():
            if cached:
                config = transformers.GenerationConfig(max_new_tokens=508, do_sample=False, num_beams=1,
                         use_cache=True, eos_token_id=0, bos_token_id=0, pad_token_id=0, repetition_penalty=1.0,
                         no_repeat_ngram_size=0, output_logits=True, return_dict_in_generate=True)
                prompt = torch.tensor([PROMPT])
                output = model.generate(input_ids=prompt, attention_mask=torch.ones_like(prompt),
                                        generation_config=config)
                need(len(output.logits) == 508 and shapes == [5]+[1]*507, "generation lengths")
                data[4:, HIDDEN:] = torch.cat(output.logits).numpy()
                need(output.sequences[0].tolist() == PROMPT + data[4:, HIDDEN:].argmax(1).tolist(), "greedy")
            else:
                output = model(input_ids=torch.tensor([ids]), use_cache=False, return_dict=True)
                need(shapes == [512], "single forward length")
                data[:, HIDDEN:] = output.logits[0].numpy()
    finally:
        llama.apply_rotary_pos_emb = rotary
        for handle in hooks:
            handle.remove()
    need(turns == len(shapes)*LAYERS and len(offsets) == LAYERS*len(fields)
         and set(offsets.values()) == {512} and inputs == ids, "actual input history and observation counts")
    return data, turns


def field_stream(row):
    """The numerical reference groups all K then all V within each layer."""
    f = layers(row)
    output = np.concatenate([a.reshape(LAYERS, -1) for a in f.values()], axis=1)
    return output.tobytes()+row[HIDDEN:].tobytes()


def check_rank(logits, rank):
    # np.argmax returns the lowest token index on ties.
    work = logits.copy()
    for name in ("top1", "top2"):
        index = int(work.argmax())
        need(index == rank[name] and work[index].tobytes().hex() == rank[name+"_f32le"], name+" code or ID")
        work[index] = -np.inf


def compare(native, raw, report, first):
    points = {}
    rows = report["steps"]
    totals = dict(native=sha256(), ordered=sha256())
    need(len(rows) == POSITIONS, "positions")
    for i, row in enumerate(rows):
        width = WIDTH if i >= first else HIDDEN
        a, b = native[i, :width], raw[i, :width]
        need(np.isfinite(a).all() and np.isfinite(b).all(), "nonfinite readback")
        for label, array in (("native", a), ("ordered", b)):
            payload = field_stream(array)
            need(sha256(payload).hexdigest() == row[label+"_sha256"], f"{label} raw words at {i}")
            totals[label].update(payload)
        check_rank(raw[i, HIDDEN:], row["ordered"])
        bad = 10000*np.abs(a.astype(np.float64)-b) > 1+10*np.abs(b.astype(np.float64))
        counts = {k: int(t.sum()) for k, t in layers(bad).items()}
        if i >= first:
            check_rank(a[HIDDEN:], row["native"])
            counts["logits"] = int(bad[HIDDEN:].sum())
            need(int(a[HIDDEN:].argmax()) == row["native"]["top1"] == int(b[HIDDEN:].argmax()), "top-1")
        else:
            need(row["native"] is None and np.isnan(native[i, HIDDEN:]).all(), "unreturned logits")
        need(row["position"] == i and row["elements"] == width and int(bad.sum()) == row["outside"]
             and row["outside_by_field"] == counts and
             int(np.count_nonzero(a.view("<u4") != b.view("<u4"))) == row["differing_binary32"],
             f"value and bit counts at {i}")
        for j in np.flatnonzero(bad):
            x, y = float(a[j]), float(b[j])
            points[i, int(j)] = x, y
    logits = sha256(native[4:, HIDDEN:].tobytes()).hexdigest()
    need(logits == report["selection_logits_sha256"] and len(points) == report["outside"], "native totals")
    for key, digest in totals.items():
        need(digest.hexdigest() == report[key+"_sha256"], key+" whole trajectory")
    # Check the largest positive intersection gap using exact binary32 values.
    def gap(pair):
        x, y = map(Fraction, pair)
        return abs(x-y)-Fraction(2, 10000)-(abs(x)+abs(y))/1000

    key = max(points, key=lambda j: gap(points[j]))
    g = gap(points[key])
    witness = report["disjoint_witness"]
    need(g > 0 and g == Fraction(witness["gap_numerator"], witness["gap_denominator"]) and
         points[key] == (witness["native"], witness["ordered"]), "disjoint thresholds")
    return points, dict(positions=512, compared=WIDTH*512-first*VOCAB, native_logits_sha256=logits,
                        observed_sha256=totals["native"].hexdigest(), ordered_sha256=totals["ordered"].hexdigest(),
                        raw_selection_matches=508, outside=len(points), affected_positions=len({i for i, j in points}),
                        max_gap=dict(position=key[0], offset_bytes=key[1]*4, numerator=g.numerator,
                                     denominator=g.denominator, native=points[key][0], ordered=points[key][1]))


def main():
    cli = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    for name in ("source", "reference", "report"):
        cli.add_argument("--"+name, required=True, type=Path)
    cli.add_argument("--report-sha256", required=True)
    cli.add_argument("--output", type=Path, help="optional new file for the hardware-free receipt")
    args = cli.parse_args()
    need(sys.byteorder == "little" and torch.__version__ == "2.8.0+cpu"
         and transformers.__version__ == "4.52.4" and np.__version__ == "1.26.4",
         "pinned Linux CPU environment")
    weight = args.source/"model.safetensors"
    need(sha(args.source/"config.json") == CONFIG and sha(weight) == WEIGHTS and
         sha(args.reference) == RAW and sha(args.report) == args.report_sha256,
         "changed inputs")
    meta = json.loads(args.report.read_bytes())
    need(meta["firmware_sha256"] == RAW and meta["weights_sha256"] == WEIGHTS and
         meta["input_ids"] == PROMPT+meta["generated_ids"][:-1] and meta["numeric_valid"] is False,
         "unexpected F32 report")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    cfg = llama.LlamaConfig.from_json_file(str(args.source/"config.json"))
    cfg._attn_implementation = "eager"
    model = llama.LlamaForCausalLM(cfg).eval().float()
    weights = load_file(str(weight), device="cpu")
    weights["lm_head.weight"] = weights["model.embed_tokens.weight"]
    model.load_state_dict(weights, strict=True)
    del weights
    ref = np.memmap(args.reference, mode="r", shape=(512, WIDTH), dtype="<f4")
    need(ref[4:, HIDDEN:].argmax(axis=1).tolist() == meta["generated_ids"], "raw full trajectory")
    out = dict(schema="siant-actual-rotary-capture-v1", firmware_sha256=RAW, report_sha256=args.report_sha256,
               hardware_verified=False, numeric_valid=False, cpu_threads=1)
    outside = {}
    for label in ("cached", "uncached"):
        result, calls = capture(model, label == "cached", meta["input_ids"])
        points, info = compare(result, ref, meta[label], 4 if label == "cached" else 0)
        out[label] = dict(info, rotary_calls=calls)
        outside[label] = set(points)
        del result
        print(label, calls, info["compared"], info["outside"], flush=True, file=sys.stderr)
    pairs = Counter(i for i, _ in outside["cached"] & outside["uncached"])
    need([pairs[i] for i in range(512)] == meta["common_outside_by_position"], "common coordinates")
    out.update(common_outside=sum(pairs.values()))
    text = json.dumps(out, allow_nan=False, sort_keys=True, indent=2)+"\n"
    if args.output is None:
        sys.stdout.write(text)
    else:
        with args.output.open("x", encoding="ascii") as fp:
            fp.write(text)


if __name__ == "__main__":
    main()
