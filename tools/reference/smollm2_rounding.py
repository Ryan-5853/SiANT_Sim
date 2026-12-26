#!/usr/bin/env python3
"""Diagnose backend rounding on the fixed corpus, without modifying the acceptance thresholds."""
import argparse
import json
import math
from pathlib import Path

import numpy as np
import torch

from smollm2_cpu import FIELDS, Image, Sequence
from smollm2_quality import Framework
from siant_image import EMBED, REVISION, require


def full_prefix64(image, ids):
    """Reference in double precision. No cache or online softmax, no state from the MCU."""
    weights = image.tensors
    x = weights[EMBED][ids].astype(np.float64)
    t = len(ids)
    phases = np.outer(np.arange(t), np.power(100000.0, -np.arange(32)/32))
    cos = np.cos(phases[:, None, :])
    sin = np.sin(phases[:, None, :])
    output = []
    for i in range(30):
        prefix = f"model.layers.{i}."

        def w(key):
            return weights[prefix+key+".weight"]

        def norm(values, key):
            return values/np.sqrt(np.mean(np.square(values), axis=-1, keepdims=True)+1e-5)*key

        def spin(rows):
            a, b = np.split(rows.reshape(t, -1, 64), 2, axis=2)
            return np.concatenate((a*cos-b*sin, a*sin+b*cos), axis=2)

        u = norm(x, w("input_layernorm"))
        q, k, v = (u @ w("self_attn."+kind+"_proj").T for kind in ("q", "k", "v"))
        qr, kr = spin(q), spin(k)
        kg, vg = (np.repeat(a.reshape(t, 3, 64), 3, axis=1) for a in (kr, v))
        scores = np.einsum("thd,shd->ths", qr, kg)/math.sqrt(64)
        scores = np.where(np.tri(t, dtype=bool)[:, None, :], scores, -np.inf)
        prob = np.exp(scores-scores.max(axis=-1, keepdims=True))
        prob /= prob.sum(axis=-1, keepdims=True)
        heads = np.einsum("ths,shd->thd", prob, vg).reshape(t, 576)
        h = x+heads @ w("self_attn.o_proj").T
        u = norm(h, w("post_attention_layernorm"))
        gate, up = (u @ w("mlp."+name+"_proj").T for name in ("gate", "up"))
        hidden = (gate/(1+np.exp(-gate)))*up
        x = h+hidden @ w("mlp.down_proj").T
        output.append(dict(q=q, q_rope=qr.reshape(t, -1), k=kr.reshape(t, -1), v=v, heads=heads, h=h, x=x))
    logits = norm(x, weights["model.norm.weight"]) @ weights[EMBED].T
    return [dict(layers=[{name: layer[name][p] for name in FIELDS} for layer in output],
                 logits=logits[p]) for p in range(t)]


class BlasOnly(Image):
    def linear(self, key, x, scales):
        return self.tensors[key] @ x


def diagnose(observed, baseline):
    info = dict(elements=0, outside=0, max_abs_error=0.0, max_logit_error=0.0,
                max_at=None, first_outside=None, top1_equal=0)
    err2 = ref2 = 0

    def inspect(a, b, p, layer, field):
        nonlocal err2, ref2
        a, b = a.astype(np.float64), b.astype(np.float64)
        err = np.abs(a-b)
        tol = 1e-4+1e-3*np.abs(b)
        require(a.shape == b.shape and np.isfinite(err).all(), "unexpected checkpoint")
        info["elements"] += err.size
        err2 += float(np.dot(err, err))
        ref2 += float(np.dot(b, b))
        bad = np.flatnonzero(err > tol)
        info["outside"] += len(bad)

        def record(index):
            return dict(position=p, layer=layer, field=field, index=int(index),
                        actual=float(a[index]), reference=float(b[index]),
                        allowed=float(tol[index]), absolute_error=float(err[index]))

        if bad.size and info["first_outside"] is None:
            info["first_outside"] = record(bad[0])
        j = err.argmax()
        if err[j] > info["max_abs_error"]:
            info["max_abs_error"] = float(err[j])
            info["max_at"] = record(j)
        if field == "logits":
            info["max_logit_error"] = max(float(err[j]), info["max_logit_error"])
            info["top1_equal"] += int(a.argmax() == b.argmax())

    for p, (a, b) in enumerate(zip(observed, baseline, strict=True)):
        for i, (u, v) in enumerate(zip(a["layers"], b["layers"], strict=True)):
            for name in FIELDS:
                inspect(u[name], v[name], p, i, name)
        inspect(a["logits"], b["logits"], p, None, "logits")
    info["relative_l2"] = math.sqrt(err2/ref2)
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    image = Image(args.model)
    require(image.precision == "f32", "choose the F32 image")
    ids = [504, 3575, 282, 4649, 314, 7042, 30]
    ref = full_prefix64(image, ids)
    eager = list(Framework(args.source).checkpoints(ids))
    seq = Sequence(image)
    ordered = [seq.step(i) for i in ids]
    alternate = Sequence(BlasOnly(args.model))
    blas = [alternate.step(i) for i in ids]
    comparisons = {}
    for name, got, baseline in [
        ("ordered_to_fp64", ordered, ref), ("native_eager_to_fp64", eager, ref),
        ("blas_to_fp64", blas, ref), ("native_eager_to_ordered", eager, ordered),
        ("change_linear_only", blas, ordered)
    ]:
        comparisons[name] = diagnose(got, baseline)
    initial = comparisons["native_eager_to_ordered"]["first_outside"]
    example = None
    if initial is not None:
        p, layer = initial["position"], initial["layer"]

        def at(data):
            row = data[p] if layer is None else data[p]["layers"][layer]
            return float(row[initial["field"]][initial["index"]])

        example = dict(**initial, fp64=at(ref), blas=at(blas))
    report = dict(schema_version=1, revision=REVISION, input_ids=ids,
                  atol=1e-4, rtol=1e-3, first_example=example, comparisons=comparisons)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(report, out, indent=2, allow_nan=False)
        out.write("\n")
    print(json.dumps(example))
    for key, rec in comparisons.items():
        print(key, rec["elements"], rec["outside"], rec["relative_l2"],
              rec["max_abs_error"], rec["max_logit_error"], rec["top1_equal"])


if __name__ == "__main__":
    main()
