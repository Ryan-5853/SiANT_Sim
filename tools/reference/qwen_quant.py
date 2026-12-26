#!/usr/bin/env python3
"""Ordered CPU reference for the standalone Qwen3.5 text W8A8 and W4A8 experiments."""
import argparse
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"models"))
import qwen_budget as budget
from qwen_attention import MODEL, PINS, REV, TOKENS, WEIGHT
from siant_image import file_digest, read_json, require
from smollm2_cpu import unpack4

F = np.float32
EMBED = "model.embed_tokens.weight"
INVENTORY = "d6faebfb8fa1e5a0c586449b8808dfb7ec2dd5ba47d71b5d3aabec4ba6760af7"
N = len(TOKENS)
LIBM = ctypes.CDLL("libm.so.6")


def scalar(name, n=1):
    fn = getattr(LIBM, name)
    fn.argtypes = [ctypes.c_float]*n
    fn.restype = ctypes.c_float
    return fn


expf, log1pf, sinf, cosf, powf = (scalar("expf"), scalar("log1pf"), scalar("sinf"),
                                  scalar("cosf"), scalar("powf", 2))


def apply(fn, x):
    return np.fromiter(map(fn, x.flat), dtype=F, count=x.size).reshape(x.shape)


def total(x, axis=-1):
    # A separate rounding point for every multiply and every addition.
    require(x.dtype == F, "non-binary32 operand")
    v = np.moveaxis(x, axis, -1)
    return np.add.accumulate(v, axis=-1, dtype=F)[..., -1]


def rms(x, gain, offset=True):
    inv = F(1)/np.sqrt(total(x*x)/F(x.shape[-1])+F(1e-6))
    return x*inv[..., None]*(F(1)+gain if offset else gain)


def unit(x):
    return x*(F(1)/np.sqrt(total(x*x)+F(1e-6)))[..., None]


def sigmoid(x):
    e = apply(expf, -np.abs(x))
    return np.where(x < 0, e, F(1))/(F(1)+e)


def rope(x):
    """Rotate only the first 64 values of each 256-wide head, split-half pairing."""
    freq = F(1)/np.array([powf(10000000, j/32) for j in range(32)], dtype=F)
    angles = np.arange(len(x), dtype=F)[:, None, None]*freq
    a, b = x[..., :32], x[..., 32:64]
    c, s = apply(cosf, angles), apply(sinf, angles)
    return np.concatenate((a*c-b*s, b*c+a*s, x[..., 64:]), axis=-1)


def quantize(x, limit):
    require(x.ndim == 2 and x.dtype == F and min(x.shape) > 0 and limit in (7, 127), "expected matrix")
    scale = np.abs(x).max(axis=1)/F(limit)
    scale[np.all(x == 0, axis=1)] = F(1)
    require(np.isfinite(scale).all() and (scale > 0).all(), "invalid quantization scale")
    code = np.clip(np.rint(x/scale[:, None]), -limit, limit).astype(np.int8)
    return code, scale


def pack4(x):
    require(x.dtype == np.int8 and x.ndim == 2 and x.shape[1] % 2 == 0
            and x.min() >= -7 and x.max() <= 7, "Qwen W4 uses even rows without -8")
    words = x.view("u1")
    result = (words[:, ::2] & 15) | (words[:, 1::2] << 4)
    require(np.array_equal(unpack4(result, x.shape[1]), x), "Q4 round trip")
    return result


