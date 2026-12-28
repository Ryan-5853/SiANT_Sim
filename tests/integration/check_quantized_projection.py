#!/usr/bin/env python3
"""Compare a native SmolLM2 quantized projection trace to scalar, byte-level arithmetic."""
from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import math
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"tests/integration"), str(ROOT/"tools/models")]
import quality_audit_assets as lock
import siant_image as image

need = lock.need
TOKEN = 504
LAYER = "model.layers.0."
Q = LAYER+"self_attn.q_proj.weight"
DOWN = LAYER+"mlp.down_proj.weight"
SAMPLE_ROWS = {Q: (0, 112, 113, 143, 144, 575), DOWN: (0, 41, 42, 125, 126, 143, 144, 575)}
F32 = struct.Struct("<f")
expf = ctypes.CDLL("libm.so.6").expf
expf.argtypes = (ctypes.c_float,)
expf.restype = ctypes.c_float


def f32(value):
    result, = F32.unpack(F32.pack(value))
    need(math.isfinite(result), "nonfinite binary32")
    return result


def packed(fmt, values):
    return struct.pack(f"<{len(values)}{fmt}", *values)


def quantize(x):
    need(len(x) and all(math.isfinite(v) for v in x), "invalid activation")
    peak = max(map(abs, x))
    scale = f32(peak / 127) if peak else 1.
    need(scale > 0, "activation scale underflow")
    # Rounding the quotient *before* integer ties-to-even is significant.
    return scale, tuple(max(-127, min(127, round(f32(v / scale)))) for v in x)


