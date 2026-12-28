#!/usr/bin/env python3
"""Recompute the four SmolLM2 reports and the common two-thread comparison.

Standard library only. Uses the full reports, search tables and manifests, not
weights. Only a model replay can prove the origin of the compact per-token data.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quality_audit_assets as lock
from quality_audit_assets import need, ROOT, PROMPT, VOCAB

SPLITS = {"samples": (8, 74), "holdout": (24, 284)}
PARTITIONS = dict(SPLITS, calibration=(24, 306), selection=(12, 129))
TEACHERS = ("teacher2", "teacher4")
STUDENTS = tuple(lock.IMAGES)
ROW_PAIR = ("w4", "row4")
RUNTIME = dict(torch="2.8.0+cpu", transformers="4.52.4", numpy="1.26.4", tokenizers="0.21.4",
               interop_threads=1, attention="eager", intra_op_threads=2, legacy_intra_op=lock.THREADS)


def integer(x, limit):
    need(type(x) is int and 0 <= x < limit, "invalid integer")
    return x


def number(x, low, high):
    need(type(x) is float and math.isfinite(x) and low <= x <= high, "invalid real number")
    return x


def digest(value):
    need(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "invalid digest")
    return value


def array_sum(values):
    """NumPy 1.26 contiguous float64 sum for a short vector (the pinned sentences)."""
    n = len(values)
    need(0 < n < 128, "invalid prediction count")
    if n < 8:
        total = 0.0
        start = 0
    else:
        lanes = values[:8]
        start = n - n%8
        for i in range(8, start):
            lanes[i%8] += values[i]
        a, b, c, d, e, f, g, h = lanes
        total = ((a+b)+(c+d))+((e+f)+(g+h))
    for i in range(start, n):
        total += values[i]
    return total


def check_ids(groups):
    need(groups.keys() == PARTITIONS.keys(), "wrong partition names")
    seen = set()
    for name, (sentences, predictions) in PARTITIONS.items():
        rows = groups[name]
        need(len(rows) == sentences and sum(len(x)-1 for x in rows) == predictions, "split size")
        for row in rows:
            need(2 <= len(row) <= 128 and tuple(row) not in seen, "reused sentence")
            for token in row:
                integer(token, VOCAB)
            seen.add(tuple(row))
    need(groups["samples"][0] == PROMPT+[7042, 30], "prompt or BOS changed")


def check_sentence(row, ids):
    scores = row["scores"]
    n = len(ids)-1
    need(scores.keys() == set(TEACHERS+STUDENTS), "missing logit stream")
    observed = {}
    for key, score in scores.items():
        digest(score["logits_sha256"])
        steps = score["steps"]
        need(len(steps) == n and [x["label"] for x in steps] == ids[1:], "shifted next-token targets")
        for step in steps:
            trace = digest(step["logits_sha256"])
            integer(step["label"], VOCAB)
            facts = (integer(step["top1"], VOCAB), number(step["nll"], 0, math.inf))
            need(observed.setdefault((trace, step["label"]), facts) == facts, "same score digest, different statistics")
        need(score["nll_sum"] == array_sum([x["nll"] for x in steps]), "sentence NLL")
        if key in TEACHERS:
            continue
        expected = TEACHERS if key in ROW_PAIR else ("teacher2",)
        need({s for s in score if s.startswith("teacher")} == set(expected), "teacher association")
        for t in expected:
            comparison = score[t]
            maximum = number(comparison["max_abs_error"], 0, math.inf)
            number(comparison["abs_sum"], maximum, maximum*n*VOCAB)
            cos = comparison["cosine"]
            need(len(cos) == n and comparison["cosine_sum"] == array_sum(
                [number(v, -1, 1) for v in cos]), "sentence cosine")
    # A different row digest must be accompanied by at least one differing token.
    a, b = scores["teacher2"], scores["teacher4"]
    changed = sum(x["logits_sha256"] != y["logits_sha256"] for x, y in zip(a["steps"], b["steps"], strict=True))
    count = integer(row["teacher_unequal"], n*VOCAB+1)
    need(changed <= count <= changed*VOCAB and
         (a["logits_sha256"] != b["logits_sha256"]) == bool(count), "teacher score identity")
    max_abs = number(row["teacher_max_abs"], 0, math.inf)
    need(bool(count) or max_abs == 0, "teacher difference")


def aggregate(rows, student, teacher):
    """Weight losses by the number of next-token predictions, not sentence count."""
    total = equal = 0
    orig = loss = absolute = cosine = peak = 0.0
    parts = []
    for row in rows:
        scores = row["scores"]
        baseline, candidate = scores[teacher], scores[student]
        stats = candidate[teacher]
        count = len(baseline["steps"])
        hit = sum(a["top1"] == b["top1"] for a, b in zip(baseline["steps"], candidate["steps"], strict=True))
        total += count
        equal += hit
        orig += baseline["nll_sum"]
        loss += candidate["nll_sum"]
        absolute += stats["abs_sum"]
        cosine += stats["cosine_sum"]
        peak = max(peak, stats["max_abs_error"])
        parts.append(dict(predictions=count, top1_equal=hit, max_abs_error=stats["max_abs_error"]))
    ref, ppl = math.exp(orig/total), math.exp(loss/total)
    return dict(reference="transformers-eager-f32", predictions=total, top1_equal=equal,
                top1_agreement=equal/total, mean_cosine=cosine/total, max_abs_error=peak,
                mean_abs_error=absolute/(total*VOCAB), reference_perplexity=ref,
                perplexity=ppl, perplexity_delta=ppl-ref, rows=parts)


def compare_stats(new, old, context):
    need(new.keys() == old.keys(), "incomplete metric set")
    for key, value in new.items():
        need(lock.canonical(value) == lock.canonical(old[key]), "historical metric mismatch "+context+"/"+key)


def selection(results):
    # Test only the observed directions on these frozen inputs. W4 balancing
    # trades off top1 and PPL in different directions on the two splits.
    need(results.keys() == SPLITS.keys(), "unpaired quality splits")
    signs = {}
    for name, baseline in (("channel8", "w8"), ("row4", "w4"), ("channel4", "w4")):
        signs[name] = {}
        for split, candidates in results.items():
            a, b = candidates[baseline], candidates[name]
            signs[name][split] = dict(ppl_change=b["perplexity"]-a["perplexity"],
                                      equal_change=b["top1_equal"]-a["top1_equal"])
            if name != "channel4":
                need(b["perplexity"] < a["perplexity"] and b["top1_equal"] > a["top1_equal"],
                     "reported paired gain not reproduced")
            else:
                need((b["perplexity"] < a["perplexity"] and b["top1_equal"] < a["top1_equal"])
                     if split == "samples" else
                     (b["perplexity"] > a["perplexity"] and b["top1_equal"] > a["top1_equal"]),
                     "mixed W4 channel outcome not reproduced")
    return signs


def channel_shape(table):
    widths = {"down": 1536, "ffn": 576, "out": 192, "qkv": 576}
    expected = {f"{i}.{key}": n for i in range(30) for key, n in widths.items()}
    powers = table["powers"]
    need(powers.keys() == expected.keys(), "missing channel group")
    for key, n in expected.items():
        disabled = table["alphas"][key.split(".")[1]] is None
        need(len(powers[key]) == n and all(type(x) is int and -12 <= x <= 12 and
             (not disabled or x == 0) for x in powers[key]), "channel exponents")


def check_files(models, report):
    corpora = [json.loads(lock.locked(ROOT/"configs/models"/k, v)) for k, v in lock.CORPORA.items()]
    need(all(d["automatic_bos"] is False for d in corpora), "automatic BOS changed")
    for name, subdir in lock.IMAGES.items():
        manifest = json.loads(lock.locked(models/subdir/"manifest.json", lock.MANIFESTS[name], 8 << 20))
        need(manifest["image"]["sha256"] == lock.WEIGHTS[name] and manifest["revision"] == lock.REVISION and
             {k: v["sha256"] for k, v in manifest["source_files"].items()} == report["source_files"],
             "model identity")
    tables = {p: lock.locked(models/p, sha) for p, sha in lock.TABLES.items()}
    channel = json.loads(tables[lock.CHANNEL+"/search/search.json"])
    row = json.loads(tables[lock.ROW+"/search/search.json"])
    for record in (channel, row):
        need(record["revision"] == lock.REVISION and record["measured_hardware"] is False and
             record["corpus_sha256"] == lock.CORPORA["channel-balance.json"], "wrong calibration source")
    for fmt, name, count in (("w8a8", "channel8", 49), ("w4a8", "channel4", 48)):
        key = lock.CHANNEL+"/search/"+fmt+".json"
        table, frozen = json.loads(tables[key]), channel["results"][fmt]
        channel_shape(table)
        best = min(frozen["trials"], key=lambda r: r["kl"])
        proof = report["weight_checks"][name]
        need(len(frozen["trials"]) == count and best["predictions"] == 129 and
             frozen["proxy"] == {k: v for k, v in best.items() if k != "alphas"} and
             best["alphas"] == table["alphas"] == proof["alphas"] == frozen["selected"] and
             lock.TABLES[key] == proof["powers_sha256"] == frozen["balance_sha256"] and
             table["precision"] == fmt and table["corpus_sha256"] == channel["corpus_sha256"] and
             frozen["unquantized_equal"] is proof["unquantized_binary32_equal"] is True,
             "wrong channel selection")
    steps = lock.ROW+"/search/steps.f32"
    need(row["best"] == min(row["trials"], key=lambda t: t["kl"]) and len(row["trials"]) == 17 and
         row["best"]["table_sha256"] == lock.TABLES[steps] == report["weight_checks"]["row4"]["steps_sha256"]
         and row["rows"] == len(tables[steps])//4 == 155520 and row["selection_positions"] == 129 and
         row["calibration_positions"] == 306 and
         all(math.isfinite(x) and x > 0 for x, in struct.iter_unpack("<f", tables[steps])), "row search")
    return corpora


def compare_history(data, old, primary, row_replay, corpora):
    original = old["canonical"]
    need(data["source_check"] == original["source_check"] and original["source_check"]["numeric_valid"] is False
         and (original["source_check"]["atol"], original["source_check"]["rtol"]) == (1e-4, 1e-3)
         and original["source_check"]["elements"] == 1029504 and original["greedy_matches_source"] is True,
         "changed native control")
    need(original["input_sequences"] == data["token_ids"]["samples"] and
         original["corpus_sha256"] == lock.CORPORA["smollm2-corpus.json"] and
         original["prompt_ids"] == PROMPT and original["forced_ids"] == [7042, 30] and
         original["automatic_bos"] is False and original["max_new_tokens"] == 4, "canonical tokenization")
    need(all(v["measured_hardware"] is False and v["revision"] == lock.REVISION for v in old.values()),
         "historical scope")
    for name, precision in (("f32", "f32"), ("w8", "w8a8"), ("w4", "w4a8")):
        entry = original["results"][precision]
        need(entry["image_sha256"] == lock.WEIGHTS[name] and
             entry["weights"] == data["weight_checks"][name] and entry["greedy"] == data["greedy"][name],
             "canonical weight or greedy identity")
        compare_stats(primary["samples"][name], entry["quality"], name)
    for name, baseline, label in (("channel8", "w8", "balanced"), ("channel4", "w4", "balanced"),
                                  ("row4", "w4", "fitted")):
        record = old[name]
        need(record["baseline_sha256"] == lock.WEIGHTS[baseline] and
             record["alternative_sha256"] == lock.WEIGHTS[name] and record["proof"] == data["weight_checks"][name]
             and record["greedy"]["baseline"]["ids"] == data["greedy"][baseline]
             and record["greedy"][label]["ids"] == data["greedy"][name], "paired weights or greedy history")
        replay = row_replay if name == "row4" else primary
        for corpus, split, filename, part in zip(corpora, SPLITS, lock.CORPORA, record["splits"], strict=True):
            need(part["split"] == split and part["sentences"] == SPLITS[split][0] and
                 part["corpus"] == corpus["id"] and part["sha256"] == lock.CORPORA[filename] and
                 part["token_ids"] == data["token_ids"][split], "same-prefix split identity")
            compare_stats(replay[split][baseline], part["baseline"], name+"/"+split+"/baseline")
            compare_stats(replay[split][name], part[label], name+"/"+split+"/"+label)


def concise(rows):
    return {group: {method: {k: v for k, v in record.items() if k not in ("rows", "reference")}
                    for method, record in methods.items()} for group, methods in rows.items()}


def verify(data, old, corpora):
    need(data["schema"] == "siant-quality-replay-v1" and data["revision"] == lock.REVISION and
         data["measured_hardware"] is False and data["numeric_valid"] is False, "incorrect quality scope")
    need(data["runtime"] == RUNTIME, "different runtime or teacher")
    need(data["weight_sha256"] == lock.WEIGHTS and data["manifest_sha256"] == lock.MANIFESTS and
         data["old_sha256"] == lock.REPORTS and data["table_sha256"] == lock.TABLES and
         data["corpus_sha256"] == lock.CORPORA and data["sources"] == lock.sources(), "changed identity")
    check_ids(data["token_ids"])
    need(data["observations"].keys() == SPLITS.keys(), "unexpected scored split")
    primary, row_replay, teachers = {}, {}, {}
    for name in SPLITS:
        rows = data["observations"][name]
        need(len(rows) == SPLITS[name][0], "missing sentence")
        for row, tokens in zip(rows, data["token_ids"][name], strict=True):
            check_sentence(row, tokens)
        primary[name] = {k: aggregate(rows, k, "teacher2") for k in STUDENTS}
        row_replay[name] = {k: aggregate(rows, k, "teacher4") for k in ROW_PAIR}
        teachers[name] = dict(
            different_scores=sum(x["teacher_unequal"] for x in rows),
            max_abs_error=max(x["teacher_max_abs"] for x in rows),
            different_top1=sum(a["top1"] != b["top1"] for r in rows
                               for a, b in zip(r["scores"]["teacher2"]["steps"],
                                               r["scores"]["teacher4"]["steps"], strict=True)),
            compared=VOCAB*SPLITS[name][1])
    compare_history(data, old, primary, row_replay, corpora)
    changes = selection(primary)
    for image, baseline in (("channel8", "w8"), ("channel4", "w4"), ("row4", "w4")):
        for split, rows in data["observations"].items():
            differences = [r["scores"][image]["nll_sum"]-r["scores"][baseline]["nll_sum"] for r in rows]
            changes[image][split].update(sentences_lower_nll=sum(v < 0 for v in differences),
                                          sentences_higher_nll=sum(v > 0 for v in differences))
    return dict(archive_valid=True, numeric_valid=False, measured_hardware=False,
                historical_metric_sets=15, teacher_differences=teachers, paired_changes=changes,
                common_two_threads=concise(primary), historical_four_threads=concise(row_replay))


def mutations(data, old, corpora):
    # Exercise semantic checks on altered copies, after the digest gate.
    trials = [
        ("numeric_valid", True, "incorrect quality scope"),
        ("runtime/legacy_intra_op/row4", 2, "different runtime or teacher"),
        ("table_sha256", {}, "changed identity"),
        ("weight_sha256/w8", lock.WEIGHTS["channel8"], "changed identity"),
        ("token_ids/selection", data["token_ids"]["samples"], "split size"),
        ("token_ids/holdout", data["token_ids"]["calibration"], "split size"),
        ("observations/samples/0/scores/teacher2/steps/0/label", 0, "shifted next-token targets"),
        ("observations/samples/0/scores/channel8/steps/0/nll", 99.0, "sentence NLL"),
        ("observations/samples/0/scores/f32/teacher2/cosine_sum", -2., "sentence cosine"),
        ("observations/holdout/0/scores/row4/teacher4", None, "teacher association"),
        ("observations/holdout/0/scores/w8", data["observations"]["holdout"][0]["scores"]["channel8"],
         "historical metric mismatch"),
        ("source_check/numeric_valid", True, "changed native control"),
        ("old/canonical/results/w8a8/quality/perplexity", 1.0, "historical metric mismatch"),
        ("old/channel4/splits/0/balanced/top1_equal", 26, "historical metric mismatch"),
        ("old/row4/splits/1/baseline/reference_perplexity",
         old["channel4"]["splits"][1]["baseline"]["reference_perplexity"], "historical metric mismatch"),
    ]
    material = lock.canonical(dict(data, old=old))
    for path, value, reason in trials:
        trial = json.loads(material)
        target = trial
        *parts, key = path.split("/")
        for part in parts:
            target = target[int(part)] if isinstance(target, list) else target[part]
        if value is None:
            del target[key]
        else:
            need(target[key] != value, "trial has no effect")
            target[key] = value
        history = trial.pop("old")
        try:
            verify(trial, history, corpora)
        except ValueError as err:
            need(str(err).startswith(reason), "wrong rejection for "+path+" ("+str(err)+")")
        else:
            raise ValueError("accepted mutation "+path)
    return len(trials)


def main():
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--check", required=True, type=Path)
    cli.add_argument("--sha256", required=True)
    cli.add_argument("--models", required=True, type=Path)
    cli.add_argument("--summary", type=Path, help="optional new file with the compared metrics")
    args = cli.parse_args()
    raw = lock.locked(args.check, args.sha256, 4 << 20)
    report = json.loads(raw)
    need(lock.canonical(report)+b"\n" == raw, "noncanonical or duplicate keys")
    old = lock.old_reports(args.models)
    corpora = check_files(args.models, report)
    summary = verify(report, old, corpora)
    summary["mutations_rejected"] = mutations(report, old, corpora)
    summary["report_sha256"] = args.sha256
    if args.summary:
        with args.summary.open("xb") as fp:
            fp.write(lock.canonical(summary)+b"\n")
    print(json.dumps({k: v for k, v in summary.items() if not isinstance(v, dict)}))
    for name, split in summary["common_two_threads"].items():
        print(name, {k: (round(v["perplexity"], 6), v["top1_equal"]) for k, v in split.items()})


if __name__ == "__main__":
    main()
