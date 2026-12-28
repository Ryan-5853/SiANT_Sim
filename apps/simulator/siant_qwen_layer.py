#!/usr/bin/env python3
"""Check a Qwen3.5 layer or text prefix in F32, W8A8 or W4A8. No timing model. Bounded execution mixes v0.1 frames and local extensions."""

import argparse
import hashlib
import re
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

from siant_image import checked_open, read_json, require
from siant_qwen import BUILD, MODEL, REVISION, options, save, shapes, validated_table

ENGINE = Path(__file__).resolve().with_name("siant-qwen-layer-engine")
VOCAB, WIDTH = 248320, 1024
LIMITS = dict(context=512, ddr_bytes=1 << 30, axi_bytes=256 << 10,
              dtcm_bytes=96 << 10, window_bytes=64 << 10)


def layer_shapes(kind, n):
    if kind == "lm_head":
        yield "model.embed_tokens.weight", [VOCAB, WIDTH]
        yield "model.norm.weight", [WIDTH]
        yield "expected_norm", [n, WIDTH]
        yield "expected_logits", [n, VOCAB]
        return
    yield "input", [n, WIDTH]
    yield "input_layernorm.weight", [WIDTH]
    yield "post_attention_layernorm.weight", [WIDTH]
    yield "mlp.gate_proj.weight", [3584, WIDTH]
    yield "mlp.up_proj.weight", [3584, WIDTH]
    yield "mlp.down_proj.weight", [WIDTH, 3584]
    for name, dimensions in shapes(kind, n):
        if name not in ("hidden_states", "expected", "expected_heads"):
            yield name, dimensions
    yield "expected_output", [n, WIDTH]
    yield "hidden_states", [n, WIDTH]
    yield "expected_heads", [n, 2048]
    yield "expected", [n, WIDTH]
    yield "expected_residual", [n, WIDTH]
    yield "expected_post_norm", [n, WIDTH]
    yield "expected_product", [n, 3584]


def table(path):
    spec, entries = validated_table(path, layer_shapes, decoder=True)
    return spec, entries, path.with_name(spec["image"]["file"])


def digest(stream):
    sha = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        sha.update(chunk)
    return sha.hexdigest()


@contextmanager
def image(layer):
    spec, _, path = layer
    with checked_open(path, size=spec["image"]["bytes"]) as src:
        require(digest(src) == spec["image"]["sha256"], f"{path}: digest mismatch")
        src.seek(0)
        yield src


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code if code in (2, 3) else 5


def info(experiment, precision):
    return dict(schema_version="0.1", experiment=f"{experiment}-{precision}", precision=precision,
                model_id=MODEL, revision=REVISION,
                isa_version=None, sim_time_ns=None, measured_hardware=False,
                dtype="f32", byte_order="little")


def layer_info(spec, tile, chained, inject):
    kind = spec["layer_type"]
    index = spec["layer_index"]
    meta = info("qwen-layer", spec.get("precision", "f32"))
    meta.update(layer_type=kind, layer_index=index, positions=spec["positions"],
                tile_cols=tile if kind == "linear_attention" else None,
                input_source="snapshot" if not chained else
                             "embedding" if index == 0 else "previous_layer",
                inject=inject, image_sha256=spec["image"]["sha256"])
    return meta


def finish(out, meta, report):
    index = meta["layer_index"]
    report.update(meta)
    with checked_open(out / "actual.bin", size=report["actual_bytes"]) as actual:
        report["actual_sha256"] = digest(actual)
    save(out / "result.json", report)
    print(f"layer {index} {report['status']} {report['elements']} values, "
          f"max absolute error {report['max_abs_error']:.9g}", flush=True)
    return report


def compute(layer, src, out, previous, columns, inject=None):
    spec, entries, _ = layer
    kind = spec["layer_type"]
    if kind != "linear_attention" and previous is None:
        require(columns is None, "tile-cols applies only to linear attention")
    tile, position, site = options(spec, columns, inject)
    meta = layer_info(spec, tile, previous is not None, inject)
    index = spec["layer_index"]
    save(out / "manifest.json", dict(meta, build=BUILD, fixture=spec))
    argv = [ENGINE, kind, str(spec["positions"]), str(tile), position, site,
            previous.absolute() if previous else "-", meta["precision"],
            *(str(row[0]) for row in entries.values())]
    proc = subprocess.run(argv, cwd=out, stdin=src, capture_output=True)
    if proc.returncode not in (0, 4):
        message = proc.stderr.decode(errors="replace").strip() or "layer engine failed"
        raise Failure(proc.returncode, f"layer {index} {message}")
    report = read_json(proc.stdout)
    return finish(out, meta, report)