def decode(raw, width, dtype):
    need(width > 0 and dtype in ("i4", "i8"), "weight format")
    if dtype == "i8":
        need(len(raw) == width and 128 not in raw, "bad I8 weight")
        return struct.unpack(f"<{width}b", raw)
    need(len(raw) == (width+1)//2 and (width % 2 == 0 or raw[-1] < 16), "I4 length or padding")
    nibbles = (field for byte in raw for field in (byte & 15, byte >> 4))
    row = tuple(field if field < 8 else field-16 for field in nibbles)
    need(-8 not in row, "bad I4 weight")
    return row[:width]


def dequantize(dot, ws, xs):
    need(-(1 << 31) <= dot < (1 << 31), "I32 overflow")
    need(math.isfinite(ws) and ws > 0 and math.isfinite(xs) and xs > 0, "invalid scale")
    return f32(f32(f32(dot) * ws) * xs)


def norm(x, weights):
    squares = 0.
    for v in x:
        squares = f32(squares + f32(v*v))
    variance = f32(f32(squares/len(x)) + f32(1e-5))
    inv = f32(1 / f32(math.sqrt(variance)))
    return [f32(f32(v*inv) * w) for v, w in zip(x, weights, strict=True)]


def silu(x):
    e = expf(-abs(x))
    return f32(x * f32((1. if x >= 0 else e) / f32(1 + e)))


class Layer:
    """Read only the rows needed for token 504, layer 0. No model runtime or NumPy."""
    def __init__(self, weights, tensors):
        self.weights = weights
        self.tensors = {t["name"]: t for t in tensors}

    def vector(self, key):
        t = self.tensors[key]
        size, = t["shape"]
        need(t["dtype"] == "f32", key)
        self.weights.seek(t["offset"])
        return struct.unpack(f"<{size}f", self.weights.read(4*size))

    def row(self, key, i):
        t = self.tensors[key]
        rows, width = t["shape"]
        need(0 <= i < rows, key+" row")
        stride = t["bytes"] // rows
        self.weights.seek(t["offset"] + i*stride)
        raw = self.weights.read(stride)
        return raw, decode(raw, width, t["dtype"])

    def project(self, key, x, trace=None):
        rows, width = self.tensors[key]["shape"]
        # Both vectors are bounded by 127. Every prefix sum fits I32.
        need(len(x) == width and width*127**2 < 1 << 31, key+" width")
        xs, codes = quantize(x)
        scales = self.vector(key+".scale")
        dots, y, samples = [], [], {}
        for i in range(rows):
            raw, w = self.row(key, i)
            dot = sum(a*b for a, b in zip(codes, w, strict=True))
            dots.append(dot)
            y.append(dequantize(dot, scales[i], xs))
            if trace is not None and i in SAMPLE_ROWS[key]:
                samples[i] = raw, packed("b", w)
        if trace is not None:
            trace[key] = dict(activation_f32le=packed("f", x), activation_i8=packed("b", codes),
                              activation_scale_f32le=F32.pack(xs), weight_scales_f32le=packed("f", scales),
                              dot_i32le=packed("i", dots), output_f32le=packed("f", y), samples=samples)
        return y

    def compute(self):
        trace = {}
        _, embedding = self.row(image.EMBED, TOKEN)
        scale = self.vector(image.EMBED+".scale")[TOKEN]
        need(scale > 0 and math.isfinite(scale), "embedding scale")
        x = [f32(v*scale) for v in embedding]
        attn = norm(x, self.vector(LAYER+"input_layernorm.weight"))
        self.project(Q, attn, trace)
        # At position zero every head has a single key, hence probability one.
        # KV heads are repeated in groups of three adjacent query heads.
        v = self.project(LAYER+"self_attn.v_proj.weight", attn)
        heads = [v[(head//3)*64+i] for head in range(9) for i in range(64)]
        o = self.project(LAYER+"self_attn.o_proj.weight", heads)
        h = [f32(a+b) for a, b in zip(x, o, strict=True)]
        post = norm(h, self.vector(LAYER+"post_attention_layernorm.weight"))
        gate = self.project(LAYER+"mlp.gate_proj.weight", post)
        up = self.project(LAYER+"mlp.up_proj.weight", post)
        hidden = [f32(silu(g)*u) for g, u in zip(gate, up, strict=True)]
        self.project(DOWN, hidden, trace)
        return trace


def reference(manifest, precision):
    # Pin the base conversion. Calibrated or fitted variants carry different bytes.
    kind = precision[:2]
    lock.locked(manifest, lock.MANIFESTS[kind])
    spec = image.load_manifest(manifest)
    need(spec["precision"] == precision and spec["image"]["sha256"] == lock.WEIGHTS[kind],
         "different image")
    with image.checked_open(manifest.parent/"weights.bin", size=spec["image"]["bytes"]) as weights:
        return Layer(weights, spec["tensors"]).compute()


# Pinned to the four-node paired/stream plan, not a rule for other schedulers.
# Per-node batch stride, then (rows, first-node batch, W8 instruction, W4 instruction).
TILES = {Q: (15, ((113, 18, 2, 3), (31, 20, 0, 1))),
         DOWN: (12, ((42, 256, 2, 3), (42, 259, 1, 2), (42, 259, 5, 7), (18, 261, 0, 1)))}
VECTORS = ("activation_f32le", "activation_i8", "activation_scale_f32le",
           "weight_scales_f32le", "dot_i32le", "output_f32le")


def fields(obj, fixed, extra, label):
    need(type(obj) is dict and set(obj) == fixed.keys() | set(extra), label+" fields")
    for key, value in fixed.items():
        need(type(obj[key]) is type(value) and obj[key] == value, label+" "+key)


def same_hex(actual, expected, label, width):
    need(type(actual) is str and len(actual) == len(expected)*2, label+" hex length")
    try:
        raw = bytes.fromhex(actual)
    except ValueError as exc:
        raise ValueError(label+" invalid hex") from exc
    need(raw.hex() == actual, label+" expected lowercase hex")
    if raw != expected:
        offset = next(i for i, (x, y) in enumerate(zip(raw, expected)) if x != y)
        start = offset // width * width
        raise ValueError(f"{label}[{start//width}] LE got {raw[start:start+width].hex()}, "
                         f"expected {expected[start:start+width].hex()}")


def compare(probe, precision, trace):
    fixed = dict(schema="siant-quant-probe-1", model_id=image.MODEL, precision=precision,
                 token=TOKEN, position=0, layer=0, nodes=4, schedule="paired", norm_policy="stream",
                 workload_batches=9586, replayed_batches=304)
    fields(probe, fixed, ("projections",), precision)
    seen = probe["projections"]
    need(type(seen) is list and len(seen) == 2, "expected two projections")
    summaries = []
    for actual, key, width in zip(seen, (Q, DOWN), (576, 1536), strict=True):
        expected = trace[key]
        label = f"{precision} {key}"
        shape = dict(name=key, rows=576, columns=width)
        fields(actual, shape, VECTORS+("tiles", "samples"), label)
        tiles = actual["tiles"]
        stride, chunks = TILES[key]
        need(type(tiles) is list and len(tiles) == 4*len(chunks), label+" tile count")
        first = 0
        for i, (rows, batch, w8, w4) in enumerate(chunks*4):
            node = i // len(chunks)
            tile = dict(node=node, first=first, rows=rows, batch=batch+node*stride,
                        instruction=w8 if precision == "w8a8" else w4)
            fields(tiles[i], tile, (), label+f" row {first} GEMV")
            first += rows
        for field in VECTORS:
            same_hex(actual[field], expected[field], label+" "+field, 1 if field == "activation_i8" else 4)
        samples = actual["samples"]
        need(type(samples) is list and len(samples) == len(SAMPLE_ROWS[key]), label+" sample count")
        for sample, row in zip(samples, SAMPLE_ROWS[key], strict=True):
            where = label+f" row {row}"
            fields(sample, dict(row=row), ("stored", "unpacked_i8"), where)
            raw, signed = expected["samples"][row]
            same_hex(sample["stored"], raw, where+" stored", 1)
            same_hex(sample["unpacked_i8"], signed, where+" unpacked_i8", 1)
        codes = b"".join(pair[1] for pair in expected["samples"].values())
        dots = struct.unpack("<576i", expected["dot_i32le"])
        summaries.append(dict(**shape, tiles=tiles, sample_rows=SAMPLE_ROWS[key],
                              sampled_codes=len(codes), negative_even=sum(c >= 128 for c in codes[::2]),
                              negative_odd=sum(c >= 128 for c in codes[1::2]),
                              first_dot=dots[0], last_dot=dots[-1],
                              activation_scale_f32le=actual["activation_scale_f32le"],
                              sha256={f: sha256(expected[f]).hexdigest() for f in VECTORS},
                              samples_sha256=sha256(lock.canonical(samples)).hexdigest()))
    return dict(precision=precision, workload_batches=probe["workload_batches"],
                replayed_batches=probe["replayed_batches"],
                manifest_sha256=lock.MANIFESTS[precision[:2]], weights_sha256=lock.WEIGHTS[precision[:2]],
                projections=summaries)


def check(models, probe, precision):
    manifest = models/precision/"manifest.json"
    trace = reference(manifest, precision)
    raw = subprocess.check_output([probe, "smollm2", precision, manifest.parent/"weights.bin"])
    report = compare(image.read_json(raw), precision, trace)
    report["probe_stdout_sha256"] = sha256(raw).hexdigest()
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True, help="93efa2f097d5 containing w8a8/ and w4a8/")
    parser.add_argument("--probe", type=Path, required=True, help="siant-quant-probe executable")
    args = parser.parse_args()
    try:
        probe = args.probe.resolve(strict=True)
        models = args.models.resolve(strict=True)
        digest = image.file_digest(probe, probe.stat().st_size)
        cases = [check(models, probe, p) for p in ("w8a8", "w4a8")]
        report = dict(schema="siant-quantized-projections-1", model_id=image.MODEL, revision=image.REVISION,
                      token=TOKEN, position=0, layer=0, nodes=4, schedule="paired", norm_policy="stream",
                      probe_sha256=digest, reference_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                      bitwise_equal=True, measured_hardware=False, cases=cases)
        print(lock.canonical(report).decode())
    except (OSError, ValueError, OverflowError, subprocess.CalledProcessError, struct.error) as exc:
        parser.exit(1, f"quantized projection check failed: {exc}\n")


if __name__ == "__main__":
    main()
