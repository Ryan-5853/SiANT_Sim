#!/usr/bin/env python3
"""Measure F32 operation order in a local Transformers graph. Do not change the native quality gate."""
import argparse
from collections import Counter
import ctypes
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

from smollm2_provenance import IDS, audit, checked_open, require

ORDER = ("linear", "rms", "silu", "table", "attention")
CALLS = dict(linear=211, rms=61, silu=30, table=1, attention=30)
TORCH_ROOT = ORDER+("torch_sqrt",)


def variants():
    """Nested changes, then hold out one operation at a time. Reuse the duplicate last holdout."""
    return [ORDER[:n] for n in range(len(ORDER)+1)]+[
        tuple(x for x in ORDER if x != name) for name in ORDER[:-1]]+[TORCH_ROOT]


def verify_counts(selected, counts):
    active = ORDER if selected == TORCH_ROOT else selected
    require(selected in variants() and all(type(v) is int for v in counts.values()) and
            dict(counts) == {k: CALLS[k] for k in active}, "unexpected set or number of operation calls")


def word(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


def nearest_root(value, result):
    """Test rounding using squared midpoints of adjacent positive normal binary32 values."""
    bits = word(result)
    require(0x00800000 <= bits < 0x7f7fffff and math.isfinite(value) and value > 0, "invalid root input")

    def as_fraction(b):
        return Fraction(struct.unpack("<f", struct.pack("<I", b))[0])

    lo, v, hi = (as_fraction(b) for b in (bits-1, bits, bits+1))
    require(v == result, "expected a binary32 root")
    x = 4*Fraction(value)
    low, high = (lo+v)**2, (v+hi)**2
    return low < x < high or (bits % 2 == 0 and x in (low, high))


class Operations:
    """Use only the live graph's inputs and weights. No image data or expected outputs."""
    def __init__(self, framework):
        import torch
        self.torch = torch
        self.framework = framework
        libm = ctypes.CDLL("libm.so.6")
        self.expf, self.sqrtf = libm.expf, libm.sqrtf
        for fn in (self.expf, self.sqrtf):
            fn.argtypes = (ctypes.c_float,)
            fn.restype = ctypes.c_float
        self.calls = Counter()

    def exponential(self, x):
        # Match the CPU scalar library, including subnormals and the last bit.
        return self.torch.tensor([self.expf(v) for v in x.flatten().tolist()],
                                 dtype=self.torch.float32).reshape_as(x)

    def linear(self, layer, inputs, output):
        self.calls["linear"] += 1
        x, w = inputs[0], layer.weight
        require(layer.bias is None and x.dtype == w.dtype == self.torch.float32 and
                x.shape[-1] == w.shape[1], "expected an F32 projection")
        y = self.torch.zeros_like(output)
        # Separate eager kernels round product and sum independently.
        for j, column in enumerate(w.t().contiguous().unbind()):
            y.add_(x[..., j:j+1]*column)
        return y

    @staticmethod
    def ordered_sum(x):
        parts = x.unbind(dim=-1)
        total = parts[0].clone()
        for term in parts[1:]:
            total.add_(term)
        return total

    def rms(self, layer, inputs, _):
        self.calls["rms"] += 1
        x = inputs[0]
        scale = self.ordered_sum(x*x)/x.size(-1)+layer.variance_epsilon
        vector = self.torch.sqrt(scale)
        values = scale.flatten().tolist()
        scalars = [self.sqrtf(value) for value in values]
        for i, (arg, a, b) in enumerate(zip(values, scalars, vector.flatten().tolist(), strict=True)):
            require(nearest_root(arg, a), "scalar sqrtf departed from nearest binary32")
            self.roots["checked"] += 1
            if a != b:
                require(not nearest_root(arg, b), "ambiguous root")
                self.roots["different"] += 1
                self.roots["max_ulp"] = max(self.roots["max_ulp"], abs(word(a)-word(b)))
                if not self.roots["first"]:
                    self.roots["first"] = dict(call=self.calls["rms"], position=i, argument=arg,
                                               scalar=a, torch_sqrt=b)
        root = vector if self.torch_root else self.torch.tensor(scalars, dtype=scale.dtype).reshape_as(scale)
        inverse = self.torch.ones_like(scale)/root
        return (x*inverse.unsqueeze(-1))*layer.weight

    def silu(self, _, inputs, _output):
        self.calls["silu"] += 1
        x = inputs[0]
        t = self.exponential(-x.abs())
        return x*(self.torch.where(x >= 0, 1.0, t)/(1+t))

    def table(self, _, inputs, output):
        self.calls["table"] += 1
        require(inputs[1].tolist() == [list(range(len(IDS)))], "unexpected rotary positions")
        angles = [[i*math.pow(100000, -j/32) for j in range(32)] for i in range(len(IDS))]
        values = tuple(self.torch.tensor([[[fn(v) for v in row]*2 for row in angles]],
                                         dtype=self.torch.float32) for fn in (math.cos, math.sin))
        require(all(x.shape == y.shape for x, y in zip(output, values, strict=True)), "table dimensions")
        return values

    def attention(self, block):
        from transformers.models.llama.modeling_llama import apply_rotary_pos_emb
        torch = self.torch

        def heads(_, inputs):
            self.calls["attention"] += 1
            # Projected tensors were captured by Framework earlier in this same forward call.
            p = self.framework.points[block]
            q, k, v = [p[s].view(1, len(IDS), -1, 64).transpose(1, 2) for s in ("q", "k", "v")]
            q, k = apply_rotary_pos_emb(q, k, *self.framework.rotary)
            k, v = (matrix.repeat_interleave(3, dim=1) for matrix in (k, v))
            rows = []
            for i in range(len(IDS)):
                scores = self.ordered_sum(q[:, :, i:i+1]*k[:, :, :i+1])*0.125
                peak = scores[:, :, 0]
                denom, acc = torch.ones_like(peak), v[:, :, 0]
                for j in range(1, i+1):
                    val = scores[:, :, j]
                    high = torch.maximum(val, peak)
                    left, right = self.exponential(peak-high), self.exponential(val-high)
                    denom = denom*left+right
                    acc = acc*left.unsqueeze(-1)+v[:, :, j]*right.unsqueeze(-1)
                    peak = high
                rows.append((acc/denom.unsqueeze(-1)).flatten(1))
            result = torch.stack(rows, dim=1)
            require(result.shape == inputs[0].shape, "unexpected attention output shape")
            return (result,)
        return heads

    def execute(self, selected):
        model = self.framework.model
        hooks = []
        self.calls.clear()
        self.torch_root = selected == TORCH_ROOT
        self.roots = dict(checked=0, different=0, max_ulp=0, first=None)

        def add(name, module):
            if name in selected:
                # Install before the existing observers, which must see the new value.
                hooks.append(module.register_forward_hook(getattr(self, name), prepend=True))

        try:
            add("table", model.model.rotary_emb)
            add("rms", model.model.norm)
            add("linear", model.lm_head)
            for index, layer in enumerate(model.model.layers):
                add("rms", layer.input_layernorm)
                add("rms", layer.post_attention_layernorm)
                add("silu", layer.mlp.act_fn)
                for proj in ("q_proj", "k_proj", "v_proj", "o_proj"):
                    add("linear", getattr(layer.self_attn, proj))
                for proj in ("gate_proj", "up_proj", "down_proj"):
                    add("linear", getattr(layer.mlp, proj))
                if "attention" in selected:
                    hooks.append(layer.self_attn.o_proj.register_forward_pre_hook(
                        self.attention(index), prepend=True))
            result = list(self.framework.checkpoints(IDS))
            verify_counts(selected, self.calls)
            return result
        finally:
            for handle in reversed(hooks):
                handle.remove()


def compare_bits(left, right):
    from smollm2_cpu import FIELDS
    import numpy as np
    digests = [hashlib.sha256(), hashlib.sha256()]
    unequal = Counter()
    first = None
    elements = 0
    require(len(left) == len(right) == len(IDS), "prefix length changed")
    for pos, (a, b) in enumerate(zip(left, right, strict=True)):
        require(a["position"] == b["position"] == pos and a["input_id"] == b["input_id"] == IDS[pos]
                and len(a["layers"]) == len(b["layers"]) == 30, "unexpected step")
        for layer in [*range(30), None]:
            pair = (a, b) if layer is None else (a["layers"][layer], b["layers"][layer])
            for field, width in ({"logits": 49152} if layer is None else FIELDS).items():
                u, v = (r[field] for r in pair)
                require(u.shape == v.shape == (width,) and u.dtype == v.dtype == np.float32,
                        "unexpected shape or dtype")
                for d, x in zip(digests, (u, v)):
                    d.update(x.astype("<f4", copy=False).tobytes())
                indices = np.flatnonzero(u.view("<u4") != v.view("<u4"))
                elements += width
                unequal[field] += int(indices.size)
                if indices.size and first is None:
                    n = int(indices[0])
                    first = dict(position=pos, layer=layer, field=field, index=n,
                                 actual=float(u[n]), reference=float(v[n]))
    require(elements == 147072*len(IDS) and (digests[0].digest() == digests[1].digest()) ==
            (sum(unequal.values()) == 0), "binary32 comparison inconsistent")
    return dict(differing_binary32=sum(unequal.values()), by_field=dict(unequal), first_bit_difference=first,
                actual_sha256=digests[0].hexdigest(), ordered_sha256=digests[1].hexdigest())


def evaluate(source, model, native):
    from smollm2_cpu import Image, Sequence
    from smollm2_quality import Framework, weight_check
    from smollm2_rounding import diagnose
    image, framework = Image(model), Framework(source)
    require(image.precision == "f32", "F32 required")
    weights = weight_check(framework, image)
    engine = Sequence(image)
    baseline = [engine.step(i) for i in IDS]
    probe = Operations(framework)
    rows = []
    for selected in variants()+[()]:
        current = probe.execute(selected)
        require(probe.roots["checked"] == len(IDS)*probe.calls["rms"], "missing square roots")
        row = dict(changed=list(selected), calls=dict(probe.calls), roots=probe.roots,
                   **compare_bits(current, baseline),
                   **diagnose(current, baseline))
        if not selected:
            require(all(row[k] == v for k, v in native.items()), "native comparison moved")
        if rows and not selected:
            require(row == rows[0], "native outputs changed after removing diagnostic hooks")
            break
        print("+".join(selected) or "native", row["differing_binary32"], row["outside"],
              row["max_logit_error"], row["top1_equal"], flush=True)
        rows.append(row)
    return weights, rows


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "model", "run", "trace", "output"):
        p.add_argument("--"+name, required=True, type=Path)
    args = p.parse_args()
    require(not args.output.exists(), "choose a new output file")
    original = audit(args)
    with checked_open(args.trace, limit=8 << 20) as f:
        raw = f.read()
    require(raw == (json.dumps(original, indent=2, allow_nan=False)+"\n").encode(),
            "trace belongs to a different run")
    weights, results = evaluate(args.source, args.model, original["comparison"])
    aligned = next(row for row in results if tuple(row["changed"]) == ORDER)
    data = dict(schema_version=1, kind="smollm2-f32-operation-order",
                trace_sha256=hashlib.sha256(raw).hexdigest(), revision=original["revision"],
                input_ids=IDS, atol=original["atol"], rtol=original["rtol"], weight_check=weights,
                measured_hardware=False, diagnostic_only=True, native_restored=True,
                numeric_valid=original["numeric_valid"], aligned_bitwise=aligned["differing_binary32"] == 0,
                variants=results)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2, allow_nan=False)
        out.write("\n")
    # This status concerns the controlled experiment only. The native gate is unchanged.
    return 0 if data["aligned_bitwise"] else 4


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, ValueError, TypeError, OSError, ArithmeticError) as exc:
        sys.exit(f"operation order: {exc}")