def parameters(root):
    layers = [table(root / f"layer-{i}" / "manifest.json") for i in range(24)]
    layers.append(table(root / "head" / "manifest.json"))
    for index, (spec, _, _) in enumerate(layers):
        require(spec["layer_index"] == index, f"unexpected index for layer {index}")
        require(spec.get("precision", "f32") == layers[0][0].get("precision", "f32"),
                f"mixed precision at layer {index}")
    return layers


def prefix(root):
    layers = parameters(root)
    tokens = None
    for index, (spec, _, _) in enumerate(layers):
        ids = spec.get("oracle", {}).get("token_ids")
        require(type(ids) is list and len(ids) == spec["positions"] and
                all(type(i) is int and 0 <= i < VOCAB for i in ids), f"invalid IDs at layer {index}")
        require(tokens is None or tokens == ids, f"prefix mismatch at layer {index}")
        tokens = ids
    return layers, tokens


def summary(reports, tokens, columns):
    result = info("qwen-text-prefix", reports[0]["precision"])
    result.update(positions=len(tokens), input_ids=tokens, tile_cols=columns,
                  atol=reports[0]["atol"], rtol=reports[0]["rtol"],
                  numeric_checked=True, numeric_valid=all(r["numeric_valid"] for r in reports),
                  execution="layer_major", layers=[], first_mismatch=None,
                  top1=[s["top1"] for s in reports[-1]["steps"]],
                  expected_top1=[s["expected_top1"] for s in reports[-1]["steps"]])
    result["status"] = "OK" if result["numeric_valid"] else "MISMATCH"
    keys = ("elements", "mismatches", "projection_macs", "projection_tiles",
            "projection_weight_bytes", "projection_scale_bytes",
            "kv_read_bytes", "kv_write_bytes", "kv_clear_bytes", "state_read_bytes",
            "state_write_bytes", "history_read_bytes", "history_write_bytes", "tile_transfers")
    for key in keys:
        result[key] = sum(r[key] for r in reports)
    for key in ("max_abs_error", "max_error_over_limit", "max_projection_tile_bytes", "projection_operand_peak_bytes"):
        result[key] = max(r[key] for r in reports)
    worst = max(reports, key=lambda r: r["max_abs_error"])
    result["max_error_at"] = dict(worst["max_error_at"], layer_index=worst["layer_index"])
    for report in reports:
        if report["first_mismatch"] and result["first_mismatch"] is None:
            result["first_mismatch"] = dict(report["first_mismatch"], layer_index=report["layer_index"])
        result["layers"].append({k: report[k] for k in (*keys, "layer_index", "layer_type",
                                "status", "numeric_valid", "max_abs_error", "max_error_over_limit",
                                "image_sha256", "actual_sha256", "first_mismatch")})
    return result


def interrupted(value, layers, columns, *, positions=None):
    if value is None:
        return "-", "-", "none"
    hit = re.fullmatch(r"(0|[1-9][0-9]*):(0|[1-9][0-9]*|head):(history|commit|tile-[1-9][0-9]*)",
                       value)
    require(hit, "expected POSITION:LAYER:history, :tile-N or :commit")
    position, layer, site = hit.groups()
    index = 24 if layer == "head" else int(layer)
    require(0 <= index <= 24, "invalid layer to interrupt")
    spec = layers[index][0]
    if positions is not None:
        spec = dict(spec, positions=positions)
    options(spec, columns, f"{position}:{site}")
    return position, str(index), site


def resources(manifest, args, tile, positions):
    require(manifest["precision"] in ("w8a8", "w4a8"), "F32 exceeds the bounded 1 GiB limit")
    limits = {key: upper if getattr(args, key) is None else getattr(args, key)
              for key, upper in LIMITS.items()}
    for key, value in limits.items():
        require(0 < value <= LIMITS[key], f"invalid {key} limit")
    require(limits["context"] >= positions, "bounded context too short")
    require(tile in (8, 16, 32, 64, 128) and limits["window_bytes"] % 32 == 0 and
            tile * 128 * 4 <= limits["window_bytes"], "invalid state stripe or window capacity")
    manifest.update(limits=limits, wire_log=args.wire_log, v01_loadable=False,
                    projection=args.projection or "tile",
                    measured_hardware=False, node_count=1, window_count=2)