def linear_attention(x, w, project):
    # Matrices act independently on every token. Only the history loop advances time.
    qkv = project("linear_attn.in_proj_qkv.weight", x)
    z = project("linear_attn.in_proj_z.weight", x).reshape(-1, 16, 128)
    a = project("linear_attn.in_proj_a.weight", x)+w["linear_attn.dt_bias"]
    beta = sigmoid(project("linear_attn.in_proj_b.weight", x))
    softplus = a.copy()
    mask = a <= F(20)
    softplus[mask] = apply(log1pf, apply(expf, a[mask]))
    decay = apply(expf, -apply(expf, w["linear_attn.A_log"])*softplus)
    padded = np.pad(qkv, ((3, 0), (0, 0)))
    mixed = np.zeros_like(qkv)
    for t, a_t in enumerate(w["linear_attn.conv1d.weight"][:, 0, :].T):
        mixed += a_t*padded[t:t+len(x)]
    q, k, v = np.moveaxis((mixed*sigmoid(mixed)).reshape(-1, 3, 16, 128), 1, 0)
    q, k = unit(q)*(F(1)/np.sqrt(F(128))), unit(k)
    state = np.zeros((16, 128, 128), dtype=F)
    y = np.empty_like(v)
    for p in range(len(x)):
        prior = state*decay[p, :, None, None]
        pred = total(prior*k[p, :, :, None], axis=1)
        change = (v[p]-pred)*beta[p, :, None]
        state = prior+k[p, :, :, None]*change[:, None, :]
        y[p] = total(state*q[p, :, :, None], axis=1)
    gated = rms(y, w["linear_attn.norm.weight"], False)*(z*sigmoid(z))
    heads = gated.reshape(len(x), 2048)
    return heads, project("linear_attn.out_proj.weight", heads)


def full_attention(x, w, project):
    q, gate = np.moveaxis(project("self_attn.q_proj.weight", x).reshape(-1, 8, 2, 256), 2, 0)
    k = project("self_attn.k_proj.weight", x).reshape(-1, 2, 256)
    v = project("self_attn.v_proj.weight", x).reshape(-1, 2, 256)
    q, k = rope(rms(q, w["self_attn.q_norm.weight"])), rope(rms(k, w["self_attn.k_norm.weight"]))
    k, v = np.repeat(k, 4, axis=1), np.repeat(v, 4, axis=1)
    y = np.empty_like(q)
    for p in range(len(x)):
        scores = total(q[p]*k[:p+1])*F(1/16)
        numer = apply(expf, scores-scores.max(axis=0))
        prob = numer/total(numer, axis=0)
        y[p] = total(prob[..., None]*v[:p+1], axis=0)
    heads = (y*sigmoid(gate)).reshape(len(x), 2048)
    return heads, project("self_attn.o_proj.weight", heads)


def inventory(root):
    tables, hashes = [], hashlib.sha256()
    for i, kind in enumerate([*budget.ORDER, "lm_head"]):
        path = root/("head" if i == 24 else f"layer-{i}")
        manifest = read_json((path/"manifest.json").read_bytes())
        image = manifest["image"]
        require(manifest["revision"] == REV and manifest["model_id"] == MODEL and
                manifest["layer_type"] == kind and manifest["layer_index"] == i and
                manifest["positions"] == N and manifest["oracle"]["token_ids"] == TOKENS and
                manifest["byte_order"] == "little" and manifest["oracle"]["source_sha256"] == PINS[WEIGHT][1]
                and image["file"] == ("head.bin" if i == 24 else "layer.bin"), "wrong CPU stack")
        file = path/image["file"]
        require(file_digest(file, image["bytes"]) == image["sha256"], "corrupt CPU layer")
        hashes.update(bytes.fromhex(image["sha256"]))
        tables.append((file, manifest))
    require(hashes.hexdigest() == INVENTORY, "expected the locked F32 CPU fixture")
    return tables


