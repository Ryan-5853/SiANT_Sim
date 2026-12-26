#!/usr/bin/env python3
"""Check forced, greedy and Timing runs of locked SmolLM2 images (three precisions by default)."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/models"))
from siant_image import REVISION, WEIGHTS, canonical, load_manifest, read_json, require

COUNTERS = ["past", "batch_count", "macs", "gemv_calls", "sim_time_ns", "ttft_ns",
            "tokens_per_second", "request_frames", "response_frames", "command_bytes",
            "control_bytes", "host_ddr_read_bytes", "ddr_read_bytes", "ddr_write_bytes",
            "data_read_bytes", "data_write_bytes", "kv_read_bytes", "kv_write_bytes",
            "ddr_busy_ns", "ddr_wait_ns", "cpu_busy_ns", "dma_busy_ns", "ddr_allocated_bytes"]


def ledger(path):
    digest = hashlib.sha256()
    n = 0
    with path.open("rb") as stream:
        while block := stream.read(4 << 20):
            n += block.count(b"\n")
            digest.update(block)
    return n, digest.hexdigest()


def check_pair(full, timing):
    require(full["generated_ids"] == timing["replayed_ids"] and not timing["generated_ids"],
            "replay trajectory")
    require(full["input_ids"] == timing["input_ids"] and full["ledger_sha256"] == timing["ledger_sha256"],
            "replay input or frame mismatch")
    for key in COUNTERS:
        require(full[key] == timing[key], f"Timing mismatch: {key}")


def invoke(args, base, precision, mode, replay):
    key = precision+"-"+mode
    work = args.output/key
    work.mkdir()
    model = args.images/precision/"manifest.json"
    source = load_manifest(model, verify_image=False)
    ex = dict(base, id="smollm2-"+key, precision=precision,
              model=os.path.relpath(model, work), hardware=os.path.relpath(args.hardware, work),
              replay_ids=replay, mode="timing" if mode == "replay" else "full")
    if mode != "forced":
        ex.update(forced_ids=[], max_new_tokens=4)
    exp = work/"experiment.json"
    exp.write_text(json.dumps(ex, indent=2)+"\n", encoding="utf-8")
    run = work/"run"
    subprocess.run([args.simulator, "--experiment", exp, "--output", run],
                   check=True, timeout=1800)
    summary = read_json((run/"summary.json").read_bytes())
    manifest = read_json((run/"manifest.json").read_bytes())
    require(manifest["model"]["revision"] == REVISION and summary["precision"] == precision and
            summary["mode"] == ex["mode"] and summary["status"] == "OK", f"{key}: run identity")
    require(manifest["model"]["converter"] == source["converter"] and
            manifest["model"]["image"] == source["image"], "execution not bound to the supplied image")
    require(summary["node_count"] == 4 and summary["past"] == len(summary["input_ids"]), "session")
    require(summary["kv_write_bytes"] == summary["past"]*46080, "KV accounting")
    require(summary["host_ddr_read_bytes"] == summary["past"]*196608, "logit read")
    count, sha = ledger(run/"batches.jsonl")
    require(count == summary["batch_count"] > 0, "ledger count")
    row = {k: summary[k] for k in COUNTERS}
    row.update(key=key, precision=precision, mode=mode, image_bytes=WEIGHTS[precision],
               build=manifest["build"], ledger_sha256=sha, numeric_checked=False, numeric_valid=None,
               converter=source["converter"], image_sha256=source["image"]["sha256"],
               input_ids=summary["input_ids"], generated_ids=summary["generated_ids"],
               replayed_ids=summary["replayed_ids"], stop_reason=summary["stop_reason"])
    if mode == "replay":
        require(not summary["executed_numeric"] and summary["numeric_valid"] is None, "Timing metadata")
    else:
        subprocess.run([sys.executable, "-B", ROOT/"tools/reference/smollm2_cpu.py",
                        "--model", model, "--run", run], check=True, timeout=900)
        check = read_json((run/"reference-check.json").read_bytes())
        require(check["numeric_valid"] and check["elements"] == 147072*summary["past"],
                "reference coverage")
        row.update(numeric_checked=True, numeric_valid=True, max_abs_error=check["max_abs_error"],
                   differing_binary32=check["differing_binary32"], elements=check["elements"])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--hardware", type=Path, default=ROOT/"configs/hardware/lab-4.json")
    parser.add_argument("--output", type=Path, required=True, help="new directory; reserve 4 GiB for ledgers")
    parser.add_argument("--precisions", nargs="+", choices=tuple(WEIGHTS), default=("w8a8", "f32", "w4a8"))
    args = parser.parse_args()
    require(len(set(args.precisions)) == len(args.precisions), "repeated precision")
    args.simulator = args.simulator.resolve()
    args.output.mkdir(parents=True)
    rows = []
    for precision in args.precisions:
        base = read_json((ROOT/f"configs/experiments/p5-smollm2-{precision}.json").read_bytes())
        require(base["prompt_ids"] == [504, 3575, 282, 4649, 314] and base["forced_ids"] == [7042, 30],
                "unexpected token fixture")
        forced = invoke(args, base, precision, "forced", [])
        greedy = invoke(args, base, precision, "greedy", [])
        timing = invoke(args, base, precision, "replay", greedy["generated_ids"])
        check_pair(greedy, timing)
        rows.extend((forced, greedy, timing))
        print(f"{precision} generation and replay share {greedy['batch_count']} identical batches", flush=True)
    require(len({canonical(r["build"]) for r in rows}) == 1, "inconsistent builds")
    suite = dict(schema_version=1, revision=REVISION, measured_hardware=False, replay_identical=True,
                 independently_checked=sum(r.get("elements", 0) for r in rows), results=rows)
    (args.output/"suite.json").write_text(canonical(suite)+"\n", encoding="utf-8")
    with (args.output/"metrics.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, ["precision", "mode", "image_bytes", "converter", "image_sha256",
                                         *COUNTERS, "numeric_checked",
                                         "numeric_valid", "elements", "differing_binary32", "max_abs_error"],
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
