#!/usr/bin/env python3
"""Verify frozen selection and reduction statistics. No weight loading or inference."""
from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import combined_w4_plan as plan
from combined_w4_plan import canonical, lock, need
import check_quality_audit as audit
from check_quality_restore import REPORT

SELECTION = "8c527ea3dca630cc1b29dbc13eb496de4dbec2bb3d32023a14033f4e7a074f98"
QUALITY = "50ab45aabd9d54fae6ac5ce7a268c3eebf165eae443dac88316ded6c025a45de"


def raw_json(path, expected):
    raw = lock.locked(path, expected, 4 << 20)
    result = json.loads(raw)
    need(canonical(result) + b"\n" == raw, "duplicate keys or noncanonical JSON")
    return result


def verify_images(records, table):
    need(records.keys() == plan.GROUPS.keys(), "incomplete image set")
    images, scales = set(), set()
    for name, groups in plan.GROUPS.items():
        record = records[name]
        weights = audit.digest(record["weight_sha256"])
        steps = audit.digest(record["scales_sha256"])
        powers = {k: v if k.split(".")[1] in groups else [0]*len(v) for k, v in table.items()}
        need(record["powers_sha256"] == sha256(canonical(powers)).hexdigest() and
             record["groups"] == groups, "masked powers")
        need(record["weight_bytes"] == 82354944 and record["fitted_rows"] == 155520 and
             record["original_f32_equal"] is True and
             record["source"] == dict(matched=True, values=134515008, scales=204672), "packed image proof")
        if name == "row":
            need(weights == lock.WEIGHTS["row4"] and steps == lock.TABLES[plan.STEPS] and
                 record["loader"] == "frozen row4", "baseline scale or weight mismatch")
        else:
            need(weights not in lock.WEIGHTS.values() and
                 record["loader"] == "wrong image revision or conversion rule", "candidate admission")
        images.add(weights)
        scales.add(steps)
    need(len(images) == len(scales) == 4, "duplicated image or row scale table")


def reduce_split(result, ids, names, previous=None):
    # Recompute every aggregate from scalar records in a second implementation.
    keys = [plan.TEACHER] + list(names)
    rows = result["rows"]
    need(len(rows) == len(ids) and all(set(row) == set(keys) for row in rows), "unexpected rows")
    summary = {}
    for name in keys:
        losses, divergences, equal = [], [], 0
        for i, (row, sequence) in enumerate(zip(rows, ids, strict=True)):
            record, reference = row[name], row[plan.TEACHER]
            audit.digest(record["logits_sha256"])
            steps = record["steps"]
            need(len(steps) == len(sequence)-1 and [s["label"] for s in steps] == sequence[1:], "target alignment")
            for j, step in enumerate(steps):
                audit.digest(step["logits_sha256"])
                audit.integer(step["label"], lock.VOCAB)
                equal += audit.integer(step["top1"], lock.VOCAB) == reference["steps"][j]["top1"]
                losses.append(audit.number(step["nll"], 0, math.inf))
                if name != plan.TEACHER:
                    divergences.append(audit.number(step["kl"], 0, math.inf))
                else:
                    need("kl" not in step, "teacher divergence")
            need(record["nll_sum"] == audit.array_sum([s["nll"] for s in steps]), "sentence NLL")
            if previous is not None and name in (plan.TEACHER, "row"):
                original = previous[i]["scores"]["row4" if name == "row" else name]
                need(record["logits_sha256"] == original["logits_sha256"] and
                     [{k: v for k, v in s.items() if k != "kl"} for s in steps] == original["steps"],
                     "changed teacher or baseline logits")
        size = len(losses)
        summary[name] = dict(predictions=size, perplexity=math.exp(math.fsum(losses)/size),
                             mean_kl=math.fsum(divergences)/size, top1_equal=equal)
    need(canonical(summary) == canonical(result["summary"]), "score reduction")
    return summary


def verify(chosen, quality, baseline, powers):
    need(chosen["schema"] == "combined-w4-selection-v1" and
         canonical(chosen["plan"]) == canonical(plan.PLAN) and chosen["sources"] == plan.sources(),
         "changed plan or source")
    need(quality["schema"] == "combined-w4-report-v1" and quality["measured_hardware"] is False and
         set(quality["splits"]) == {"samples", "holdout"}, "changed reporting scope")
    ids = chosen["token_ids"]
    audit.check_ids(ids)
    need(ids == baseline["token_ids"] and chosen["overlap"] == plan.overlap(ids) and
         chosen["overlap"]["equal_inputs"] == 0, "changed data split")
    verify_images(chosen["proofs"], powers)
    scores = reduce_split(chosen["selection"], ids["selection"], plan.GROUPS)
    winner = min(plan.PLAN["tie_order"], key=lambda k: scores[k]["mean_kl"])
    names = list(dict.fromkeys(["row", "both", winner]))
    need(chosen["selected"] == winner and chosen["evaluation"] == names, "selection or reporting order")
    splits = {k: reduce_split(quality["splits"][k], ids[k], names, baseline["observations"][k])
              for k in ("samples", "holdout")}
    need(quality["selection_sha256"] == sha256(canonical(chosen) + b"\n").hexdigest(), "selection linkage")
    return dict(selection=scores, winner=winner, results=splits, measured_hardware=False)