def source(image, doc):
    layer = doc["layer_index"]
    if layer == 24:
        expected = {EMBED: [248320, 1024], "model.norm.weight": [1024], "expected_norm": [N, 1024],
                    "expected_logits": [N, 248320]}
    else:
        base = f"layers.{layer}."
        expected = {k[len(base):]: shape for k, shape in budget.shapes() if k.startswith(base)}
        expected.update({k: [N, size] for k, size in dict(input=1024, hidden_states=1024, expected_heads=2048,
                         expected=1024, expected_residual=1024, expected_post_norm=1024,
                         expected_product=3584, expected_output=1024).items()})
    data = np.memmap(image, mode="r", dtype="u1")
    views, start = {}, 0
    for item in doc["tensors"]:
        name, shape = item["name"], item["shape"]
        require(shape == expected.pop(name, None) and item["dtype"] == "f32" and start == item["offset"]
                and item["bytes"] == 4*math.prod(shape), f"bad source tensor {name}")
        end = start+item["bytes"]
        views[name] = data[start:end].view("<f4").reshape(shape)
        start = end
    require(start == data.size and not expected, "incomplete source")
    return views


def weight_codes(data, precision):
    require(precision in ("w4a8", "w8a8"), "quantized precision required")
    tensors = {}
    for key, x in data.items():
        if key.startswith(("expected", "hidden_states", "input")) and key != "input_layernorm.weight":
            continue
        if x.ndim != 2:
            tensors[key] = x
            continue
        weight = np.empty(x.shape, dtype="i1")
        scales = np.empty(x.shape[0], dtype=F)
        limit = 127 if key == EMBED or precision == "w8a8" else 7
        for a in range(0, x.shape[0], 1024):
            weight[a:a+1024], scales[a:a+1024] = quantize(x[a:a+1024], limit)
        tensors[key], tensors[key+".scale"] = weight, scales
    return tensors


def project(w, key, x, scales):
    matrix = w[key]
    require(matrix.dtype == np.int8 and x.shape[1] == matrix.shape[1] and
            x.shape[1]*127*127 < (1 << 31), "unsafe integer reduction")
    q, s = quantize(x, 127)
    scales[key] = s.tolist()
    result = np.empty((len(x), len(matrix)), dtype=F)
    for a in range(0, len(matrix), 2048):
        blk = matrix[a:a+2048]
        dot = np.matmul(q, blk.T, dtype=np.int32)
        result[:, a:a+len(blk)] = dot.astype(F)*w[key+".scale"][a:a+len(blk)]*s[:, None]
    return result


def layer(x, w, kind):
    scales = {}

    def run(key, arg):
        return project(w, key, arg, scales)

    hidden = rms(x, w["input_layernorm.weight"])
    attn = linear_attention if kind == budget.LINEAR else full_attention
    heads, y = attn(hidden, w, run)
    residual = y+x
    norm = rms(residual, w["post_attention_layernorm.weight"])
    gate = run("mlp.gate_proj.weight", norm)
    product = (gate*sigmoid(gate))*run("mlp.up_proj.weight", norm)
    out = run("mlp.down_proj.weight", product)+residual
    return dict(input=x, hidden_states=hidden, expected_heads=heads, expected=y,
                expected_residual=residual, expected_post_norm=norm,
                expected_product=product, expected_output=out), scales


