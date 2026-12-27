#!/usr/bin/env python3
"""Two binary64 controls for the locked 512-position F32 path.

These reference calculations consume the exact same token IDs. They do not
replace D5, alter the firmware or change the original F32 acceptance predicate.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
from safetensors.torch import load_file
import torch
from torch.nn import functional as F

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]/"tools/reference"))
import native_capture as trace
from native_capture import need, layers, HIDDEN, WIDTH, VOCAB, POSITIONS, LAYERS
import smollm2_rounding as original

PIN = "3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85"
FIELDS = ("q", "q_rope", "k", "v", "heads", "h", "x")
CRITERION = (1e-4, 1e-3)


def tensor_control(source, ids):
    """Unconverted BF16 model, evaluated in double with one causal attention call per layer."""
    weights = load_file(str(source/"model.safetensors"), device="cpu")
    get = lambda name: weights[name+".weight"].to(torch.float64)
    first = get("model.embed_tokens")
    tape = np.full((POSITIONS, WIDTH), np.nan, dtype="<f8")
    fields = layers(tape)
    x = first[ids]
    freq = 1.0/torch.pow(torch.tensor(100000.0, dtype=torch.float64),
                         torch.arange(32, dtype=torch.float64)/32.0)
    phase = torch.arange(POSITIONS, dtype=torch.float64)[:, None]*freq
    c, s = phase.cos().unsqueeze(1), phase.sin().unsqueeze(1)

    def rotate(value):
        x1, x2 = value.reshape(POSITIONS, -1, 64).chunk(2, dim=-1)
        return torch.cat((x1*c-x2*s, x2*c+x1*s), dim=-1)

    def norm(value, name):
        return F.rms_norm(value, (576,), get(name), eps=1e-5)

    for i in range(LAYERS):
        stem = f"model.layers.{i}."
        def project(y, name):
            return F.linear(y, get(stem+name+"_proj")).reshape(POSITIONS, -1, 64)

        u = norm(x, stem+"input_layernorm")
        q, k, v = [project(u, "self_attn."+which) for which in "qkv"]
        qr, kr = rotate(q), rotate(k)
        row = lambda a: a.transpose(0, 1).unsqueeze(0).contiguous()
        group = lambda a: row(a.repeat_interleave(3, dim=1))
        heads = F.scaled_dot_product_attention(row(qr), group(kr), group(v), is_causal=True)
        heads = heads.squeeze(0).transpose(0, 1).reshape(POSITIONS, 576)
        h = x + F.linear(heads, get(stem+"self_attn.o_proj"))
        u = norm(h, stem+"post_attention_layernorm")
        gate = F.silu(F.linear(u, get(stem+"mlp.gate_proj")))
        up = F.linear(u, get(stem+"mlp.up_proj"))
        x = h + F.linear(gate*up, get(stem+"mlp.down_proj"))
        for name, raw in zip(FIELDS, (q, qr, kr, v, heads, h, x), strict=True):
            view = fields[name][:, i]
            need(raw.dtype == torch.float64, "non-double operation")
            view[:] = raw.numpy().reshape(view.shape)
    tape[:, HIDDEN:] = F.linear(norm(x, "model.norm"), first).numpy()
    return tape


def independent_check(manifest, ids, tape):
    """Cross-check each row against the older NumPy path on the actual converted image."""
    image = original.Image(manifest)
    need(image.precision == "f32" and image.spec["image"]["sha256"] ==
         "9056f31801140a6c7063b7ae535a19adf6fc5c913be712f3ba5c170c9ae3a694", "unexpected image")
    baseline = original.full_prefix64(image, ids)
    need(len(baseline) == POSITIONS and tape.shape == (POSITIONS, WIDTH), "reference shape")
    other = np.empty_like(tape)
    worst, pos = -1, None
    hash_numpy, hash_torch = sha256(), sha256()
    for p, row in enumerate(baseline):
        line = np.full(WIDTH, np.nan, dtype="<f8")
        for key, view in layers(line).items():
            for layer, record in enumerate(row["layers"]):
                view[0, layer] = record[key].reshape(view.shape[2:])
        line[HIDDEN:] = row["logits"]
        other[p] = line
        hash_numpy.update(line.tobytes())
        hash_torch.update(tape[p].tobytes())
        error = np.abs(tape[p]-line)
        delta = float(error.max())
        need(delta <= 1e-9, f"two double controls disagree at {p} ({delta})")
        if delta > worst:
            worst, pos = delta, p
        need(int(tape[p,HIDDEN:].argmax()) == int(row["logits"].argmax()), "double rank")
    return other, dict(elements=tape.size, max_absolute=worst, worst_position=pos,
                torch_sha256=hash_torch.hexdigest(), numpy_sha256=hash_numpy.hexdigest())


def bound(candidate, reference):
    """On this row, any score move <= the observed maximum changes a gap by <= twice that maximum."""
    need(candidate.shape == reference.shape and reference.ndim == 1 and reference.size >= 3, "logit shape")
    need(candidate.dtype.kind == reference.dtype.kind == "f"
         and np.isfinite(candidate).all() and np.isfinite(reference).all(), "nonfinite logits")
    reference = reference.astype(np.float64, copy=False)
    diff = np.abs(candidate.astype(np.float64)-reference)
    radius = float(diff.max())
    j_max = int(diff.argmax())
    work = reference.copy()
    order = []
    for _ in range(3):
        j = int(work.argmax())
        work[j] = -np.inf
        order.append(j)
    first, second, third = order
    gap = float(reference[first]-reference[second])
    gap2 = float(reference[second]-reference[third])
    raw = candidate.copy()
    i = int(raw.argmax())
    raw[i] = -np.inf
    j = int(raw.argmax())
    return dict(winner=first, runner_up=second, third=third,
                scores=[float(reference[u]) for u in order], max_error=radius, max_index=j_max,
                max_values=[float(candidate[j_max]), float(reference[j_max])],
                lead=gap, second_lead=gap2, slack=gap-2*radius,
                pair_slack=min(gap,gap2)-2*radius, top1_match=i == first,
                top2_match=(i,j) == (first,second))


def address(j):
    need(type(j) is int and 0 <= j < WIDTH, "offset outside checkpoint")
    if j >= HIDDEN:
        return dict(field="logits", layer=None, index=j-HIDDEN)
    layer, local = divmod(j, trace.STRIDE)
    if 1152 <= local < 1536:
        head, group = divmod(local-1152, 128)
        key, shift = divmod(group, 64)
        return dict(field=("k", "v")[key], layer=layer, index=head*64+shift)
    for start, field in ((0,"q"), (576,"q_rope"), (1536,"heads"), (2112,"h"), (2688,"x")):
        if 0 <= local-start < 576:
            return dict(field=field, layer=layer, index=local-start)
    raise ValueError("unknown field")


def outside(candidate, target):
    return 10000*np.abs(candidate-target) > 1+10*np.abs(target)


def compare(source, values, ref, other, start, ids, points=None):
    details = []
    need(start in (0,4) and len(ids) == 508 and
         values.shape == ref.shape == other.shape == (POSITIONS,WIDTH), "missing positions")
    sizes, wrong = {}, {}
    controls, seen, n = [], 0, 0
    max_hidden, max_logit = 0.0, 0.0
    worst = None
    tokens = []
    for i, (row, line) in enumerate(zip(values, ref, strict=True)):
        width = WIDTH if i >= start else HIDDEN
        got, target = row[:width].astype(np.float64), line[:width]
        need(np.isfinite(got).all() and np.isfinite(target).all(), f"{source} missing readback")
        error = np.abs(got-target)
        max_hidden = max(max_hidden, float(error[:HIDDEN].max()))
        bad = outside(got, target)
        alt = other[i, :width]
        need(np.isfinite(alt).all() and np.array_equal(bad, outside(got, alt)), "different exception masks")
        for j in np.flatnonzero(bad).tolist():
            details.append(dict(position=i, offset=j, **address(j), value=float(got[j]),
                                torch=float(target[j]), numpy=float(alt[j])))
        stats = {k:int(x.sum()) for k,x in layers(bad).items()}
        if i >= start:
            stats["logits"] = int(bad[HIDDEN:].sum())
            max_logit = max(max_logit,float(error[HIDDEN:].max()))
        for key, count in stats.items():
            wrong[key] = wrong.get(key,0)+count
            sizes[key] = sizes.get(key,0)+(VOCAB if key == "logits" else layers(bad)[key].size)
        seen += bool(bad.any())
        n += int(bad.sum())
        j = int((error/(CRITERION[0]+CRITERION[1]*np.abs(target))).argmax())
        ratio = float(error[j]/(CRITERION[0]+CRITERION[1]*abs(target[j])))
        if worst is None or ratio > worst["ratio"]:
            worst = dict(position=i, offset=j, actual=float(got[j]), double=float(target[j]), ratio=ratio)
        if i >= 4:
            control = bound(got[HIDDEN:],target[HIDDEN:])
            other_control = bound(got[HIDDEN:], alt[HIDDEN:])
            need(all(control[k] == other_control[k] for k in ("winner","runner_up","third","top2_match"))
                 and min(control["pair_slack"], other_control["pair_slack"]) > 0, "unstable order")
            controls.append(dict(position=i, **control))
            tokens.append(control["winner"])
    need(sum(sizes.values()) == WIDTH*POSITIONS-start*VOCAB and sum(wrong.values()) == n, "summary")
    need(len(controls) == 508 and tokens == ids, "force-fed binary64 choices differ")
    result = dict(compared=sum(sizes.values()), outside=n, positions_outside=seen, outside_by_field=wrong,
                  max_hidden=max_hidden, max_logits=max_logit, worst=worst, selections=len(controls),
                  equal_top1=sum(r["top1_match"] for r in controls),
                  equal_top2=sum(r["top2_match"] for r in controls),
                  certified_winners=sum(r["slack"]>0 for r in controls),
                  certified_pairs=sum(r["pair_slack"]>0 for r in controls),
                  tightest=min(controls, key=lambda r: r["slack"]),
                  weakest_pair=min(controls, key=lambda r: r["pair_slack"]),
                  max_logit_position=max(controls, key=lambda r: r["max_error"]))
    if points is not None:
        rows = []
        distances = []
        for (p, j), (x, y) in points.items():
            t, u = float(ref[p,j]), float(other[p,j])
            d = abs(x-t)-abs(y-t)
            e = abs(x-u)-abs(y-u)
            need((d > 0) == (e > 0) and (d < 0) == (e < 0), "relative distance changed")
            rows.append(dict(position=p, offset=j, **address(j), ordered=y, native=x, torch=t, numpy=u))
            distances.append(d)
        result["disagreements"] = rows
        result["original_exceptions"] = dict(outside=len(points), native_closer=sum(bool(d<0) for d in distances),
                                              ordered_closer=sum(bool(d>0) for d in distances),
                                              equal_distance=sum(bool(d==0) for d in distances))
    result["exceptions"] = details
    return result, controls


def run(source, reference, manifest, report):
    need(trace.sha(report) == PIN and trace.sha(reference) == trace.RAW and
         trace.sha(source/"config.json") == trace.CONFIG and
         trace.sha(source/"model.safetensors") == trace.WEIGHTS, "input digest")
    meta = json.loads(report.read_bytes())
    ids = meta["input_ids"]
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    need(sys.byteorder == "little" and np.__version__ == meta["numpy"] and torch.__version__ == meta["torch"]
         and trace.transformers.__version__ == meta["transformers"] and
         meta["numeric_valid"] is False and ids == trace.PROMPT + meta["generated_ids"][:-1], "scope")
    with torch.inference_mode():
        control = tensor_control(source, ids)
    other, receipt = independent_check(manifest, ids, control)
    print("FP64", receipt, file=sys.stderr, flush=True)
    ordered = np.memmap(reference, mode="r", shape=(POSITIONS,WIDTH), dtype="<f4")
    summary = dict(schema="siant-double-diagnostic-v1", diagnostic_only=True, measured_hardware=False,
                   original_numeric_valid=False, original_sha256=PIN, firmware_sha256=trace.RAW,
                   input_history="fixed_original_greedy", reference="unconverted_bf16_to_torch_double",
                   agreement="same_outside_masks_distance_signs_and_bound_conclusions",
                   images=dict(weights=trace.WEIGHTS, config=trace.CONFIG, converted=meta["image_sha256"]),
                   libraries={key: meta[key] for key in ("numpy","torch","transformers")},
                   crosscheck="converted_f32_to_numpy_double", controls=receipt, cpu_threads=1,
                   atol=CRITERION[0], rtol=CRITERION[1])
    all_rows = {}
    summary["ordered"], all_rows["ordered"] = compare("ordered", ordered, control, other, 0, meta["generated_ids"])
    cfg = trace.llama.LlamaConfig.from_json_file(str(source/"config.json"))
    cfg._attn_implementation = "eager"
    model = trace.llama.LlamaForCausalLM(cfg).eval().float()
    weights = load_file(str(source/"model.safetensors"), device="cpu")
    weights["lm_head.weight"] = weights["model.embed_tokens.weight"]
    model.load_state_dict(weights, strict=True)
    del weights
    for name, skip in (("uncached",0),("cached",4)):
        got,_ = trace.capture(model, bool(skip), ids)
        points,_ = trace.compare(got, ordered, meta[name], skip)
        summary[name], all_rows[name] = compare(name,got,control,other,skip,meta["generated_ids"],points)
        del got
    q = dict(position=37, layer=28, index=199, field="h")
    for label, tape in (("ordered",ordered), ("binary64",control)):
        q[label] = float(layers(tape)["h"][37,28,199])
    for name in ("cached", "uncached"):
        witness = meta[name]["disjoint_witness"]
        need(all(witness[k] == q[k] for k in ("position","layer","index","field","ordered")), "witness")
        q[name] = witness["native"]
    summary.update(witness=q, ranks=all_rows)
    return summary


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source","reference","manifest","report"):
        parser.add_argument("--"+key, required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = run(args.source, args.reference, args.manifest, args.report)
    text = json.dumps(result, separators=(",", ":"), sort_keys=True, allow_nan=False)+"\n"
    with args.output.open("x", encoding="ascii") as f:
        f.write(text)
    for key in ("ordered","uncached","cached"):
        print(key, {k:v for k,v in result[key].items() if not isinstance(v,(dict,list))}, flush=True)


if __name__ == "__main__":
    main()
