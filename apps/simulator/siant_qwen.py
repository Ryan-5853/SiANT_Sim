#!/usr/bin/env python3
"""Verify and marshal one Qwen3.5 attention fixture for the isolated F32 engine."""

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from pathlib import Path

from siant_image import canonical, checked_open, read_json, require

MODEL = "Qwen/Qwen3.5-0.8B"
REVISION = "2fc06364715b967f1860aea9cf38778875588b17"
BUILD = {"revision": "@SIANT_REVISION@", "type": "@CMAKE_BUILD_TYPE@",
         "compiler": "@CMAKE_CXX_COMPILER_ID@ @CMAKE_CXX_COMPILER_VERSION@"}


def shapes(kind, count):
    yield "hidden_states", [count, 1024]
    if kind == "linear_attention":
        for name, rows in (("qkv", 6144), ("z", 2048), ("a", 16), ("b", 16)):
            yield f"linear_attn.in_proj_{name}.weight", [rows, 1024]
        yield "linear_attn.conv1d.weight", [6144, 1, 4]
        yield "linear_attn.dt_bias", [16]
        yield "linear_attn.A_log", [16]
        yield "linear_attn.norm.weight", [128]
        yield "linear_attn.out_proj.weight", [1024, 2048]
    else:
        for name, rows in (("q", 4096), ("k", 512), ("v", 512)):
            yield f"self_attn.{name}_proj.weight", [rows, 1024]
        for name in ("q", "k"):
            yield f"self_attn.{name}_norm.weight", [256]
        yield "self_attn.o_proj.weight", [1024, 2048]
    yield "expected_heads", [count, 2048]
    yield "expected", [count, 1024]