def emit(root, doc, precision, w, points, scales):
    i = doc["layer_index"]
    out = root/("head" if i == 24 else f"layer-{i}")
    out.mkdir()
    image = out/doc["image"]["file"]
    table, digest = [], hashlib.sha256()
    with image.open("xb") as stream:
        for name, x in {**w, **points}.items():
            if x.dtype == np.int8:
                packed = precision == "w4a8" and name != EMBED
                value = pack4(x) if packed else x
                tag = "i4" if packed else "i8"
            else:
                require(x.dtype == F and np.isfinite(x).all(), f"invalid {name}")
                value, tag = x.astype("<f4", copy=False), "f32"
            raw = memoryview(np.ascontiguousarray(value)).cast("B")
            require(stream.tell() % 32 == 0 and len(raw) % 32 == 0, "packing alignment")
            table.append(dict(name=name, shape=list(x.shape), dtype=tag, offset=stream.tell(), bytes=len(raw)))
            stream.write(raw)
            digest.update(raw)
    oracle = dict(source_sha256=PINS[WEIGHT][1], implementation_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  f32_fixture_sha256=doc["image"]["sha256"], ordered=True, reference="CPU scalar-order F32 plus I32",
                  precision=precision, token_ids=TOKENS, prompt=doc["oracle"]["prompt"],
                  activation_scales=scales, measured_hardware=False, deployed=False)
    if i == 24:
        oracle["greedy"] = points["expected_logits"].argmax(axis=1).tolist()
    record = dict(schema_version="0.1", model_id=MODEL, revision=REV, layer_index=i,
                  layer_type=doc["layer_type"], precision=precision, positions=N, byte_order="little",
                  image=dict(file=image.name, bytes=image.stat().st_size, sha256=digest.hexdigest()),
                  tensors=table, oracle=oracle)
    (out/"manifest.json").write_text(json.dumps(record, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    return sum(t["bytes"] for t in table if t["name"] in w), digest.hexdigest()


def quality(actual, target):
    a, b = actual.astype("f8"), target.astype("f8")
    z = np.linalg.norm(a, axis=-1)*np.linalg.norm(b, axis=-1)
    require((z > 0).all(), "empty reference")
    return dict(max_abs=float(np.abs(a-b).max()), relative_l2=float(np.linalg.norm(a-b)/np.linalg.norm(b)),
                average_cosine=float(((a*b).sum(axis=-1)/z).mean()))


def export(stack, target, precision):
    head_file, head_doc = stack[-1]
    original = source(head_file, head_doc)
    tied = weight_codes(original, precision)
    x = tied[EMBED][TOKENS].astype(F)*tied[EMBED+".scale"][TOKENS, None]
    used, trajectory, inventory = 0, [], hashlib.sha256()
    target.mkdir()
    for file, doc in stack[:-1]:
        inputs = source(file, doc)
        w = weight_codes(inputs, precision)
        points, scales = layer(x, w, doc["layer_type"])
        x = points["expected_output"]
        amount, sha = emit(target, doc, precision, w, points, scales)
        used += amount
        inventory.update(bytes.fromhex(sha))
        trajectory.append(dict(layer=doc["layer_index"], **quality(x, inputs["expected_output"])))
    scales = {}
    normalized = rms(x, tied["model.norm.weight"])
    logits = project(tied, EMBED, normalized, scales)
    points = dict(expected_norm=normalized, expected_logits=logits)
    amount, sha = emit(target, head_doc, precision, tied, points, scales)
    inventory.update(bytes.fromhex(sha))
    used += amount
    require(sum(budget.weights(precision).values()) == used, "weight budget discrepancy")
    ref = original["expected_logits"]
    winners = logits.argmax(axis=1)
    reference = ref.argmax(axis=1)
    report = dict(kind="qwen-quantized-reference", schema_version=1, precision=precision,
                  model_id=MODEL, revision=REV, source_f32=INVENTORY, images_sha256=inventory.hexdigest(),
                  measured_hardware=False, v01_loadable=False, deployable=False, weight_bytes=used,
                  token_ids=TOKENS, residuals=trajectory, logits=quality(logits, ref),
                  greedy=winners.tolist(), f32_greedy=reference.tolist(), matching_top1=int((winners == reference).sum()))
    (target/"quality.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print(precision, used, report["images_sha256"], report["greedy"], report["matching_top1"], report["logits"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--decoder", required=True, type=Path, help="pinned qwen_attention.py --decoder result")
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--precision", required=True, choices=("w8a8", "w4a8"))
    args = p.parse_args()
    require(np.__version__ == "1.26.4" and sys.byteorder == "little", "use the Linux reference environment")
    require(not os.path.lexists(args.output), "new directory required")
    assets = inventory(args.decoder)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        result = Path(tmp)/"result"
        export(assets, result, args.precision)
        result.rename(args.output)
