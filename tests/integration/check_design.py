"""Offline schema guard and optional end-to-end recheck of compact decoder archives."""
import argparse
from collections import Counter
import copy
import csv
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/experiments"))
from design_sweep import (BASE, GROUPS, aggregate, cases, inputs, ledger, require, small, summarize)
from context_limit import coverage, generation


def rejects(fn, *args):
    try:
        fn(*args)
    except (ValueError, KeyError):
        return
    raise AssertionError("accepted corrupted evidence")


def greedy_contracts():
    def evidence(tokens, eos=False):
        inputs = [2, 5]+tokens[:-1]
        steps = [dict(input_id=t, phase="prefill" if i < 2 else "decode", end_ns=i+1)
                 for i, t in enumerate(inputs)]
        return dict(mode="full", past=len(inputs), positions=steps, input_ids=inputs,
                    generated_ids=tokens, replayed_ids=[], stop_reason="eos" if eos else "max_new_tokens",
                    token_times_ns=list(range(2, len(steps)+1)), ttft_ns=2, sim_time_ns=len(steps))

    prompt = [2, 5]
    for tokens in ([0], [6, 0], [7, 8, 0], [7, 8, 9]):
        full = evidence(tokens, tokens[-1] == 0)
        require(generation(full, prompt, 3) == tokens, "greedy stop")
        timing = dict(full, mode="timing", generated_ids=[], replayed_ids=tokens)
        require(generation(timing, prompt, 3, tokens) == tokens, "Timing replay")
        rejects(generation, timing, prompt, 3, tokens+[8])
        rejects(generation, full, prompt, 3, tokens)
    generation(evidence([1]*511), prompt, 511)
    rejects(generation, evidence([1]*512), prompt, 512)
    for ids in ([], [1], [1, 0, 1], [1, 1, 0], [2, -1, 1], [True, 2, 3], [1, 2, 49152], [1]*4):
        rejects(generation, evidence(ids), prompt, 3)
    ok = evidence([7, 8, 9])
    for field, value in (("stop_reason", "eos"), ("past", 5), ("input_ids", [2, 5, 8, 9]),
                         ("replayed_ids", [1]), ("token_times_ns", [1, 2, 3]), ("ttft_ns", 3),
                         ("sim_time_ns", 5)):
        rejects(generation, dict(ok, **{field: value}), prompt, 3)
    for field, value in (("phase", "prefill"), ("input_id", 8), ("end_ns", 1)):
        bad = copy.deepcopy(ok)
        bad["positions"][2][field] = value
        rejects(generation, bad, prompt, 3)
    print("greedy feedback, EOS, emission times, context limit and replay verified")


def contracts():
    greedy_contracts()
    all_rows = list(cases("extended"))
    for scope, expected in (("smoke", 2), ("core", 21), ("extended", 43)):
        chosen = list(cases(scope))
        require(len({c.key for c in chosen}) == len(chosen) == expected and chosen == all_rows[:expected],
                "unstable scopes")
    require(set(c.group for c in all_rows) == set(GROUPS), "design groups")
    require(Counter(c.nodes for c in all_rows if c.group == "scale") == {1: 3, 2: 3, 4: 3, 8: 3},
            "scale coverage")
    require(all_rows[0].key == BASE, "missing lab-4 baseline")
    for case in all_rows:
        require(re.fullmatch(r"[a-z0-9-]{1,48}", case.key) and case.per_node*case.nodes <= case.windows
                and case.windows <= 16 and case.data > 0 and case.ddr > 0, "capacity")
        hw, exp = inputs(case, ROOT/"manifest.json", ROOT)
        require(exp["model"] == "manifest.json" and exp["mode"] == "full" and not exp["forced_ids"]
                and not exp["replay_ids"] and exp["max_new_tokens"] == 4, "trajectory")
        require(hw["mcu"]["boost"] == (case.clock > 520000000), "clock/Boost")
    fake = dict(past=2, positions=[], ledger="digest", frame_replayable=False, batches_file=None,
                status="OK", kv_capacity_bytes=512*46080, kv_write_bytes=2*46080,
                host_ddr_read_bytes=2*196608, batch_count=6, batches_bytes=180, batches_sha256="ef"*32)
    for i in (0, 1):
        fake["positions"].append(dict(position=i, past_after=i+1, first_batch=3*i+1, last_batch=3*i+3,
                                      batch_count=3, batches_bytes=90, batches_sha256="ab"*32))
    coverage(fake, 2)
    for key, value in (("batches_bytes", 179), ("batch_count", 5), ("frame_replayable", True),
                       ("batches_file", "unexpected"), ("kv_capacity_bytes", 32), ("past", 513)):
        rejects(coverage, dict(fake, **{key: value}), 2)
    for field in ("first_batch", "last_batch", "batch_count", "batches_bytes", "past_after", "position"):
        bad = copy.deepcopy(fake)
        bad["positions"][1][field] += 1
        rejects(coverage, bad, 2)
    print("43 design contracts, 3 scopes and digest continuity verified")


def archive(directory):
    doc, _ = small(directory/"design.json")
    selected = list(cases({2: "smoke", 21: "core", 43: "extended"}[len(doc["results"])]))
    verified = []
    for case, item in zip(selected, doc["results"], strict=True):
        require(item["key"] == case.key, "unexpected design name/order")
        run = directory/case.key/"run"
        verified.append(summarize(case, run, item["ledger_sha256"]))
        require(item == small(run.parent/"verified.json")[0], "per-design check mismatch")
        if (run/"batches.jsonl").exists():
            n, sha = ledger(run/"batches.jsonl")
            require(sha == item["ledger_sha256"] and n == verified[-1][1]["batch_count"], "ledger mismatch")
    expected, metrics = aggregate(verified)
    require(expected == doc, "design index mismatch")
    with (directory/"metrics.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row, m in zip(rows, metrics, strict=True):
        require(row == {k: str(v) if v is not None else "" for k, v in m.items()}, "metrics mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        case = selected[0]
        source = directory/case.key/"run"
        for name in ("manifest", "summary", "validation-summary", "reference-check"):
            (Path(tmp)/(name+".json")).write_bytes((source/(name+".json")).read_bytes())
        path = Path(tmp)/"summary.json"
        summary = small(path)[0]
        summary["ddr_wait_ns"] += 1
        path.write_text(json.dumps(summary), encoding="utf-8")
        rejects(summarize, case, Path(tmp), doc["results"][0]["ledger_sha256"])
    print(len(verified), "verified archived designs with bound reference summaries, derived metrics and digests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if args.archive:
        archive(args.archive)
    else:
        contracts()
