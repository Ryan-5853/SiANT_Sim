"""Check reversible channel scaling, model provenance and exact decoder replay of locked variants."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"tools"/d) for d in ("models", "reference", "experiments")]
from channel_convert import convert, factors, transformed
from decoder_suite import COUNTERS
import siant_image as image
from siant_image import BALANCE, DIGESTS, read_json, require
from smollm2_cpu import Image, evaluate, run_metadata


def rejects(fn, *args):
    try:
        fn(*args)
    except (ValueError, ArithmeticError):
        return
    raise AssertionError("invalid input accepted")


def contract(tmp):
    corpus = (ROOT/"configs/models/channel-balance.json").read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(corpus).hexdigest() == image.BALANCE_CORPUS, "calibration corpus changed")
    b = read_json(corpus)
    a = read_json((ROOT/"configs/models/smollm2-corpus.json").read_bytes())
    parts = (a["samples"], b["calibration"], b["selection"], b["holdout"])
    require([len(p) for p in parts] == [8, 24, 12, 24] and len(set(sum(parts, []))) == 68, "overlapping data")
    powers = {f"{i}.{k}": [0]*n for i in range(30) for k, n in
              (("qkv", 576), ("ffn", 576), ("out", 192), ("down", 1536))}
    powers["0.qkv"][0], powers["0.out"][0], powers["0.out"][64] = 2, 1, 3
    powers["0.ffn"][3], powers["0.down"][2] = -1, -3
    p = factors(powers)
    for val in (True, -13, 13, 0.5):
        bad = copy.deepcopy(powers)
        bad["4.ffn"][3] = val
        rejects(factors, bad)
    rejects(factors, dict(powers, **{"0.out": [0]*576}))
    rejects(factors, {k: v for k, v in powers.items() if k != "29.qkv"})

    def scale(key, shape):
        return transformed("model.layers.0."+key+".weight", np.ones(shape, dtype=np.float32), p)

    require(scale("input_layernorm", 576)[0] == .25, "norm compensation")
    require(scale("post_attention_layernorm", 576)[3] == 2, "FFN compensation")
    require(scale("self_attn.k_proj", (192, 576))[1, 0] == 4, "key scaling")
    require(scale("self_attn.v_proj", (192, 576))[0, 0] == 2, "input and value scaling")
    heads = scale("self_attn.o_proj", (3, 576))[0].reshape(9, 64)
    require(heads[:, 0].tolist() == [2]*3+[8]*3+[1]*3, "GQA repetition order")
    require(scale("mlp.up_proj", (1536, 576))[2, 3] == 4 and
            scale("mlp.down_proj", (1, 1536))[0, 2] == 0.125, "SwiGLU compensation")
    rejects(scale, "unknown", 576)
    zero = -np.zeros(576, dtype=np.float32)
    require(np.signbit(transformed("model.layers.0.input_layernorm.weight", zero, p)).all(), "sign loss")
    tiny = np.zeros_like(zero)
    tiny[0] = np.nextafter(np.float32(0), np.float32(1))
    rejects(transformed, "model.layers.0.input_layernorm.weight", tiny, p)
    path = tmp/"manifest.json"
    for fmt, lock in BALANCE.items():
        base = image.manifest(fmt, DIGESTS[fmt])
        doc = image.balanced_manifest(fmt, lock["image_sha256"])
        require(all(doc[k] == base[k] for k in ("storage", "tensors", "tokenizer", "aliases", "source_files")),
                "balanced layout differs")
        rejects(image.manifest, fmt, lock["image_sha256"])
        rejects(image.balanced_manifest, fmt, DIGESTS[fmt])
        path.write_text(image.canonical(doc))
        require(image.load_manifest(path, verify_image=False) == doc, "manifest round trip")
        for label in ("version", "corpus_sha256", "source_f32_sha256", "powers_sha256", "extra"):
            altered = copy.deepcopy(doc)
            altered["channel_balance"][label] = True if label == "version" else "0"*64
            path.write_text(image.canonical(altered))
            rejects(image.load_manifest, path, False)
        path.write_text(image.canonical(dict(doc, converter="siant-bf16-v1")))
        rejects(image.load_manifest, path, False)
        fake = tmp/"powers.json"
        fake.write_text("{}\n")
        bad_dest = tmp/"bad"
        rejects(convert, path, fmt, fake, bad_dest, 1 << 30)
        rejects(convert, path, fmt, fake, bad_dest, image.minimum_bytes(fmt)-1)
        require(not bad_dest.exists(), "invalid conversion published")
    print("channel factors, reversible arithmetic and asset locks OK")


def run_one(args, tmp, fmt, variant):
    source = getattr(args, variant)
    path = source/fmt/"manifest.json"
    model = Image(path)
    if variant == "fitted":
        sha = image.ROW_IMAGE
    else:
        sha = BALANCE[fmt]["image_sha256"] if variant == "balanced" else DIGESTS[fmt]
    require(model.spec["image"]["sha256"] == sha, "image identity")
    exp = read_json((ROOT/f"configs/experiments/p5-smollm2-{fmt}.json").read_bytes())
    exp.update(ledger="digest", schedule="paired", windows_per_node=2, norm_policy="stream",
               hardware=os.path.relpath(ROOT/"configs/hardware/lab-4.json", tmp), model=os.path.relpath(path, tmp))
    stem = fmt+"-"+variant
    config, run = tmp/(stem+".json"), tmp/stem
    config.write_text(json.dumps(exp), encoding="utf-8")
    subprocess.run([args.simulator, "--experiment", config, "--output", run], check=True, timeout=300)
    binding = run_metadata(run, model)
    result = evaluate(model, exp["prompt_ids"], exp["forced_ids"], 0, run/"validation.json", binding)
    require(result["numeric_valid"] and result["elements"] == 147072*7 and not result["differing_binary32"],
            "paired numerical mismatch")
    if variant != "canonical":
        if variant == "balanced":
            evidence, field, expected = "channel_balance", "powers_sha256", image.BALANCE_CONVERTER
        else:
            evidence, field, expected = "row_fit", "steps_sha256", image.ROW_CONVERTER
        require(result[evidence] == model.spec[evidence] and
                result["converter"] == expected, "unbound calibration provenance")
        manifest = run/"manifest.json"
        wrong = read_json(manifest.read_bytes())
        wrong["model"][evidence][field] = "0"*64
        manifest.write_text(image.canonical(wrong))
        rejects(run_metadata, run, model)
    return binding[1], result


def official(args, tmp):
    for fmt, lock in BALANCE.items():
        dest = tmp/fmt
        rebuilt = convert(args.canonical/"f32/manifest.json", fmt, args.balanced/"search"/(fmt+".json"),
                          dest, 1 << 30)
        require(rebuilt["image"]["sha256"] == lock["image_sha256"] and
                (dest/"manifest.json").read_bytes() == (args.balanced/fmt/"manifest.json").read_bytes(),
                "rebuild mismatch")
        a, orig = run_one(args, tmp, fmt, "canonical")
        b, alt = run_one(args, tmp, fmt, "balanced")
        for key in (*COUNTERS, "batches_sha256", "batches_bytes", "input_ids", "kv_valid_range"):
            require(a[key] == b[key], "channel transform changed resource demand at "+key)
        require(orig["validation_sha256"] != alt["validation_sha256"], "no observed numerical change")
        print(fmt, "rebuilt; paired ordered comparison and traffic match", alt["elements"], b["batch_count"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--canonical", type=Path)
    parser.add_argument("--balanced", type=Path)
    parser.add_argument("--simulator", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        contract(tmp)
        if any(vars(args).values()):
            require(all(vars(args).values()), "provide both image roots and simulator")
            official(args, tmp)
