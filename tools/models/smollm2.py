#!/usr/bin/env python3
"""Fetch an explicitly pinned snapshot or build a validated DDR image offline."""
import argparse
import hashlib
import math
import os
import shutil
import struct
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

from siant_image import (CONFIG, MODEL, REVISION, SOURCES, WEIGHTS, canonical, checked_open,
                         layout, load_manifest, manifest, minimum_bytes, read_json, require,
                         shapes, verify_source)


class HTTPSOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(urllib.parse.urlparse(newurl).scheme == "https", "invalid redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(output):
    client = urllib.request.build_opener(HTTPSOnly)
    for name, (size, digest) in SOURCES.items():
        url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}"
        sha = hashlib.sha256()
        with client.open(url, timeout=120) as src, (output/name).open("xb") as dst:
            while block := src.read(1024*1024):
                require(dst.tell()+len(block) <= size, f"{name}: excessive download")
                sha.update(block)
                dst.write(block)
            require(dst.tell() == size and sha.hexdigest() == digest,
                    f"{name}: unexpected release or interrupted download")


def check_config(config):
    for name, value in CONFIG.items():
        require(name in config and canonical(config[name]) == canonical(value),
                f"unsupported config.{name}")
    for name in ("mlp_bias", "attention_bias", "sliding_window"):
        require(config.get(name, False) is False, f"unsupported config.{name}")


def index_tensors(stream, size, expected):
    require(size >= 10, "truncated header")
    length, = struct.unpack("<Q", stream.read(8))
    require(2 <= length <= min(1024*1024, size-8) and length % 8 == 0, "bad header length")
    data = read_json(stream.read(length))
    require(data.pop("__metadata__", {}) == {"format": "pt"}, "invalid metadata")
    require(data.keys() == expected.keys(), "missing or unexpected tensor")
    start = 8+length
    entries = {}
    for key, shape in expected.items():
        item = data[key]
        require(type(item) is dict and set(item) == {"shape", "dtype", "data_offsets"}
                and item["dtype"] == "BF16" and canonical(item["shape"]) == canonical(shape),
                f"{key}: expected BF16 {shape}")
        bounds = item["data_offsets"]
        require(isinstance(bounds, list) and len(bounds) == 2
                and all(type(v) is int for v in bounds), f"{key}: bad offsets")
        a, b = bounds
        require(0 <= a < b <= size-start and b-a == math.prod(shape)*2, f"{key}: bad tensor span")
        entries[key] = start+a, start+b
    cursor = start
    for a, b in sorted(entries.values()):
        require(cursor == a, "overlap or hole in safetensors")
        cursor = b
    require(cursor == size, "unexpected trailing data")
    return entries


def decode_bf16(block):
    import numpy as np
    words = np.frombuffer(block, dtype="<u2").astype("<u4")
    words <<= 16
    values = words.view("<f4")
    require(np.all(np.isfinite(values)), "nonfinite BF16 weight")
    return values


def encode_rows(values, bits):
    import numpy as np
    require(bits in (4, 8) and values.dtype == np.float32 and values.ndim == 2
            and min(values.shape) > 0 and np.isfinite(values).all(), "invalid quantization input")
    largest = np.max(np.abs(values), axis=1)
    limit = (1 << (bits-1))-1
    with np.errstate(under="ignore"):
        scales = largest / np.float32(limit)
    scales[largest == 0] = np.float32(1)
    require(np.all(scales > 0), "scale underflow")
    codes = np.rint(values / scales[:, None]).clip(-limit, limit).astype(np.int8)
    if bits == 4:
        pairs = codes.view(np.uint8)
        codes = (pairs[:, ::2] & 15).copy()
        codes[:, :pairs.shape[1]//2] |= pairs[:, 1::2] << 4
    return codes.tobytes(), scales.astype("<f4", copy=False).tobytes()


def build_image(source, output, precision):
    import numpy as np
    require(np.little_endian, "little-endian conversion host required")
    require(np.finfo(np.float32).nmant == 23, "IEEE binary32 required")
    for filename in SOURCES:
        verify_source(source/filename)
    check_config(read_json((source/"config.json").read_bytes()))
    weight = source/"model.safetensors"
    sha = hashlib.sha256()
    records = iter(layout(precision))
    with checked_open(weight, size=SOURCES[weight.name][0]) as stream, (output/"weights.bin").open("xb") as dst:
        entries = index_tensors(stream, SOURCES[weight.name][0], dict(shapes()))

        def emit(raw):
            dst.write(raw)
            sha.update(raw)

        for key, shape in shapes():
            rec = next(records)
            require(rec["name"] == key and rec["offset"] == dst.tell(), f"{key}: offset")
            start, end = entries[key]
            stream.seek(start)
            scales = bytearray()
            # Never materialize a second complete image or embedding in RAM.
            stride = 2*shape[-1]
            while stream.tell() < end:
                count = min(1024*stride, end-stream.tell())
                raw = stream.read(count)
                require(len(raw) == count, "truncated tensor")
                x = decode_bf16(raw).reshape(-1, shape[-1])
                if rec["dtype"] == "f32":
                    emit(x.tobytes())
                else:
                    payload, scale = encode_rows(x, 8 if rec["dtype"] == "i8" else 4)
                    scales.extend(scale)
                    emit(payload)
            require(dst.tell()-rec["offset"] == rec["bytes"], f"{key}: payload size")
            emit(bytes(rec["allocated_bytes"]-rec["bytes"]))
            if scales:
                rec = next(records)
                require(rec["name"] == key+".scale" and rec["bytes"] == len(scales)
                        and rec["offset"] == dst.tell(), f"{key}: scale span")
                emit(scales)
                emit(bytes(rec["allocated_bytes"]-rec["bytes"]))
        require(next(records, None) is None and dst.tell() == WEIGHTS[precision], "image length")
    shutil.copyfile(source/"tokenizer.json", output/"tokenizer.json")
    path = output/"manifest.json"
    path.write_text(canonical(manifest(precision, sha.hexdigest()))+"\n", encoding="utf-8")
    return load_manifest(path)


def capacity(precision, ddr_bytes):
    minimum = minimum_bytes(precision)
    require(ddr_bytes >= minimum,
            f"DDR: need at least {minimum} bytes before scratch, short by {minimum-ddr_bytes} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("fetch").add_argument("--output", type=Path, required=True)
    convert = commands.add_parser("convert")
    convert.add_argument("--source", type=Path, required=True)
    convert.add_argument("--precision", choices=list(WEIGHTS), required=True)
    convert.add_argument("--ddr-bytes", type=int, default=1 << 30)
    convert.add_argument("--output", type=Path, required=True)
    check = commands.add_parser("verify")
    check.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "verify":
            info = load_manifest(args.manifest)
        else:
            if args.action == "convert":
                capacity(args.precision, args.ddr_bytes)
            final = args.output.absolute()
            require(not os.path.lexists(final), "output must be a new directory")
            final.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=final.parent, prefix=".siant-") as tmp:
                stage = Path(tmp)/"image"
                stage.mkdir()
                if args.action == "fetch":
                    download(stage)
                    info = None
                else:
                    info = build_image(args.source, stage, args.precision)
                require(not os.path.lexists(final), "output already exists")
                stage.rename(final)
        print(canonical(dict(model_id=MODEL, revision=REVISION,
                             image=info["image"] if info else None,
                             precision=info["precision"] if info else None)))
        return 0
    except (OSError, ValueError, ImportError, OverflowError) as err:
        print(f"smollm2: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
