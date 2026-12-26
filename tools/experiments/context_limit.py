#!/usr/bin/env python3
"""Check the entire decoder context using a deterministic forced token sequence and a Timing replay."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from decoder_suite import COUNTERS, ROOT, REVISION, canonical, read_json, require
from siant_image import CONTEXT, load_manifest


def trajectory(model, length):
    from tokenizers import Tokenizer, __version__
    require(__version__ == "0.21.4" and 6 <= length <= CONTEXT, "tokenizer or length")
    tokenizer = Tokenizer.from_file(str(model.parent/"tokenizer.json"))
    raw = (ROOT/"configs/models/smollm2-corpus.json").read_bytes()
    corpus = read_json(raw)
    text = "\n".join(corpus["samples"])+"\n"
    ids = tokenizer.encode(text, add_special_tokens=False).ids
    prompt = corpus["prompt_ids"]
    require(prompt == ids[:5] and tokenizer.decode(ids, skip_special_tokens=False) == text,
            "corpus tokenization")
    # Repeat the short token cycle solely to exercise positions, masking and capacity.
    return prompt, (ids*((length+len(ids)-1)//len(ids)))[len(prompt):length], hashlib.sha256(raw).hexdigest()


def coverage(summary, length):
    require(summary["past"] == length == len(summary["positions"]) and
            summary["ledger"] == "digest" and not summary["frame_replayable"] and
            summary["batches_file"] is None and summary["status"] == "OK", "decoder context")
    require(summary["kv_capacity_bytes"] == CONTEXT*46080 and summary["kv_write_bytes"] == length*46080
            and summary["host_ddr_read_bytes"] == 196608*length, "KV writes or logits")
    n = size = 0
    for i, step in enumerate(summary["positions"]):
        require(step["position"] == i and step["past_after"] == i+1 and step["first_batch"] == n+1
                and step["batch_count"] > 0 and step["batches_bytes"] > 0 and
                len(bytes.fromhex(step["batches_sha256"])) == 32, "invalid per-position evidence")
        n += step["batch_count"]
        size += step["batches_bytes"]
        require(step["last_batch"] == n, "position boundary mismatch")
    require(n == summary["batch_count"] and size == summary["batches_bytes"] and
            len(bytes.fromhex(summary["batches_sha256"])) == 32, "incomplete coverage")


def run(args):
    out = args.output
    manifest = args.images/args.precision/"manifest.json"
    model = load_manifest(manifest)
    require(model["precision"] == args.precision, "unexpected precision")
    prompt, forced, corpus_sha = trajectory(manifest, args.positions)
    ex = read_json((ROOT/f"configs/experiments/p5-smollm2-{args.precision}.json").read_bytes())
    ex.update(id=f"context-{args.precision}-{args.positions}", hardware=os.path.relpath(
        ROOT/"configs/hardware/lab-4.json", out), model=os.path.relpath(manifest, out),
        prompt_ids=prompt, forced_ids=forced, ledger="digest", schedule="pipeline",
        windows_per_node=2, norm_policy="resident", kv_block=128, max_new_tokens=0)
    out.mkdir(parents=True)
    # One extra forced input must be rejected before the simulated device advances.
    bad = dict(ex, forced_ids=forced+[1]*(CONTEXT-args.positions+1))
    path = out/"overflow.json"
    path.write_text(canonical(bad)+"\n", encoding="utf-8")
    negative = subprocess.run([args.simulator, "--experiment", path, "--output", out/"overflow"],
                              timeout=90, text=True, capture_output=True)
    message = negative.stdout+negative.stderr
    require(negative.returncode != 0 and "exceeds context" in message and
            not (out/"overflow/batches.jsonl").exists(), f"expected 513-position rejection: {message}")
    (out/"overflow.log").write_text(message, encoding="utf-8")
    results = {}
    for mode in ("full", "timing"):
        spec = out/(mode+".json")
        spec.write_text(canonical(dict(ex, mode=mode))+"\n", encoding="utf-8")
        subprocess.run([args.simulator, "--experiment", spec, "--output", out/mode], check=True, timeout=10800)
        s = read_json((out/mode/"summary.json").read_bytes())
        require(s["mode"] == mode and s["executed_numeric"] is (mode == "full") and
                s["input_ids"] == prompt+forced and s["numeric_valid"] is None, "mode or input mismatch")
        coverage(s, args.positions)
        results[mode] = s
        print(mode, s["batch_count"], s["batches_sha256"], "logical bytes", s["batches_bytes"], flush=True)
        if mode == "full":
            subprocess.run([sys.executable, "-B", ROOT/"tools/reference/smollm2_cpu.py",
                            "--run", out/mode, "--model", manifest], check=True, timeout=7200)
            check = read_json((out/mode/"reference-check.json").read_bytes())
            require(check["elements"] == args.positions*147072 and check["numeric_valid"] and
                    check["differing_binary32"] == 0, "whole context numerical mismatch")
    a, b = results["full"], results["timing"]
    for key in [*COUNTERS, "batches_sha256", "batches_bytes", "positions", "nodes", "norm_read_bytes",
                "norm_reused_bytes", "kv_valid_range", "input_ids"]:
        require(a[key] == b[key], f"Timing mismatch: {key}")
    report = dict(schema_version=1, revision=REVISION, image_sha256=model["image"]["sha256"],
                  corpus_sha256=corpus_sha, precision=args.precision, prompt_ids=prompt,
                  status="OK", numeric_valid=True, elements=check["elements"], differing_binary32=0,
                  measured_hardware=False, overflow_position_rejected=513, timing_identical=True,
                  validation_sha256=check["validation_sha256"], frame_replayable=False,
                  **{k: a[k] for k in [*COUNTERS, "batches_bytes", "batches_sha256", "kv_valid_range"]})
    (out/"context-report.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print("full and timing trajectories match,", check["elements"], "binary32 values checked")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--precision", choices=("w8a8", "w4a8", "f32"), default="w8a8")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--positions", type=int, default=CONTEXT, help="6 to 512 positions")
    run(parser.parse_args())