def mutation_tests(chosen, quality, baseline, powers):
    hold = "splits/holdout/rows/0/"
    cases = [
        (0, "plan/criterion", "minimum holdout PPL", "changed plan or source"),
        (0, "overlap/equal_inputs", 1, "changed data split"),
        (0, "proofs/both/powers_sha256", "0"*64, "masked powers"),
        (0, "proofs/row/scales_sha256", "0"*64, "baseline scale or weight mismatch"),
        (0, "proofs/qkv/loader", "accepted", "candidate admission"),
        (0, "selection/summary/row/predictions", 128, "score reduction"),
        (0, "selected", "both" if chosen["selected"] != "both" else "row", "selection or reporting order"),
        (1, "selection_sha256", "0"*64, "selection linkage"),
        (1, hold + "row/logits_sha256", "0"*64, "changed teacher or baseline logits"),
        (1, hold + "teacher2/steps/0/logits_sha256", "0"*64, "changed teacher or baseline logits"),
        (1, hold + "both/steps/0/kl", 10000., "score reduction"),
        (1, "splits/samples/summary/both/perplexity", 0., "score reduction"),
    ]
    for index, path, value, message in cases:
        pair = [chosen, quality]
        pair[index] = target = deepcopy(pair[index])
        parts = path.split("/")
        for k in parts[:-1]:
            target = target[int(k) if isinstance(target, list) else k]
        target[parts[-1]] = value
        try:
            verify(*pair, baseline, powers)
        except ValueError as error:
            need(str(error) == message, f"unexpected failure on {path}: {error}")
        else:
            raise ValueError("accepted changed evidence: " + path)
    return len(cases)


def verify_admission(report, chosen, baseline, row):
    audit.digest(report["simulator"])
    audit.digest(report["engine"])
    need(report["models"].keys() == plan.GROUPS.keys(), "missing native probe")
    for name, status in report["models"].items():
        evidence = chosen["proofs"][name]
        need(status["weight"] == evidence["weight_sha256"], "native weight identity")
        if name == "row":
            step = baseline["observations"]["samples"][0]["scores"]["row4"]["steps"][0]
            need(status["code"] == 0 and status["message"] == "" and status["input_ids"] == [504] and
                 status["generated_ids"] == [step["top1"]] and status["logits_sha256"] == step["logits_sha256"]
                 and status["manifest"] == lock.MANIFESTS["row4"], "native baseline")
            continue
        spec = {k: v for k, v in row.items() if k not in ("image", "converter", "quantization", "row_fit")}
        spec["image"] = dict(file="weights.bin", bytes=82354944, sha256=status["weight"])
        spec["converter"] = "research-combined-w4-v1"
        spec["quantization"] = "research-symmetric-w4-v1"
        spec["combined_fit"] = {k: v for k, v in evidence.items() if k not in ("source", "loader")}
        need(status["manifest"] == sha256(canonical(spec)+b"\n").hexdigest() and status["code"] == 2 and
             status["message"] == "model: wrong image revision or conversion rule", "native candidate rejection")


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path, help="frozen SIANT_QUALITY_REPORT")
    parser.add_argument("--check", required=True, type=Path, help="combined W4 report directory")
    parser.add_argument("--admission", type=Path, help="also check the archived native probe from joint-5")
    args = parser.parse_args()
    baseline = raw_json(args.baseline, REPORT.sha256)
    audit.check_files(args.models, baseline)
    need(baseline["numeric_valid"] is False and baseline["sources"] == lock.sources(), "baseline identity")
    powers = raw_json(args.models / plan.POWERS, lock.TABLES[plan.POWERS])["powers"]
    chosen = raw_json(args.check / "selection.json", SELECTION)
    quality = raw_json(args.check / "quality.json", QUALITY)
    result = verify(chosen, quality, baseline, powers)
    result["mutations_rejected"] = mutation_tests(chosen, quality, baseline, powers)
    if args.admission is not None:
        status = json.loads(lock.locked(args.admission,
                            "ae3c9d8aed94ce6be6d3e1ae8f72be51bc66953c17de9a893c8ee2c42d3c010e"))
        row = raw_json(args.models / lock.IMAGES["row4"] / "manifest.json", lock.MANIFESTS["row4"])
        verify_admission(status, chosen, baseline, row)
        result["native_probe_verified"] = True
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
