#!/usr/bin/env python3
"""Optional row-wise SmolLM2 conversion with locked power-of-two channel balances."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

import numpy as np

import siant_image as image
from siant_image import EMBED, load_manifest, require
from smollm2 import capacity, encode_rows


def factors(data):
    dims = {"qkv": 576, "ffn": 576, "down": 1536, "out": 192}
    expected = {f"{i}.{key}": n for i in range(30) for key, n in dims.items()}
    require(isinstance(data, dict) and data.keys() == expected.keys(), "incomplete balance table")
    for key, exponents in data.items():
        require(type(exponents) is list and len(exponents) == expected[key] and
                all(type(e) is int and -12 <= e <= 12 for e in exponents), "invalid channel exponent")
    return {k: np.asarray(v, dtype=np.int32) for k, v in data.items()}


def transformed(key, value, p):
    if key in (EMBED, "model.norm.weight"):
        return value
    _, _, index, name = key.split(".", 3)
    qkv, ffn, out, down = (p[index+"."+k] for k in ("qkv", "ffn", "out", "down"))
    if name == "input_layernorm.weight":
        exponent = -qkv
    elif name == "post_attention_layernorm.weight":
        exponent = -ffn
    elif name in ("self_attn.q_proj.weight", "self_attn.k_proj.weight"):
        exponent = qkv
    elif name == "self_attn.v_proj.weight":
        exponent = qkv-out[:, None]
    elif name == "self_attn.o_proj.weight":
        exponent = np.repeat(out.reshape(3, 64), 3, axis=0).reshape(576)
    elif name == "mlp.gate_proj.weight":
        exponent = ffn
    elif name == "mlp.up_proj.weight":
        exponent = ffn-down[:, None]
    elif name == "mlp.down_proj.weight":
        exponent = down
    else:
        raise ValueError("unsupported tensor")
    with np.errstate(over="raise", invalid="raise", under="raise"):
        balanced = np.ldexp(value, exponent)
        require(np.array_equal(np.ldexp(balanced, -exponent).view("u4"), value.view("u4")),
                "channel scaling was not reversible")
    return balanced


def write_weights(base, precision, p, file, *, row_encoder=None):
    """Read only the verified F32 image, never modify its tied embedding or tokenizer."""
    require((p is None) == (row_encoder is not None) and (not row_encoder or precision == "w4a8"),
            "expected exactly one channel table or a W4 row encoder")
    original = load_manifest(base)
    require(original["precision"] == "f32" and precision in ("w8a8", "w4a8")
            and np.little_endian, "expected a locked little-endian F32 source")
    view = np.memmap(base.parent/"weights.bin", mode="r", dtype="u1")
    entries = iter(image.layout(precision))
    sha = hashlib.sha256()
    with file.open("xb") as dst:
        def emit(key, raw):
            record = next(entries)
            require((record["name"], record["offset"], record["bytes"]) == (key, dst.tell(), len(raw)),
                    "unexpected output layout")
            for chunk in (raw, bytes(record["allocated_bytes"]-len(raw))):
                dst.write(chunk)
                sha.update(chunk)
        for entry in original["tensors"]:
            key, offset = entry["name"], entry["offset"]
            data = view[offset:offset+entry["bytes"]].view("<f4").reshape(entry["shape"])
            out = transformed(key, data, p) if p is not None else data
            if out.ndim == 1:
                emit(key, out.tobytes())
                continue
            bits = 8 if key == EMBED or precision == "w8a8" else 4
            codes, scales = bytearray(), bytearray()
            for first in range(0, len(out), 1024):
                block = out[first:first+1024]
                if bits == 4 and row_encoder:
                    values, steps = row_encoder(key, first, block)
                else:
                    values, steps = encode_rows(block, bits)
                codes.extend(values)
                scales.extend(steps)
            emit(key, codes)
            emit(key+".scale", scales)
        require(next(entries, None) is None and dst.tell() == image.WEIGHTS[precision], "wrong weight bytes")
    return sha.hexdigest()


def convert(base, precision, path, destination, ddr_bytes):
    require(not os.path.lexists(destination), "select a new output directory")
    capacity(precision, ddr_bytes)
    with image.checked_open(path, limit=1 << 20) as fp:
        payload = fp.read()
    require(hashlib.sha256(payload).hexdigest() == image.BALANCE[precision]["powers_sha256"],
            "unrecognized channel coefficients")
    config = image.read_json(payload)
    require(config["precision"] == precision and config["revision"] == image.REVISION and
            config["corpus_sha256"] == image.BALANCE_CORPUS, "incompatible calibration")
    p = factors(config["powers"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        out = Path(tmp)/"assets"
        out.mkdir()
        digest = write_weights(base, precision, p, out/"weights.bin")
        spec = image.balanced_manifest(precision, digest)
        shutil.copyfile(base.parent/"tokenizer.json", out/"tokenizer.json")
        manifest = out/"manifest.json"
        manifest.write_text(image.canonical(spec)+"\n", encoding="utf-8")
        require(load_manifest(manifest) == spec, "conversion mismatch")
        out.rename(destination)
        return spec


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="verified canonical F32 manifest.json")
    parser.add_argument("--precision", required=True, choices=("w8a8", "w4a8"))
    parser.add_argument("--powers", type=Path, required=True, help="locked output of channel_search.py")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ddr-bytes", type=int, default=1 << 30)
    args = parser.parse_args()
    try:
        result = convert(args.base, args.precision, args.powers, args.output, args.ddr_bytes)
        print(result["converter"], result["precision"], result["image"]["sha256"])
    except (OSError, ValueError, KeyError, ArithmeticError) as e:
        parser.error(str(e))
