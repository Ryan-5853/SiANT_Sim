"""Exercise the scalar oracle and independently check every exported code against pinned safetensors."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/reference"))
import qwen_quant as q
from qwen_attention import PREFIX, WEIGHT, verify
from siant_image import file_digest, read_json, require


def reject(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("invalid case accepted")


def basic():
    F = np.float32
    for k in (7, 127):
        data = np.array([[-k, -2.5, -.5, .5, 1.5, k], [0]*6], dtype=F)
        codes, scales = q.quantize(data, k)
        require(codes.tolist() == [[-k, -2, 0, 0, 2, k], [0]*6] and scales.tolist() == [1, 1], "tie handling")
        if k == 7:
            require(q.pack4(codes).tolist() == [[233, 0, 114], [0, 0, 0]], "low nibble first")
    reject(q.pack4, np.array([[-8, 7]], dtype=np.int8))
    reject(q.pack4, np.zeros((1, 3), dtype=np.int8))
    reject(q.quantize, np.array([[np.nan]], dtype=F), 7)
    reject(q.quantize, np.zeros((1, 1)), 7)
    reject(q.quantize, np.zeros((1, 1), dtype=F), 8)
    x = np.zeros((2, 256), dtype=F)
    x[:, 0] = 1
    y = q.rope(x[:, None, :])[:, 0]
    require(np.array_equal(x[0], y[0]) and y[1, 32] == F(q.sinf(1))
            and np.array_equal(x[:, 64:], y[:, 64:]), "partial rotation")
    # A single KV with zero QK scores has mass 1, then equal weights at position 1.
    # Two KV heads feed four query heads each, with output gates of 0.5.
    def stub(name, a):
        if name.endswith("o_proj.weight"):
            return a[:, :1024].copy()
        if name.endswith("v_proj.weight"):
            return np.array([[2]*256+[6]*256, [4]*256+[10]*256], dtype=F)
        return np.zeros((2, 4096 if "q_proj" in name else 512), dtype=F)
    zeros = np.zeros(256, F)
    heads, _ = q.full_attention(np.zeros((2, 1024), F),
                                {"self_attn.q_norm.weight": zeros, "self_attn.k_norm.weight": zeros}, stub)
    require(heads[:, ::256].tolist() == [[1.]*4+[3.]*4, [1.5]*4+[4.]*4], "GQA/gate")
    scales = {}
    y = q.project({"w": np.array([[-7, 7], [2, 4]], dtype=np.int8), "w.scale": np.array([.5, 2], F)},
                  "w", np.array([[-127, 0], [0, 127]], F), scales)
    require(y.tolist() == [[444.5, -508], [444.5, 1016]] and scales["w"] == [1, 1], "GEMV scaling")
    print("W4 and W8, partial RoPE, gated GQA and signed GEMV checks passed")


def check_matrix(src, raw, record, scales):
    import torch
    rows, cols = record["shape"]
    limit = 127 if record["dtype"] == "i8" else 7
    scale_vec = np.frombuffer(scales, dtype="<f4")
    require(len(scale_vec) == rows, "scale count")
    stride = cols if limit == 127 else cols//2
    for first in range(0, rows, 1024):
        weight = src[first:first+1024].float()
        scale = torch.amax(torch.abs(weight), dim=1)/limit
        scale[scale == 0] = 1
        require(np.array_equal(scale.numpy(), scale_vec[first:first+len(weight)]), "weight scales")
        values = torch.round(weight/scale[:, None]).clamp(-limit, limit).to(torch.int8)
        if limit == 7:
            values = torch.bitwise_or(values[:, ::2] & 15, values[:, 1::2] << 4)
        expect = values.contiguous().numpy().tobytes()
        require(raw[first*stride:first*stride+len(expect)].tobytes() == expect, "weight code mismatch")


def audit(root, src, fmt):
    import torch
    from safetensors import safe_open
    torch.set_num_threads(2)
    quality = read_json((root/"quality.json").read_bytes())
    require(quality["precision"] == fmt and not quality["measured_hardware"]
            and not quality["v01_loadable"], "wrong evidence")
    seen, values, scales, amount, previous = set(), 0, 0, 0, None
    digests, initial = hashlib.sha256(), None
    with safe_open(src/WEIGHT, framework="pt", device="cpu") as original:
        for i in range(25):
            folder = root/(f"layer-{i}" if i < 24 else "head")
            doc = read_json((folder/"manifest.json").read_bytes())
            require(doc["precision"] == fmt and doc["oracle"]["token_ids"] == q.TOKENS
                    and doc["revision"] == q.REV and doc["layer_index"] == i, "wrong source")
            image = folder/("head.bin" if i == 24 else "layer.bin")
            sha = file_digest(image, doc["image"]["bytes"])
            require(sha == doc["image"]["sha256"], "image checksum")
            digests.update(bytes.fromhex(sha))
            data = np.memmap(image, mode="r", dtype="u1")
            table, cursor = {}, 0
            for t in doc["tensors"]:
                start, length, name = t["offset"], t["bytes"], t["name"]
                require(start == cursor and length > 0 and length % 32 == 0 and name not in table, "bad layout")
                cursor += length
                table[name] = (t, data[start:cursor])
            require(cursor == len(data), "payload size")
            for name, (entry, raw) in table.items():
                if name in ("input", "hidden_states") or name.startswith("expected") or name.endswith(".scale"):
                    continue
                key = PREFIX+(f"layers.{i}."+name if i < 24 else name.removeprefix("model."))
                require(key.startswith(PREFIX) and key not in seen, "duplicate tensor")
                seen.add(key)
                w = original.get_tensor(key)
                require(entry["shape"] == list(w.shape), "tensor shape")
                values += w.numel()
                amount += len(raw)
                if w.ndim == 2:
                    scale_desc, scale_raw = table[name+".scale"]
                    require(scale_desc["dtype"] == "f32" and scale_desc["shape"] == [len(w)]
                            and entry["dtype"] == ("i8" if name == q.EMBED or fmt == "w8a8" else "i4"),
                            "weight type")
                    check_matrix(w, raw, entry, scale_raw)
                    scales += len(w)
                    amount += len(scale_raw)
                else:
                    require(entry["dtype"] == "f32" and raw.tobytes() == w.float().numpy().tobytes(), "gain or conv")
            if i < 24:
                if i == 0:
                    initial = table["input"][1].tobytes()
                else:
                    require(previous == table["input"][1].tobytes(), "layer boundary")
                previous = table["expected_output"][1].tobytes()
            else:
                embed = table[q.EMBED][1].view("i1").reshape(-1, 1024)
                step = table[q.EMBED+".scale"][1].view("<f4")
                require((embed[q.TOKENS].astype("f4")*step[q.TOKENS, None]).tobytes() == initial,
                        "not the tied embedding")
                out = table["expected_logits"][1].view("<f4").reshape(q.N, 248320)
                require(np.isfinite(out).all() and out.argmax(axis=1).tolist() == quality["greedy"], "logits")
        require(seen == {key for key in original.keys() if key.startswith(PREFIX)}, "missing text tensor")
    require(amount == sum(q.budget.weights(fmt).values()) == quality["weight_bytes"] and
            values == 752393024 and scales == 648256 and digests.hexdigest() == quality["images_sha256"],
            "global budget or identity")
    print(json.dumps(dict(precision=fmt, weight_bytes=amount, values=values, scales=scales,
                          sha256=digests.hexdigest(), tensors=len(seen), hardware_verified=False)))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path)
    p.add_argument("--images", type=Path, help="parent of qwen-decoder-{w8a8,w4a8}-v1")
    args = p.parse_args()
    basic()
    if args.source or args.images:
        require(args.images and args.source, "use both paths")
        verify(args.source)
        for precision in ("w8a8", "w4a8"):
            audit(args.images/f"qwen-decoder-{precision}-v1", args.source, precision)
