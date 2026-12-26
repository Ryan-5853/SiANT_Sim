#!/usr/bin/env python3
"""Independent, cache-free reference for the two Tiny decoder fixtures."""
import argparse
import json
import math
import struct
import sys
from functools import lru_cache
from pathlib import Path


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def quantize(vector, limit=127):
    largest = max(map(abs, vector))
    scale = f32(largest / limit) if largest else 1.0
    if not scale or not math.isfinite(scale):
        raise ValueError("invalid scale")
    return tuple(max(-limit, min(limit, round(f32(v / scale)))) for v in vector), scale


def generate(dense, number, rows, width):
    if dense:
        return [[((17*i + 13*j + 7*number + i*j) % 31 - 15) / 128
                 for j in range(width)] for i in range(rows)]
    return [[float(number == 1 and (i % 32 == j)) * (-1 if i >= 32 else 1)
             for j in range(width)] for i in range(rows)]


@lru_cache(maxsize=128)
def weights(dense, number, rows, width, limit):
    matrix = generate(dense, number, rows, width)
    return [quantize(row, limit) for row in matrix] if limit else matrix


class Decoder:
    """F32 is checked against a double-precision direct sum.

    For integer paths, round each elementary operation to binary32 to
    avoid crossing a quantization boundary in the activation.
    """

    def __init__(self, name, precision):
        if name not in ("tiny-zero", "tiny-dense"):
            raise ValueError("expected a Tiny workload")
        self.dense = name == "tiny-dense"
        self.limit = {"f32": 0, "w8a8": 127, "w4a8": 7}[precision]
        self.r = f32 if self.limit else float
        self.tie = weights(self.dense, 1, 64, 32, 127 if self.limit else 0)

    def embedding(self, token):
        if type(token) is not int or not 0 <= token < 64:
            raise ValueError("token outside Tiny vocabulary")
        if not self.limit:
            return list(self.tie[token])
        codes, scale = self.tie[token]
        return [f32(code * scale) for code in codes]

    def dot(self, x, y):
        if not self.limit:
            return math.fsum(a * b for a, b in zip(x, y, strict=True))
        total = 0
        for a, b in zip(x, y, strict=True):
            total = f32(total + f32(a*b))
        return total

    def project(self, x, index, rows):
        matrix = self.tie if index == 1 else weights(self.dense, index, rows, len(x), self.limit)
        if not self.limit:
            return [self.dot(x, row) for row in matrix]
        codes, act = quantize(x)
        result = []
        for row, scale in matrix:
            dot = sum(a*b for a, b in zip(codes, row, strict=True))
            result.append(f32(f32(f32(dot) * scale) * act))
        return result

    def norm(self, x):
        r = self.r
        variance = r(r(self.dot(x, x)/len(x)) + r(1e-5))
        inverse = r(1.0/r(math.sqrt(variance)))
        return [r(v*inverse) for v in x]

    def rope(self, x, position):
        r = self.r
        result = list(x)
        for i in range(0, len(x), 8):
            for j in range(4):
                angle = position / (10000 ** (j/4))
                c, s = r(math.cos(angle)), r(math.sin(angle))
                u, v = x[i+j], x[i+j+4]
                result[i+j] = r(r(u*c) - r(v*s))
                result[i+j+4] = r(r(u*s) + r(v*c))
        return result

    def attention(self, q, keys, values):
        r = self.r
        context = []
        for h in range(4):
            query = q[8*h:8*h+8]
            offset = 8*(h//2)
            scores = [r(self.dot(query, k[offset:offset+8])*r(1/math.sqrt(8))) for k in keys]
            high = max(scores)
            # Use a single, stable softmax over the entire visible prefix.
            numerators = [r(math.exp(r(x-high))) for x in scores]
            total = math.fsum(numerators)
            for j in range(offset, offset+8):
                context.append(r(math.fsum(a*b[j] for a, b in zip(numerators, values))/total))
        return context

    def silu(self, x):
        r = self.r
        y = r(math.exp(-abs(x)))
        return r(x * r((1.0 if x >= 0 else y) / r(1.0+y)))

    def last(self, tokens):
        """Compute from position zero, using only layer-major current-prefix arrays."""
        if not 1 <= len(tokens) <= 16:
            raise ValueError("Tiny prefix length must be between 1 and 16")
        r = self.r
        rows = [self.embedding(t) for t in tokens]
        layers = []
        for layer in range(2):
            b = 2 + layer*7
            normalized = [self.norm(row) for row in rows]
            keys = [self.rope(self.project(x, b+1, 16), p) for p, x in enumerate(normalized)]
            values = [self.project(x, b+2, 16) for x in normalized]
            for p, u in enumerate(normalized):
                if layer == 1 and p+1 < len(tokens):
                    continue   # Earlier rows contribute only K and V in the last layer.
                q = self.project(u, b, 32)
                rotated = self.rope(q, p)
                heads = self.attention(rotated, keys[:p+1], values[:p+1])
                h = [r(a+c) for a, c in zip(rows[p], self.project(heads, b+3, 32))]
                v = self.norm(h)
                gate = self.project(v, b+4, 64)
                up = self.project(v, b+5, 64)
                activation = [r(self.silu(a)*c) for a, c in zip(gate, up)]
                rows[p] = [r(a+c) for a, c in zip(h, self.project(activation, b+6, 32))]
            layers.append(dict(layer=layer, q=q, q_rope=rotated, k=keys[-1], v=values[-1],
                               heads=heads, h=h, x=rows[-1]))
        return dict(position=len(tokens)-1, input_id=tokens[-1], past_after=len(tokens),
                    layers=layers, logits=self.project(self.norm(rows[-1]), 1, 64))

    def run(self, tokens):
        if not 1 <= len(tokens) <= 16:
            raise ValueError("Tiny prefix length must be between 1 and 16")
        return [self.last(tokens[:n]) for n in range(1, len(tokens)+1)]


def compare(actual, expected, *, atol=1e-4, rtol=1e-3, head_size=8):
    """Check all declared layer checkpoints, with a first divergent coordinate."""
    report = dict(atol=atol, rtol=rtol, elements=0, max_abs_error=0.0, first_mismatch=None)
    if not isinstance(actual, list) or len(actual) != len(expected) or not expected:
        raise ValueError("missing or extra positions")

    def check_vector(name, observed, wanted, pos, layer):
        if not isinstance(observed, list) or len(observed) != len(wanted):
            raise ValueError(f"mis-sized {name} at {pos}/{layer}")
        for i, (got, ref) in enumerate(zip(observed, wanted)):
            if type(got) not in (float, int) or not math.isfinite(got) or not math.isfinite(ref):
                raise ValueError(f"nonfinite or nonnumeric {name} at {pos}/{layer}/{i}")
            error = abs(got-ref)
            limit = atol+rtol*abs(ref)
            report["elements"] += 1
            report["max_abs_error"] = max(report["max_abs_error"], error)
            if error > limit and report["first_mismatch"] is None:
                diff = dict(position=pos, layer=layer, field=name, index=i, reference=ref,
                            actual=got, abs_error=error, allowed=limit)
                if name in ("q", "q_rope", "k", "v", "heads"):
                    diff.update(head=i//head_size, lane=i % head_size)
                if name == "logits":
                    high, second = sorted(wanted, reverse=True)[:2]
                    diff["top2_margin"] = high-second
                report["first_mismatch"] = diff

    for pos, (out, ref) in enumerate(zip(actual, expected)):
        for key in ("position", "input_id", "past_after"):
            if type(out.get(key)) is not int or out[key] != ref[key]:
                raise ValueError(f"wrong {key} for position {pos}")
        if len(out.get("layers", ())) != len(ref["layers"]):
            raise ValueError(f"wrong layer count at {pos}")
        for layer, (a, b) in enumerate(zip(out["layers"], ref["layers"])):
            if type(a.get("layer")) is not int or a["layer"] != layer:
                raise ValueError(f"wrong layer at {pos}/{layer}")
            for name in ("q", "q_rope", "k", "v", "heads", "h", "x"):
                check_vector(name, a.get(name), b[name], pos, layer)
        check_vector("logits", out.get("logits"), ref["logits"], pos, None)
    report["numeric_valid"] = report["first_mismatch"] is None
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=["tiny-zero", "tiny-dense"])
    parser.add_argument("--precision", default="f32", choices=["f32", "w8a8", "w4a8"])
    parser.add_argument("--ids", type=int, nargs="+")
    parser.add_argument("--check", type=Path, help="simulator validation.json")
    args = parser.parse_args()
    decoder = Decoder(args.model, args.precision)
    ids = args.ids or ([2, 5, 7, 1, 9] if decoder.dense else [2, 5, 7, 7])
    if not 1 <= len(ids) <= 16:
        parser.error("Tiny requires 1 to 16 IDs")
    try:
        steps = decoder.run(ids)
        out = dict(schema_version="0.1", model=args.model, precision=args.precision, input_ids=ids,
                   reference="full-prefix-binary32" if decoder.limit else "full-prefix-fp64")
        if args.check:
            simulation = json.loads(args.check.read_text(encoding="utf-8"))
            if simulation.get("numeric_checked") is not True:
                raise ValueError("execution did not produce numeric checkpoints")
            out.update(compare(simulation["steps"], steps))
        else:
            out["steps"] = steps
        print(json.dumps(out, allow_nan=False, separators=(",", ":")))
        return 0 if out.get("numeric_valid", True) else 4
    except (AttributeError, IndexError, KeyError, TypeError, OSError, ValueError, OverflowError) as exc:
        print(f"tiny: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