def run_prefix(out, manifest, layers, argv, generation=(), *, run=subprocess.run):
    save(out / "manifest.json", manifest)
    with ExitStack() as stack:
        descriptors = []
        for index, layer in enumerate(layers):
            _, offsets, path = layer
            source = stack.enter_context(image(layer))
            if not generation:
                (out / ("head" if index == 24 else f"layer-{index}")).mkdir()
            if sys.platform.startswith("linux"):
                # Pin each verified file while the native process reads the
                # same descriptor. No directory walk inside the compute loop.
                fd = source.fileno()
                descriptors.append(fd)
                path = Path(f"/proc/self/fd/{fd}")
            argv.extend((path.absolute(), ",".join(str(v[0]) for v in offsets.values())))
        if "limits" in manifest:
            argv.extend([*map(str, manifest["limits"].values()), str(int(manifest["wire_log"]))])
        argv.extend(map(str, generation))
        if manifest.get("projection") == "group":
            argv.append("group")
        proc = run(argv, cwd=out, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=descriptors)
    if proc.returncode and (generation or proc.returncode != 4):
        message = proc.stderr.decode(errors="replace").strip() or "prefix engine failed"
        raise Failure(proc.returncode, message)
    return read_json(proc.stdout)


def bounded_evidence(out, result, wire_log):
    result.update(traffic_scope="all_device_prefetch_flush_including_retries",
                  peak_scope="kernel_operands_and_separate_reserved_pools", v01_loadable=False)
    with checked_open(out / "layout.json", limit=1 << 20) as layout:
        result["layout_sha256"] = digest(layout)
    if wire_log:
        with checked_open(out / "operations.jsonl", size=(out / "operations.jsonl").stat().st_size) as log:
            result["device"]["operations_sha256"] = digest(log)


def by_position(args, out, layers, tokens, tile):
    fault = interrupted(args.interrupt, layers, tile)
    manifest = info("qwen-text-prefix", layers[0][0].get("precision", "f32"))
    bounded = args.execution == "bounded"
    execution = "bounded" if bounded else "position_major"
    manifest.update(input_ids=tokens, positions=len(tokens), tile_cols=tile, build=BUILD,
                    execution=execution, interrupt=args.interrupt,
                    images=[s["image"] for s, _, _ in layers])
    argv = [ENGINE.with_name("siant-qwen-prefix-engine"), ",".join(map(str, tokens)), str(tile),
            *fault, manifest["precision"]]
    if bounded:
        resources(manifest, args, tile, len(tokens))
    counters = run_prefix(out, manifest, layers, argv)
    reports = counters.pop("parts")
    for index, (layer, report) in enumerate(zip(layers, reports, strict=True)):
        folder = out / ("head" if index == 24 else f"layer-{index}")
        metadata = layer_info(layer[0], tile, True, None)
        metadata.update(execution=execution, interrupt=args.interrupt)
        save(folder / "manifest.json", dict(metadata, build=BUILD, fixture=layer[0]))
        finish(folder, metadata, report)
    entry = reports[0]["comparisons"]["input"]
    with (out / "layer-0" / "actual.bin").open("rb") as src, (out / "embedding.bin").open("xb") as dst:
        src.seek(entry["offset"])
        dst.write(src.read(4 * WIDTH * len(tokens)))
    result = summary(reports, tokens, tile)
    result.update(counters, execution=execution, interrupt=args.interrupt)
    result.update(traffic_scope="weights_including_embedding_recurrent_history_kv",
                  peak_scope="single_kernel_operands", measured_hardware=False)
    if bounded:
        bounded_evidence(out, result, args.wire_log)
    result["first_mismatch"] = min(
        (dict(r["first_mismatch"], layer_index=r["layer_index"])
         for r in reports if r["first_mismatch"]),
        key=lambda point: (point["position"], point["layer_index"]), default=None)
    save(out / "result.json", result)
    print(f"{result['status']} {result['elements']} values, top-1 {result['top1']}")
    return result