def validated_table(path, tensor_shapes=shapes, *, decoder=False):
    with checked_open(path, limit=1024 * 1024) as source:
        spec = read_json(source.read(1024 * 1024 + 1))
    keys = {"schema_version", "model_id", "revision", "layer_index", "layer_type",
            "positions", "byte_order", "image", "tensors"}
    optional = {"oracle", "precision"} if decoder else {"oracle"}
    require(keys <= spec.keys() <= keys | optional, "unexpected or missing manifest fields")
    precision = spec.get("precision", "f32")
    require(precision in ("f32", "w8a8", "w4a8"), "unknown precision")
    require(spec["schema_version"] == "0.1" and spec["byte_order"] == "little",
            "expected little-endian schema 0.1")
    require(spec["model_id"] == MODEL and spec["revision"] == REVISION, "model revision mismatch")
    n, layer = spec["positions"], spec["layer_index"]
    require(type(n) is int and 1 <= n <= 512, "positions must be in [1,512]")
    require(type(layer) is int and 0 <= layer < (25 if decoder else 24), "invalid layer index")
    kind = "lm_head" if layer == 24 else ("full_attention" if layer % 4 == 3 else "linear_attention")
    require(spec["layer_type"] == kind, "layer type differs from the locked model")
    require(type(spec.get("oracle", {})) is dict, "oracle metadata must be an object")
    canonical(spec)  # reject nonfinite metadata too
    expected = {}
    for name, shape in tensor_shapes(kind, n):
        if precision != "f32" and len(shape) == 2 and name.endswith(".weight"):
            bits = 8 if precision == "w8a8" or kind == "lm_head" else 4
            expected[name] = shape, f"i{bits}"
            expected[name + ".scale"] = [shape[0]], "f32"
        else:
            expected[name] = shape, "f32"
    require(type(spec["tensors"]) is list, "missing tensor table")
    table = {}
    for row in spec["tensors"]:
        require(type(row) is dict and type(row.get("name")) is str, "invalid tensor descriptor")
        name = row["name"]
        require(name in expected and name not in table, f"unexpected or duplicate tensor {name}")
        shape, dtype = expected[name]
        offset = row.get("offset")
        require(type(offset) is int and 0 <= offset < 2**32, f"bad offset for {name}")
        size = math.prod(shape) * int(dtype[1:]) // 8
        wanted = dict(name=name, shape=shape, offset=offset, dtype=dtype, bytes=size)
        require(canonical(row) == canonical(wanted), f"wrong shape, type or size for {name}")
        table[name] = (offset, size)
    require(table.keys() == expected.keys(), "incomplete tensor table")
    for name, (_, dtype) in expected.items():
        if dtype != "f32":
            require(table[name + ".scale"][0] == sum(table[name]), f"misplaced scale for {name}")
    cursor = 0
    for offset, length in sorted(table.values()):
        require(cursor == offset, "noncontiguous tensor offsets")
        cursor += length
    image = spec["image"]
    require(type(image) is dict and image.keys() == {"file", "bytes", "sha256"},
            "invalid image metadata")
    filename = ("head.bin" if layer == 24 else "layer.bin") if decoder else "attention.bin"
    require(image["file"] == filename and type(image["bytes"]) is int and
            image["bytes"] == cursor, "unexpected file or image length")
    require(type(image["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", image["sha256"]),
            "invalid image digest")
    return spec, {name: table[name] for name in expected}


def fixture(path):
    spec, table = validated_table(path)
    cursor = spec["image"]["bytes"]
    with checked_open(path.with_name("attention.bin"), size=cursor) as source:
        data = source.read(cursor + 1)
    require(len(data) == cursor and hashlib.sha256(data).hexdigest() == spec["image"]["sha256"],
            "attention image digest mismatch")
    # The child receives only strongly typed, contiguous bytes. Actual model
    # projections finish before the two expected arrays are read for scoring.
    view = memoryview(data)
    parts = (view[start:start + size] for start, size in table.values())
    return spec, b"".join(parts)


def save(path, content):
    with path.open("x", encoding="utf-8") as file:
        json.dump(content, file, allow_nan=False, separators=(",", ":"))
        file.write("\n")


def options(spec, tile_cols, inject):
    cols = 32 if tile_cols is None else tile_cols
    require(1 <= cols <= 128, "tile-cols must be in [1,128]")
    position, site = "-", "none"
    if inject is not None:
        require(re.fullmatch(r"(0|[1-9][0-9]*):(history|tile-[1-9][0-9]*|commit)", inject),
                "expected POSITION:history, POSITION:tile-N or POSITION:commit")
        position, site = inject.split(":")
        require(int(position) < spec["positions"], "fault position out of bounds")
        require(spec["layer_type"] == "linear_attention" or site == "commit", "unsupported fault site")
        if site.startswith("tile-"):
            require(int(site[5:]) <= 16 * ((128 + cols - 1) // cols), "fault tile out of bounds")
    return cols, position, site


def execute(args):
    out = args.output
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        print("expected an empty or new output directory", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    try:
        spec, data = fixture(args.manifest)
        require(args.tile_cols is None or spec["layer_type"] == "linear_attention",
                "tile-cols applies only to linear attention")
        cols, position, site = options(spec, args.tile_cols, args.inject)
    except (ValueError, OSError, RecursionError) as error:
        save(out / "result.json", dict(status="CONFIG", numeric_checked=False, error=str(error)))
        print(error, file=sys.stderr)
        return 2
    meta = dict(schema_version="0.1", experiment="qwen-attention-f32", isa_version=None,
                measured_hardware=False, sim_time_ns=None, layer_index=spec["layer_index"],
                layer_type=spec["layer_type"], positions=spec["positions"],
                tile_cols=cols if spec["layer_type"] == "linear_attention" else None,
                inject=args.inject, image_sha256=spec["image"]["sha256"])
    save(out / "manifest.json", dict(meta, fixture=spec, build=BUILD))
    engine = Path(__file__).resolve().with_name("siant-qwen-engine")
    proc = subprocess.run([engine, spec["layer_type"], str(spec["positions"]), str(cols), position, site],
                          input=data, capture_output=True)
    if proc.returncode not in (0, 4):
        error = proc.stderr.decode(errors="replace").strip() or "attention engine failed"
        status = {2: "CONFIG", 3: "NUMERIC"}.get(proc.returncode, "INTERNAL")
        save(out / "result.json", dict(meta, status=status, numeric_checked=False, error=error))
        print(error, file=sys.stderr)
        return proc.returncode if proc.returncode in (2, 3) else 5
    report = read_json(proc.stdout)
    report.update(meta)
    save(out / "validation.json", report)
    for entry in report["steps"]:
        del entry["heads"], entry["output"]
    save(out / "result.json", report)
    print(f"{spec['layer_type']} layer {spec['layer_index']} {report['status']} "
          f"{report['elements']} values, max absolute error {report['max_abs_error']:.9g}")
    return proc.returncode


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description=(
        "Qwen3.5-0.8B isolated F32 attention experiment, no ISA or timing model"))
    parser.add_argument("--manifest", type=Path, required=True, help="verified layer fixture")
    parser.add_argument("--output", type=Path, required=True, help="empty or new result directory")
    parser.add_argument("--tile-cols", type=int, help="linear state columns (1..128, default 32)")
    parser.add_argument("--inject", help="abort, verify and retry POSITION:history, :tile-N or :commit")
    try:
        return execute(parser.parse_args())
    except (OSError, ValueError) as error:
        print(f"siant-qwen-attention: {error}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
