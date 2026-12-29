#!/usr/bin/env python3
"""Recompute aggregate resources for completed Qwen3.5 bounded group generation.

Reads manifest.json, result.json and layout.json only. This is an independent
accounting check, not numerical verification, artifact authentication or replay.
Scope: W8A8/W4A8, 32 state columns, 64 KiB windows, no injected interruptions.
"""
import argparse
import hashlib
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/models"))
import qwen_budget as budget
from siant_image import canonical, checked_open, read_json, require

VOCAB, HIDDEN, FFN = 248320, 1024, 3584
LAYERS = len(budget.ORDER)
LINEAR = budget.ORDER.count(budget.LINEAR)
FULL = LAYERS-LINEAR
HEADS, KV, WORDS = 8, 2, 256
VEC = WORDS*4
LOGITS = VOCAB*4


def expect(doc, where, **fields):
    for key, value in fields.items():
        require(key in doc and canonical(doc[key]) == canonical(value), f"{where}: {key}")


def ceiling(length, block):
    return (length+block-1)//block


def catalog(precision, context, n):
    # One read of each projection matrix and its scale vector per position.
    # The tied embedding gathers one additional I8 row and one F32 scale.
    ddr = {}
    matrices = tiles = groups = packed = macs = 0
    for key, shape in budget.shapes():
        name = key.replace("layers.", "layer.") if key.startswith("layers.") else "model."+key
        if len(shape) != 2:
            size = 4*math.prod(shape)
            ddr[name] = (size, False, size*n, 0)
            continue
        height, width = shape
        tied = key == budget.TIED
        four = precision == "w4a8" and not tied
        row = width//2 if four else width
        ddr[name] = (height*row, False, (height+int(tied))*row*n, 0)
        ddr[name+".scale"] = (4*height, False, 4*(height+int(tied))*n, 0)
        # One 512-byte scale slot limits a weight tile to 128 rows.
        # Group only whole tiles in the reused AXI vector slots.
        rows = min(128, budget.WINDOW//row)
        group = (6144//rows)*rows
        matrices += 1
        tiles += ceiling(height, rows)
        groups += ceiling(height, group)
        if four:
            packed += ceiling(height, rows)
        macs += height*width
    triangle = n*(n+1)//2
    for layer, kind in enumerate(budget.ORDER):
        if kind == budget.LINEAR:
            for bank in (0, 1):
                for label, size in (("state", 16*128*128*4), ("history", 3*6144*4)):
                    ddr[f"layer.{layer}.bank.{bank}.{label}"] = (
                        size, True, size*((n+1-bank)//2), size*((n+bank)//2))
        else:
            for label in ("keys", "values"):
                ddr[f"layer.{layer}.{label}"] = (KV*VEC*context, True, HEADS*VEC*triangle, KV*VEC*n)
    ddr["rotary"] = (context*64*4, False, n*FULL*64*4, 0)
    # Words, complete reads and writes per position. Head/conv/FFN slices
    # here are counted in bytes, not as a single transfer on the wire.
    normalized = LINEAR*4 + FULL*3 + LAYERS*4 + 1
    scratch = {
        "residual": (HIDDEN, 2*LAYERS+1, LAYERS+1), "skip": (HIDDEN, 2*LAYERS, LAYERS),
        "normalized": (HIDDEN, normalized, 4*LAYERS+1),
        "gate": (FFN, LAYERS, LAYERS), "up": (FFN, LAYERS, LAYERS),
        "product": (FFN, LAYERS, LAYERS), "qkv": (6144, LINEAR, LINEAR),
        "convolution": (6144, LINEAR, LINEAR), "z": (2048, LINEAR, LINEAR),
        "a": (16, LINEAR, LINEAR), "b": (16, LINEAR, LINEAR),
        "heads": (2048, LAYERS, LAYERS), "query_gate": (4096, FULL, FULL),
        "kv": (1024, FULL, FULL), "logits": (VOCAB, 0, 1),
    }
    for name, (words, loads, stores) in scratch.items():
        ddr["scratch."+name] = (words*4, True, loads*words*4*n, stores*words*4*n)
    axi = {"weight": 65536, "decoded_or_state": 131072 if precision == "w4a8" else 65536,
           "input": 24576, "row_scales": 512, "output": 24576, "aux": 4096}
    dtcm = {"codes": 6144, "activation_scale": 4, "vectors": 4096,
            "scores": 4*context, "gain": 1024, "coefficients": 128}
    return {"ddr": ddr, "axi": axi, "dtcm": dtcm}, (matrices, tiles, groups, packed, macs)


def count_commands(n, projections):
    matrices, tiles, groups, packed, _ = projections
    norms = 2*LAYERS+1
    stripes = LINEAR*(6144//256)
    linear_heads, queries = LINEAR*16, FULL*HEADS
    state_tiles = linear_heads*(128//32)
    # Each of the eight queries rereads its two KV prefixes separately.
    # K uses one GEMV per window, V one accumulating GEMV per prior row.
    blocks = sum(ceiling(length, budget.WINDOW//VEC) for length in range(1, n+1))
    prefixes = n*(n+1)//2
    # Projection input, weight tiles, groups, embedding, norms, FFN/residual,
    # recurrent layers, full attention and its variable-length KV reads.
    loads = n*(matrices+tiles+groups + 2+2*norms+6*LAYERS
               + 3*stripes+5*LINEAR+4*linear_heads+state_tiles + 4*FULL+queries)
    loads += 2*queries*blocks
    stores = n*(groups+1+norms+3*LAYERS + 2*stripes+state_tiles+linear_heads + 2*KV*FULL+queries)
    ops = {(1, 0): 1, (2, 0): 2, (3, 0): 2, (16, 0): loads, (17, 0): stores,
           (18, 0): n*(3*linear_heads+state_tiles),
           (33, 1): queries*(blocks+prefixes), (33, 2): tiles*n,
           (35, 1): n*2*LAYERS, (36, 1): n*(LAYERS+linear_heads), (37, 1): n*queries,
           (38, 1): n*(norms+linear_heads+FULL+queries), (39, 1): n*queries,
           (40, 1): n*(LAYERS+linear_heads), (41, 1): n*(FULL+queries), (42, 2): n*matrices,
           (43, 2): n, (43, 3): n*tiles, (46, 4): n*packed,
           (128, 0): loads, (129, 0): stores, (130, 0): stores}
    # Local adapter invocations, read bytes and write bytes per position.
    centered = (norms*HIDDEN + 2*FULL*WORDS)*4
    ext = {
        "unit_offset": (norms+2*FULL, centered, centered),
        "causal_conv4_silu": (stripes, stripes*8192, stripes*4096),
        "delta_coefficients": (LINEAR, LINEAR*256, LINEAR*128),
        "delta_unit": (linear_heads, linear_heads*1024, linear_heads*1024),
        "delta_tile": (state_tiles, state_tiles*(16384+2*512+128+8), state_tiles*(16384+128)),
        "sigmoid_gate": (queries, queries*2*VEC, queries*VEC),
    }
    frames = sum(ops.values())
    return dict(instructions=[dict(op=op, fmt=fmt, count=count) for (op, fmt), count in ops.items() if count],
                requests=frames, replies=frames, request_bytes=52*frames, response_bytes=52*frames,
                dma_locks_checked=loads+stores, flush_visibility_checked=stores,
                extensions={key: v[0]*n for key, v in ext.items()},
                extension_read_bytes=n*sum(v[1] for v in ext.values()),
                extension_write_bytes=n*sum(v[2] for v in ext.values()))


def feedback(manifest, result, ctx, n):
    """Separate generated tokens from the committed prompt and sampled inputs."""
    prompt, maximum, eos = (manifest[k] for k in ("prompt_ids", "max_new_tokens", "eos_id"))
    top = result["top1"]
    require(type(prompt) is list and 1 <= len(prompt) <= n and type(top) is list and len(top) == n and
            all(type(i) is int and 0 <= i < VOCAB for i in prompt+top) and
            (eos is None or type(eos) is int and 0 <= eos < VOCAB) and type(maximum) is int and
            0 <= maximum <= ctx-len(prompt)+1, "invalid sampling parameters")
    chosen = top[len(prompt)-1:] if maximum else []
    ended = bool(chosen) and chosen[-1] == eos
    require(eos not in chosen[:-1] and len(chosen) <= maximum and (ended or len(chosen) == maximum)
            and n == len(prompt)+max(0, len(chosen)-1), "EOS or position boundary")
    reason = "prefill_only" if not maximum else "eos" if ended else "max_new_tokens"
    expect(result, "result", prompt_ids=prompt, max_new_tokens=maximum, eos_id=eos,
           stop_reason=reason, generated_ids=chosen, input_ids=prompt+chosen[:-1])
    return len(chosen), reason


def verify(manifest, result, layout):
    """Check decoded reports. Use audit() for file and layout digest checks."""
    precision = manifest["precision"]
    require(precision in ("w8a8", "w4a8"), "unknown precision")
    fixed = dict(schema_version="0.1", model_id=budget.MODEL, revision=budget.REV,
                 experiment="qwen-text-greedy-"+precision, precision=precision, tile_cols=32,
                 projection="group", execution="bounded", interrupt=None, sampling="argmax-lowest-index",
                 measured_hardware=False, isa_version=None, sim_time_ns=None, v01_loadable=False)
    expect(manifest, "manifest", **fixed, node_count=1, window_count=2)
    limits = manifest["limits"]
    ctx, n = limits["context"], result["positions"]
    require(type(ctx) is type(n) is int and 1 <= n <= ctx <= 512, "invalid context or positions")
    expect(limits, "limits", window_bytes=budget.WINDOW)
    cap = budget.plan(ctx)["variants"][precision]
    selections, reason = feedback(manifest, result, ctx, n)
    expect(result, "result", **fixed, status="OK", context=ctx, attempts=n, commits=n,
           aborted=0, rollback_verified=None,
           aborted_tensor_bytes=0, host_logits_read_bytes=LOGITS*n, embedding_read_bytes=1028*n,
           weight_bytes=cap["weight_bytes"], weight_read_bytes=(cap["weight_bytes"]+1028)*n,
           kv_capacity_bytes=FULL*2*KV*VEC*ctx, recurrent_and_history_capacity_bytes=40402944,
           state_tile_bytes=32*128*4, convolution_tile_channels=256, layout_file="layout.json")
    expect(layout, "layout", schema_version="0.1", alignment=32)
    arrays, projections = catalog(precision, ctx, n)
    device = result["device"]
    for kind, start, bound in (("ddr", 0, budget.GIB), ("axi", 1 << 24, budget.AXI),
                               ("dtcm", 2 << 24, budget.DTCM)):
        required = arrays[kind].copy()
        cursor = start
        for item in layout[kind]:
            name = item["name"]
            require(name in required, f"unexpected or duplicate {kind} object: {name}")
            size = required.pop(name)
            if kind == "ddr":
                size, writable, reads, writes = size
                expect(item, name, read_bytes=reads, write_bytes=writes)
            else:
                writable = True
            expect(item, name, bytes=size, writable=writable, address=cursor)
            cursor += budget.aligned(size)
        require(not required, f"missing {kind} objects")
        limit = limits[kind+"_bytes"]
        require(type(limit) is int and cursor-start <= limit <= bound, f"{kind} capacity")
        expect(device, "device", **{kind+"_bytes": limit})
        field = "_allocated_bytes" if kind == "ddr" else "_reserved_bytes"
        expect(result, "result", **{kind+field: cursor-start})
    loads = sum(obj[2] for obj in arrays["ddr"].values())
    stores = sum(obj[3] for obj in arrays["ddr"].values())
    _, tiles, groups, _, macs = projections
    expect(result, "result", ddr_read_bytes=loads, ddr_write_bytes=stores,
           ddr_allocated_bytes=cap["modeled_bytes"], external_tensor_bytes=loads+stores,
           projection_groups=groups*n, max_projection_group_rows=6144, projection_tiles=tiles*n,
           projection_macs=macs*n)
    commands = count_commands(n, projections)
    expect(device, "device", wire_version="0.1", node_count=1, window_count=2, window_bytes=budget.WINDOW,
           v01_loadable=False, frame_replayable=False, load_bytes=loads, store_bytes=stores, **commands)
    return dict(scope="bounded-group-resource-accounting", precision=precision, context=ctx, positions=n,
                stop_reason=reason, selections=selections, fed_back_tokens=max(0, selections-1),
                objects=len(arrays["ddr"]), ddr_read_bytes=loads, ddr_write_bytes=stores,
                kv_read_bytes=FULL*HEADS*VEC*n*(n+1), kv_write_bytes=FULL*2*KV*VEC*n,
                requests=commands["requests"], host_logits_read_bytes=LOGITS*n,
                raw_logits_checked=False, wire_replayed=False, measured_hardware=False, sim_time_ns=None)


def audit(run):
    """Check just the three small files. No weights, reference or logits are needed."""
    data = {}
    for name in ("manifest.json", "result.json", "layout.json"):
        with checked_open(Path(run)/name, limit=2 << 20) as src:
            data[name] = src.read()
    hashes = {key: hashlib.sha256(raw).hexdigest() for key, raw in data.items()}
    manifest, result, layout = (read_json(raw) for raw in data.values())
    expect(result, "result", layout_sha256=hashes["layout.json"])
    return dict(**verify(manifest, result, layout), run_sha256=hashes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--run", type=Path, required=True, help="generator or compact evidence directory")
    try:
        print(canonical(audit(parser.parse_args().run)))
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError) as error:
        sys.exit(f"Qwen resource check failed: {error}")