def stack(args, out):
    require(args.inject is None, "single-layer injection requires --manifest")
    layers, tokens = prefix(args.stack)
    tile, _, _ = options(layers[0][0], args.tile_cols, None)
    if args.execution in ("position", "bounded"):
        return by_position(args, out, layers, tokens, tile)
    require(args.interrupt is None, "--interrupt needs --execution position or bounded")
    manifest = info("qwen-text-prefix", layers[0][0].get("precision", "f32"))
    manifest.update(input_ids=tokens, positions=len(tokens), tile_cols=tile,
                    execution="layer_major", build=BUILD,
                    images=[s["image"] for s, _, _ in layers])
    save(out / "manifest.json", manifest)
    reports = []
    with image(layers[-1]) as head:
        # Both loop orders gather from the same tied weight rows. Only
        # the C/C++ kernels compute embedding and projection values.
        offsets = layers[-1][1]
        base = offsets["model.embed_tokens.weight"][0]
        scale = offsets.get("model.embed_tokens.weight.scale", (0, 0))[0]
        previous = out / "embedding.bin"
        argv = [ENGINE, "gather", manifest["precision"], str(base), str(scale), *map(str, tokens)]
        proc = subprocess.run(argv, cwd=out, stdin=head, capture_output=True)
        if proc.returncode:
            message = proc.stderr.decode(errors="replace").strip() or "embedding gather failed"
            raise Failure(proc.returncode, message)
        for index, layer in enumerate(layers[:-1]):
            folder = out / f"layer-{index}"
            folder.mkdir()
            with image(layer) as source:
                reports.append(compute(layer, source, folder, previous, tile))
            previous = folder / "actual.bin"
        folder = out / "head"
        folder.mkdir()
        head.seek(0)
        reports.append(compute(layers[-1], head, folder, previous, tile))
    result = summary(reports, tokens, tile)
    save(out / "result.json", result)
    print(f"{result['status']} {result['elements']} values, top-1 {result['top1']}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--manifest", type=Path, help="one decoder layer manifest.json")
    mode.add_argument("--stack", type=Path, help="directory containing layer-0 through layer-23 and head")
    parser.add_argument("--execution", choices=("layer", "position", "bounded"), default="layer",
                        help="layer order, position transactions, or bounded one-node W8/W4 simulation")
    for key, limit in LIMITS.items():
        parser.add_argument("--" + key.replace("_", "-"), type=int,
                            help=f"bounded execution only, default and maximum {limit}")
    parser.add_argument("--projection", choices=("tile", "group"),
                        help="bounded only, row scales and outputs per tile (default) or AXI group")
    parser.add_argument("--wire-log", action="store_true",
                        help="bounded only, log v0.1 frames and separate extensions (large output)")
    parser.add_argument("--interrupt", help="position or bounded execution, abort and retry POSITION:LAYER:SITE")
    parser.add_argument("--output", type=Path, required=True, help="empty or new output directory")
    parser.add_argument("--tile-cols", type=int, help="linear state columns (1..128, default 32, bounded 8/16/32/64/128)")
    parser.add_argument("--inject", help="single layer rollback test at POSITION:history, :tile-N or :commit")
    args = parser.parse_args()
    out = args.output
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        print("expected a new or empty output directory", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    try:
        if args.execution != "bounded":
            require(not args.wire_log and args.projection is None and
                    all(getattr(args, k) is None for k in LIMITS),
                    "resource limits, projection policy and wire logs need --execution bounded")
        if args.stack:
            result = stack(args, out)
        else:
            require(args.execution == "layer" and args.interrupt is None,
                    "position or bounded execution requires --stack")
            layer = table(args.manifest)
            require(layer[0]["layer_index"] != 24, "use --stack to verify the tied head")
            with image(layer) as source:
                result = compute(layer, source, out, None, args.tile_cols, args.inject)
        return 0 if result["numeric_valid"] else 4
    except (Failure, ValueError, RecursionError, OSError) as error:
        code = error.code if isinstance(error, Failure) else 2
        status = {2: "CONFIG", 3: "NUMERIC", 5: "INTERNAL"}[code]
        save(out / "result.json", dict(status=status, numeric_checked=False, error=str(error)))
        print(error, file=sys.stderr)
        return code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except OSError as error:
        print(f"siant-qwen-layer: {error}", file=sys.stderr)
        raise SystemExit(5)
