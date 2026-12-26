#!/usr/bin/env python3
"""Audit 1..512 forced Qwen text positions, exact capacity, and the two adjacent rejections."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/models"))
import qwen_budget as budget
from qwen_attention import TOKENS
from siant_image import read_json, require


def invoke(argv, folder, failure=None):
    action = [*argv, "--output", folder]
    run = subprocess.run(action, capture_output=True, text=True, timeout=14400)
    if failure:
        error = read_json((folder/"result.json").read_bytes())
        require(run.returncode == 2 and failure in run.stderr and error["status"] == "CONFIG" and
                failure in error["error"] and error["numeric_checked"] is False and
                not (folder/"logits.bin").exists() and not (folder/"logits.partial").exists(),
                f"expected failure {failure}: {run.stdout[-300:]} {run.stderr[-300:]}")
        return dict(exit_code=run.returncode, message=run.stderr.strip())
    require(run.returncode == 0, f"execution failed {run.returncode}: {run.stdout[-300:]} {run.stderr[-300:]}")
    return read_json((folder/"result.json").read_bytes())


def validate(row, ref, tokens, allocation, precision):
    n = len(tokens)
    require(row["status"] == ref["status"] == "OK" and row["projection"] == "group" and
            row["precision"] == ref["precision"] == precision and row["input_ids"] == tokens and
            row["prompt_ids"] == tokens and row["generated_ids"] == ref["generated_ids"] == [] and
            row["positions"] == row["commits"] == row["attempts"] == row["context"] == ref["positions"] == n,
            "missing Qwen input or state commits")
    require(row["measured_hardware"] is ref["measured_hardware"] is False and row["sim_time_ns"] is None and
            row["v01_loadable"] is ref["v01_loadable"] is False and row["execution"] == "bounded",
            "unexpected hardware or ISA claim")
    require(row["ddr_allocated_bytes"] == allocation["modeled_bytes"] and
            row["weight_bytes"] == allocation["weight_bytes"] and row["kv_capacity_bytes"] == n*24576 and
            0 < row["axi_reserved_bytes"] <= budget.AXI and 0 < row["dtcm_reserved_bytes"] <= budget.DTCM and
            row["recurrent_and_history_capacity_bytes"] == 40402944, "budget does not match live objects")
    device = row["device"]
    require(0 < device["requests"] == device["replies"] and device["ddr_bytes"] == allocation["modeled_bytes"] and
            device["load_bytes"] == row["ddr_read_bytes"] and device["store_bytes"] == row["ddr_write_bytes"],
            "inconsistent device accounting")
    require(ref["reference"] == "ordered-binary32-cpu" and ref["elements"] == 248320*n and
            ref["logits_sha256"] == row["logits_sha256"] and ref["top1"] == row["top1"] and
            len(row["top1"]) == n and ref["mismatches"] == 0 and ref["first_mismatch"] is None,
            "ordered logits mismatch")


def scan(args):
    output = args.output.absolute()
    n = args.positions
    require(1 <= n <= 512, "positions must be in 1..512")
    allocation = budget.plan(n)["variants"][args.precision]
    capacity = allocation["modeled_bytes"]
    stream = (TOKENS*((n+len(TOKENS))//len(TOKENS)))[:n+1]
    tokens = stream[:n]
    output.mkdir(parents=True)
    common = [args.generator.resolve(), "--stack", args.stack.resolve(), "--context", str(n),
              "--max-new-tokens", "0", "--projection", "group", "--save-logits"]

    def command(ids, limit):
        return [*common, "--prompt-ids", ",".join(map(str, ids)), "--ddr-bytes", str(limit)]

    length = invoke(command(stream, capacity), output/"overflow", "prompt and feedback exceed context")
    space = invoke(command(tokens[:1], capacity-1), output/"short", "pool capacity exceeded by scratch.logits")
    print("rejected", n+1, "positions and", capacity-1, "DDR bytes", flush=True)
    run = output/"run"
    row = invoke(command(tokens, capacity), run)
    print("committed", row["commits"], "positions", row["logits_sha256"], flush=True)
    reference = subprocess.run([sys.executable, "-B", ROOT/"tests/simulator/qwen_greedy_reference.py",
                                "--run", run, "--decoder", args.decoder.resolve()],
                               timeout=14400, stdout=subprocess.PIPE)
    (output/"reference.json").write_bytes(reference.stdout)
    require(reference.returncode == 0, "independent Qwen reference failed")
    ref = read_json(reference.stdout)
    validate(row, ref, tokens, allocation, args.precision)
    hashes = {str(path.relative_to(output)): hashlib.sha256(path.read_bytes()).hexdigest()
              for path in (run/"manifest.json", run/"result.json", run/"layout.json", output/"reference.json")}
    doc = dict(schema_version=1, kind="qwen-forced-capacity", precision=args.precision,
               model_id=budget.MODEL, revision=budget.REV, measured_hardware=False, v01_loadable=False,
               deployable=False, numeric_valid=True, positions=n, repeated_token_ids=TOKENS,
               checked_logits=ref["elements"], differing_binary32=0, logits_sha256=ref["logits_sha256"],
               overflow=length, one_byte_short=space, hashes=hashes, requests=row["device"]["requests"],
               **{k: row[k] for k in ("ddr_allocated_bytes", "ddr_read_bytes", "ddr_write_bytes",
                                        "dtcm_reserved_bytes", "axi_reserved_bytes")})
    (output/"context-report.json").write_text(json.dumps(doc, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print(json.dumps(doc))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for arg in ("generator", "stack", "decoder", "output"):
        p.add_argument("--"+arg, type=Path, required=True)
    p.add_argument("--precision", choices=("w8a8", "w4a8"), required=True)
    p.add_argument("--positions", type=int, default=512)
    scan(p.parse_args())
