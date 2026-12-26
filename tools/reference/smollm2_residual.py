#!/usr/bin/env python3
"""Separate input drift from last-projection rounding at recorded F32 discrepancies."""
import argparse
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

from smollm2_provenance import IDS, audit, checked_open, require


def rounded(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def binary(x):
    """An exact dyadic value, after checking that the operand is a finite binary32."""
    f = float(x)
    require(math.isfinite(f) and f == rounded(f), "expected a finite binary32 operand")
    return Fraction(f)


def split(weights, eager, ordered):
    """For one output, use the captured row and inputs, including both residual addends."""
    require(len(weights) > 0, "empty projection")
    w = [binary(x) for x in weights]
    groups = []
    for values, base, projection, result in (eager, ordered):
        require(len(values) == len(w), "projection shape")
        b, y, z = map(binary, (base, projection, result))
        require(rounded(float(b+y)) == z, "residual does not reconstruct output")
        products = [u*binary(v) for u, v in zip(w, values, strict=True)]
        exact = sum(products)
        acc = 0.0
        for product in products:
            # A product of two finite binary32 numbers is exact in binary64.
            acc = rounded(acc+rounded(float(product)))
        groups.append((b, exact, y-exact, z-b-y, z, acc))
    a, b = groups
    require(b[5] == b[1]+b[2], "ordered dot does not match captured projection")
    parts = {"residual_input": a[0]-b[0], "projection_input": a[1]-b[1],
             "eager_dot_rounding": a[2], "ordered_dot_rounding_subtracted": -b[2],
             "eager_add_rounding": a[3], "ordered_add_rounding_subtracted": -b[3]}
    inherited = parts["residual_input"]+parts["projection_input"]
    current = a[2]-b[2]+a[3]-b[3]
    total = a[4]-b[4]
    require(sum(parts.values()) == inherited+current == total, "inconsistent exact decomposition")
    exponent = max(v.denominator.bit_length()-1 for v in parts.values())
    scale = 1 << exponent
    require(all(scale % v.denominator == 0 for v in parts.values()), "nonbinary fraction")
    numerators = {k: str(int(v*scale)) for k, v in parts.items()}
    replayed = rounded(float(a[0])+a[5])
    return dict(columns=len(w), delta=float(total), inherited=float(inherited), local=float(current),
                terms={k: float(v) for k, v in parts.items()}, denominator_power=exponent, numerators=numerators,
                ordered_on_eager_inputs=replayed, same_input_delta=float(a[4])-replayed)


def projection_key(row, embedding):
    i, field = row["layer"], row["field"]
    if field == "logits":
        require(i is None, "logits have no layer")
        return embedding
    require(type(i) is int and 0 <= i < 30 and field in ("h", "x"), "unsupported projection")
    name = "self_attn.o_proj" if field == "h" else "mlp.down_proj"
    return f"model.layers.{i}.{name}.weight"


def capture(source, model, trace):
    from smollm2_cpu import Image, Sequence
    from smollm2_quality import Framework, weight_check
    from smollm2_rounding import diagnose
    from siant_image import EMBED, canonical

    keys = {projection_key(row, EMBED) for row in trace["differences"]}
    left = {}
    right = {k: [] for k in keys}

    class Observed(Image):
        def linear(self, key, x, scales):
            output = super().linear(key, x, scales)
            if key in keys:
                right[key].append((x.copy(), output.copy()))
            return output

    def hook(key):
        def save(module, args, output):
            require(key not in left and module.bias is None, "unexpected projection call")
            left[key] = (args[0].detach()[0].numpy().copy(), output.detach()[0].numpy().copy())
        return save

    engine, image = Framework(source), Observed(model)
    verified = weight_check(engine, image)
    handles = []
    try:
        for key in keys:
            name = "lm_head" if key == EMBED else key.removesuffix(".weight")
            handles.append(engine.model.get_submodule(name).register_forward_hook(hook(key)))
        eager = list(engine.checkpoints(IDS))
    finally:
        for handle in handles:
            handle.remove()
    seq = Sequence(image)
    ordered = [seq.step(token) for token in IDS]
    require(canonical(diagnose(eager, ordered)) == canonical(trace["comparison"]),
            "hooked run differs from the unmodified comparison")
    require(set(left) == keys and all(len(rows) == len(IDS) for rows in right.values()),
            "incomplete operand capture")
    rows = []
    for row in trace["differences"]:
        p, i, field, index = (row[k] for k in ("position", "layer", "field", "index"))
        key = projection_key(row, EMBED)

        def operands(step, vector, projected, expected):
            if field == "logits":
                base, actual = 0.0, step["logits"][index]
            else:
                actual = step["layers"][i][field][index]
                if field == "x":
                    base = step["layers"][i]["h"][index]
                elif i:
                    base = step["layers"][i-1]["x"][index]
                else:
                    base = image.embed(IDS[p])[index]
            require(float(actual) == expected, "coordinate moved during capture")
            return vector, base, projected[index], actual

        inputs = operands(eager[p], left[key][0][p], left[key][1][p], row["actual"])
        other = operands(ordered[p], *right[key][p], row["reference"])
        terms = split(image.tensors[key][index], inputs, other)
        require(abs(terms["delta"]) == row["absolute_error"] > row["allowed"], "wrong discrepancy")
        context = {k: row[k] for k in ("position", "input_id", "layer", "field", "index", "actual",
                                       "reference", "allowed", "absolute_error")}
        rows.append(dict(**context, **terms, compute_batch=row["producer"]["compute_batch"],
                         projection=key, eager_dot=float(inputs[2]), ordered_dot=float(other[2]),
                         eager_residual=float(inputs[1]), ordered_residual=float(other[1])))
    return verified, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "model", "run", "output", "trace"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    require(not args.output.exists(), "choose an unused output file")
    # Re-read the wire ledger before using any coordinate in the supplied report.
    report = audit(args)
    with checked_open(args.trace, limit=8 << 20) as file:
        raw = file.read()
    require(raw == (json.dumps(report, indent=2, allow_nan=False)+"\n").encode(),
            "expected the unmodified provenance report for this run")
    matched, rows = capture(args.source, args.model, report)
    result = dict(schema_version=1, kind="smollm2-f32-last-projection", revision=report["revision"],
                  trace_sha256=hashlib.sha256(raw).hexdigest(), input_ids=IDS, weight_check=matched,
                  numeric_valid=report["numeric_valid"], measured_hardware=False, elements=report["comparison"]["elements"],
                  outside=len(rows), inherited_larger=sum(abs(r["inherited"]) > abs(r["local"]) for r in rows),
                  local_exceeds_original_limit=sum(abs(r["local"]) > r["allowed"] for r in rows),
                  same_input_exceeds_original_limit=sum(abs(r["same_input_delta"]) > r["allowed"] for r in rows),
                  differences=rows)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, indent=2, allow_nan=False)
        out.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "differences"}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, TypeError, ArithmeticError, struct.error) as exc:
        sys.exit(f"residual audit: {exc}")
