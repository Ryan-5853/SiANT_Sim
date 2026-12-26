"""Validate optional Qwen text fixtures and budget without importing a model framework."""
import argparse
import array
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/models"))
import qwen_budget as q
from qwen_attention import MODULE_DIGEST, TOKENS
from siant_image import checked_open, file_digest, read_json, require


def rejects(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError(f"accepted invalid {fn.__name__}")


def budgets():
    require(len(dict(q.shapes())) == 320 and len(q.ORDER) == 24, "wrong inventory")
    r = q.plan(512)
    require(r["text_parameters"] == 752393024 and r["state_bytes"] == {
        "recurrent": 36 << 20, "history": 2654208, "kv": 12 << 20, "rotary": 131072}, "decoder state")
    for fmt, want in zip(q.OPTIONS, [3009572096, 756481536, 507674112]):
        v = r["variants"][fmt]
        size = v["modeled_bytes"]
        require(v["weight_bytes"] == want and v["fits_modeled_objects"] is (fmt != "f32")
                and size == want+54251648, "bad image budget")
        require(q.plan(512, 8, size)["variants"][fmt]["free_bytes"] == 0 and
                not q.plan(512, 8, size-1)["variants"][fmt]["fits_modeled_objects"], "capacity boundary")
        require(size-q.plan(1)["variants"][fmt]["modeled_bytes"] == 511*(24576+256), "growth")
    for width in (8, 16, 32, 64, 128):
        t = q.state_tile(width)
        require(t["slab_bytes"]*t["stripes_per_token"] == 18 << 20 and
                t["axi_live_bytes"] == 1024*width <= q.AXI and
                t["dtcm_vector_bytes"] <= q.DTCM and t["slab_bytes"] <= q.WINDOW, "tile budget")
    for value in (-1, 0, 4, 12, 24, 96, 129, 256, True):
        rejects(q.state_tile, value)
    for value in (-1, 0, True, 513, 1.5):
        rejects(q.plan, value)
    rejects(q.weights, "bf16")
    rejects(q.plan, 1, 32, 0)
    rejects(q.inspect_header, {}, {}, 0)
    require(not r["deployable"] and not r["v01_loadable"], "experimental asset flags")


def raw(stream, offset, count):
    stream.seek(offset)
    data = stream.read(count)
    require(len(data) == count, "short tensor")
    return data


def verify_file(folder, index):
    head = index == 24
    name = "head.bin" if head else "layer.bin"
    kind = "lm_head" if head else q.ORDER[index]
    doc = read_json((folder/"manifest.json").read_bytes())
    image, oracle = doc["image"], doc["oracle"]
    require(doc["schema_version"] == "0.1" and doc["positions"] == len(TOKENS)
            and doc["revision"] == q.REV and doc["model_id"] == q.MODEL and doc["layer_index"] == index
            and doc["layer_type"] == kind and doc["byte_order"] == "little", "bad layer identity")
    require(oracle["token_ids"] == TOKENS and oracle["source_sha256"] == q.PINS[q.WEIGHT][1]
            and oracle["implementation_sha256"] == MODULE_DIGEST and not oracle["measured_hardware"]
            and not oracle["deployed"], "oracle provenance")
    if head:
        fields = {"expected_norm": 1024, "expected_logits": 248320}
        expected = {"model.embed_tokens.weight": [248320, 1024], "model.norm.weight": [1024]}
    else:
        fields = dict(input=1024, hidden_states=1024, expected_heads=2048, expected=1024,
                      expected_residual=1024, expected_post_norm=1024, expected_product=3584, expected_output=1024)
        prefix = f"layers.{index}."
        expected = {key[len(prefix):]: shape for key, shape in q.shapes() if key.startswith(prefix)}
    expected.update({k: [len(TOKENS), width] for k, width in fields.items()})
    require(set(oracle["cache_delta"]) == set(fields) and
            all(r["outside_tolerance"] == 0 and math.isfinite(r["max_abs_error"])
                for r in oracle["cache_delta"].values()), "cached/full disagreement")
    offsets, cursor = {}, 0
    for item in doc["tensors"]:
        key = item["name"]
        shape = expected.pop(key, None)
        require(shape == item["shape"] and item["dtype"] == "f32" and item["offset"] == cursor
                and item["bytes"] == 4*math.prod(shape), f"wrong tensor {key}")
        offsets[key] = (cursor, item["bytes"])
        cursor += item["bytes"]
    path = folder/name
    require(not expected and image["bytes"] == cursor and image["file"] == name and
            file_digest(path, cursor) == image["sha256"], "wrong image")
    with checked_open(path, size=cursor) as stream:
        if not head:
            return raw(stream, *offsets["input"]), raw(stream, *offsets["expected_output"])
        start, _ = offsets["model.embed_tokens.weight"]
        initial = b"".join(raw(stream, start+token*4096, 4096) for token in TOKENS)
        logits = array.array("f")
        logits.frombytes(raw(stream, *offsets["expected_logits"]))
        if sys.byteorder != "little":
            logits.byteswap()
        require(all(math.isfinite(v) for v in logits), "non-finite output")
        winners = [max(range(248320), key=lambda j: logits[i*248320+j]) for i in range(len(TOKENS))]
        require(winners == oracle["greedy"] == oracle["greedy_cached"] ==
                [220, 11, 440, 506, 1788, 14034, 13, 561], "language head mismatch")
        return None, initial


def validate_decoder(root):
    _, source = verify_file(root/"head", 24)
    for layer in range(24):
        actual, post = verify_file(root/f"layer-{layer}", layer)
        require(actual == source, f"broken layer input {layer}")
        source = post
    print("Tied embedding, all 24 layer boundaries, weight layouts, checksums and 8 top-1 choices verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--decoder", type=Path)
    args = parser.parse_args()
    budgets()
    if args.source:
        inventory = q.audit(args.source)
        require(inventory["tensor_counts"] == dict(text=320, excluded_vision=153, excluded_mtp=15)
                and inventory["source_bytes"]["text"] == 1504791232, "source census")
        print(json.dumps(inventory))
    if args.decoder:
        validate_decoder(args.decoder)
