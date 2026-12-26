#!/usr/bin/env python3
"""Bound Qwen3.5 text storage and model a transactional state tile. No v0.1 image is produced."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"reference"))
from qwen_attention import INDEX, MODEL, PINS, PREFIX, REV, WEIGHT, verify
from siant_image import checked_open, read_json, require


LINEAR, FULL = "linear_attention", "full_attention"
ORDER = ([LINEAR]*3+[FULL])*6
GIB = 1 << 30
WINDOW = 64 << 10
LINE = 32
AXI, DTCM = 256 << 10, 96 << 10
TIED = "embed_tokens.weight"
OPTIONS = ("f32", "w8a8", "w4a8")


def shapes():
    """Cross-check against the published inventory, including attention-specific norms."""
    yield TIED, [248320, 1024]
    yield "norm.weight", [1024]
    for i, kind in enumerate(ORDER):
        p = f"layers.{i}."
        yield p+"input_layernorm.weight", [1024]
        yield p+"post_attention_layernorm.weight", [1024]
        for key in ("gate", "up"):
            yield p+"mlp."+key+"_proj.weight", [3584, 1024]
        yield p+"mlp.down_proj.weight", [1024, 3584]
        if kind == LINEAR:
            a = p+"linear_attn."
            for key, rows in (("a", 16), ("b", 16), ("qkv", 6144), ("z", 2048)):
                yield a+"in_proj_"+key+".weight", [rows, 1024]
            yield a+"out_proj.weight", [1024, 2048]
            yield a+"conv1d.weight", [6144, 1, 4]
            yield a+"norm.weight", [128]
            yield a+"A_log", [16]
            yield a+"dt_bias", [16]
        else:
            a = p+"self_attn."
            for key, rows in (("q", 4096), ("k", 512), ("v", 512)):
                yield a+key+"_proj.weight", [rows, 1024]
            yield a+"o_proj.weight", [1024, 2048]
            yield a+"q_norm.weight", [256]
            yield a+"k_norm.weight", [256]


def inspect_header(header, index, payload):
    expected = dict(shapes())
    require(len(header) == 488 and set(header) == set(index) and
            set(index.values()) == {WEIGHT}, "wrong weight inventory")
    cursor = 0
    counts, byte_counts = Counter(), Counter()
    for name, desc in sorted(header.items(), key=lambda entry: entry[1]["data_offsets"][0]):
        first, end = desc["data_offsets"]
        dtype, shape = desc["dtype"], desc["shape"]
        require(first == cursor and first < end <= payload and dtype in ("F32", "BF16")
                and shape and all(type(v) is int and v > 0 for v in shape)
                and end-first == math.prod(shape)*(4 if dtype == "F32" else 2), "wrong range: "+name)
        cursor = end
        if name.startswith(PREFIX):
            group = "text"
            suffix = name[len(PREFIX):]
            require(expected.pop(suffix, None) == shape, "unexpected text tensor: "+name)
            wide = suffix.endswith(("linear_attn.norm.weight", "linear_attn.A_log"))
            require(dtype == ("F32" if wide else "BF16"), "unexpected text encoding: "+name)
        elif name.startswith("model.visual."):
            group = "excluded_vision"
        else:
            require(name.startswith("mtp."), "unknown model component")
            group = "excluded_mtp"
        counts[group] += 1
        byte_counts[group] += end-first
    require(cursor == payload and not expected, "missing tensors or trailing data")
    return dict(tensor_counts=dict(counts), source_bytes=dict(byte_counts),
                payload_bytes=payload, sha256=PINS[WEIGHT][1])


def audit(source):
    verify(source)
    cfg = read_json((source/"config.json").read_bytes())["text_config"]
    require(cfg["layer_types"] == ORDER and cfg["num_hidden_layers"] == len(ORDER)
            and cfg["tie_word_embeddings"] is True and cfg["rope_parameters"]["rope_theta"] == 10_000_000
            and cfg["rope_parameters"]["partial_rotary_factor"] == .25, "unsupported text configuration")
    index = read_json((source/INDEX).read_bytes())["weight_map"]
    size = PINS[WEIGHT][0]
    with checked_open(source/WEIGHT, size=size) as inp:
        length = int.from_bytes(inp.read(8), "little")
        require(0 < length <= 1 << 20, "header length")
        header = read_json(inp.read(length))
        header.pop("__metadata__", None)
        return inspect_header(header, index, size-8-length)


def aligned(n):
    return (n+LINE-1)//LINE*LINE


def weights(precision):
    require(precision in OPTIONS, "unknown precision")
    items = Counter()
    for name, shape in shapes():
        if len(shape) != 2:
            items["f32_vectors_and_conv"] += aligned(4*math.prod(shape))
            continue
        rows, cols = shape
        bits = 32 if precision == "f32" else 8 if precision == "w8a8" or name == TIED else 4
        if bits < 32:
            items["row_scales"] += aligned(rows*4)
        items["tied_embedding" if name == TIED else "other_matrices"] += aligned(rows*((bits*cols+7)//8))
    return dict(items)


def state_tile(width):
    """One head streamed by value columns, two versions in separate, contiguous DDR objects."""
    require(type(width) is int and 8 <= width <= 128 and width % 8 == 0 and 128 % width == 0,
            "tile must divide 128 and use complete 32-byte rows")
    slab = 128*width*4
    # A pair of windows for input and pending output. Scratch for q, k and three
    # value stripes. A following phase may only reuse these ranges after FLUSH.
    axi, dtcm = 2*slab, 2*128*4+3*width*4
    require(slab <= WINDOW and axi <= AXI and dtcm <= DTCM, "state tile exceeds a local pool")
    slices = 18*16*(128//width)
    return dict(value_columns=width, slab_bytes=slab, stripes_per_token=slices,
                state_read_bytes=slab*slices, state_write_bytes=slab*slices,
                axi_live_bytes=axi, dtcm_vector_bytes=dtcm, windows=2, window_capacity_bytes=WINDOW,
                packing="layer/version/head/stripe/key/value_lane", covers="state update only")


def plan(context, width=32, capacity=GIB):
    require(type(context) is int and 1 <= context <= 512, "D1 budget is for 1..512 positions")
    require(type(capacity) is int and 0 < capacity < 1 << 63, "invalid DDR capacity")
    # KV is append-only, while every overwritten object needs a committed and
    # tentative version until all 24 layers have finished the position.
    state = dict(recurrent=2*18*16*128*128*4, history=2*18*3*6144*4,
                 kv=6*2*2*context*256*4, rotary=64*context*4)
    # Explicit DDR objects, each aligned, no sharing across roles. This model
    # excludes traces, the host tokenizer, and the lab oracle checkpoints.
    scratch = dict(residual_pair=2*1024*4, normalized=1024*4, gate_up_product=3*3584*4,
                   qkv=6144*4, convolution_out=6144*4, z=2048*4, a_b=2*16*4, heads=2048*4,
                   q_and_output_gate=4096*4, kv_candidate=2*512*4, logits=248320*4)
    require(all(v == aligned(v) for v in (*state.values(), *scratch.values())), "object alignment")
    rows = {}
    for precision in OPTIONS:
        values = weights(precision)
        model = sum(values.values())
        total = model+sum(state.values())+sum(scratch.values())
        rows[precision] = dict(components=values, weight_bytes=model, modeled_bytes=total,
                               free_bytes=capacity-total, fits_modeled_objects=capacity >= total)
    tile = state_tile(width)
    require(tile["state_write_bytes"]*2 == state["recurrent"], "incorrect stripe coverage")
    return dict(schema_version=1, kind="qwen-text-DDR-estimate", model_id=MODEL, revision=REV,
                context=context, capacity_bytes=capacity, text_parameters=sum(math.prod(s) for _, s in shapes()),
                state_bytes=state, scratch_bytes=scratch, state_update=tile, variants=rows,
                line_bytes=LINE, reference_format="F32 state, I8 tied embedding for W8/W4, F32 row scales",
                measured_hardware=False, deployable=False, v01_loadable=False,
                exclusions=["vision", "MTP", "host", "runtime metadata", "trace", "allocator fragmentation"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True, help="source fetched by qwen_attention.py")
    p.add_argument("--context", type=int, default=512)
    p.add_argument("--value-columns", type=int, default=32)
    p.add_argument("--capacity-bytes", type=int, default=GIB)
    p.add_argument("--output", type=Path, help="new JSON file")
    args = p.parse_args()
    data = plan(args.context, args.value_columns, args.capacity_bytes)
    data["source"] = audit(args.source)
    result = json.dumps(data, indent=2, allow_nan=False)+"\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as fp:
            fp.write(result)
    print(result, end="")
