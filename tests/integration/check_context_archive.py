"""Recheck frozen 512-position Full, Timing and NumPy runs. No model inference here."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"tools/experiments"), str(ROOT/"tools/reference")]
from context_limit import COUNTERS, coverage, generation
from siant_image import CONTEXT, REVISION, SOURCES, read_json, require
from smollm2_greedy import IMAGES, LIMIT, PROMPT, compact, compare, describe

# The same fixed corpus cycle is used for every image. Hash compact JSON integer IDs only.
FORCED = "b8c3b13adfa3ebe6636393e288a201b0e267e30b2cae6d25813f2fa8dbda2ca5"
CORPUS = ROOT/"configs/models/smollm2-corpus.json"
HARDWARE = ROOT/"configs/hardware/lab-4.json"
MODES = {"mode", "executed_numeric", "wall_time_ns", "generated_ids", "replayed_ids"}


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 << 20):
            value.update(chunk)
    return value.hexdigest()


def read(path):
    require(path.stat().st_size <= 4 << 20, f"oversized summary {path}")
    return read_json(path.read_bytes())


def trajectory(full, timing):
    def common(values):
        return {k: v for k, v in values.items() if k not in MODES}
    require(common(full) == common(timing), "Full and Timing differ")
    for mode, run in (("full", full), ("timing", timing)):
        require(run["mode"] == mode and run["executed_numeric"] is (mode == "full")
                and run["numeric_valid"] is None and run["numeric_checked"] is False,
                f"incorrect numeric provenance {mode}")


def samples(points, inputs, generated):
    require(len(points) == len(inputs) and (not generated or len(inputs) == len(PROMPT)+len(generated)-1),
            "missing reference positions")
    for pos, point in enumerate(points):
        require(point["position"] == pos and point["input_id"] == inputs[pos] and
                point["numeric_valid"] is True and point["first_mismatch"] is None and
                point["differing_binary32"] == 0 and point["elements"] == 147072,
                f"invalid reference position {pos}")
        if generated and pos >= len(PROMPT)-1:
            require(point["reference_greedy"]["id"] == point["greedy"]["id"] ==
                    generated[pos-len(PROMPT)+1], f"wrong greedy output at {pos}")


def prediction(score, n):
    ids = score["top1"]
    require(len(ids) == n and all(type(t) is int and 0 <= t < 49152 for t in ids),
            "invalid teacher top-1")
    require(len(bytes.fromhex(score["logits_sha256"])) == 32 and 0 <= score["min_gap_index"] < n
            and 0 <= score["exact_ties"] <= n and math.isfinite(score["min_gap"]) and
            score["min_gap"] >= 0 and (score["min_gap"] == 0) == (score["exact_ties"] > 0),
            "invalid teacher margins")
    return ids


def teacher(path, runs):
    doc = read(path)
    require(doc["kind"] == "smollm2-greedy-teacher" and doc["revision"] == REVISION and
            doc["weights_sha256"] == SOURCES["model.safetensors"][1] and
            doc["corpus_sha256"] == digest(CORPUS) and doc["prompt_ids"] == PROMPT and
            doc["measured_hardware"] is False and doc["use_cache"] is True and
            doc["automatic_bos"] is doc["do_sample"] is False and doc["repetition_penalty"] == 1
            and doc["no_repeat_ngram_size"] == doc["eos_id"] == 0 and doc["max_new_tokens"] == LIMIT
            and doc["attention"] == "eager" and doc["dtype"] == "float32", "teacher settings")
    native = doc["native"]
    free = native["generated_ids"]
    require(all(native[k] == v for k, v in describe(free).items()) and
            prediction(native["cached"], len(free)) == free, "native choices")
    uncached = prediction(native["uncached"], len(free))
    require(native["cache_top1_matches"] == sum(a == b for a, b in zip(free, uncached, strict=True)),
            "cache comparison")
    require(set(doc["runs"]) == set(IMAGES), "incomplete teacher paths")
    for key, row in doc["runs"].items():
        tokens, proof = compact(runs, key, digest(CORPUS))
        guesses = prediction(row["teacher"], len(tokens))
        require(row == dict(**proof, **compare(tokens, free, guesses), teacher=row["teacher"]),
                f"invalid conditional comparison {key}")
        if tokens == free:
            require(row["teacher"] == native["uncached"], f"same prefix, different teacher {key}")
    print("HF F32 choices matching cached generation", native["cache_top1_matches"], "of", len(free))
    print("HF and ordered F32 common prefix", doc["runs"]["canonical-f32"]["common_prefix"])


def contract(folder, greedy, spec, inputs, tokens):
    expected = dict(spec, mode="timing", replay_ids=tokens)
    require(read(folder/"timing.json") == expected, "Timing input or replay IDs changed")
    if greedy:
        require(spec["forced_ids"] == [] and spec["max_new_tokens"] == LIMIT and inputs == PROMPT+tokens[:-1],
                "feedback history")
        negative = dict(spec, max_new_tokens=LIMIT+1)
    else:
        forced = spec["forced_ids"]
        raw = json.dumps(forced, separators=(",", ":")).encode()
        require(hashlib.sha256(raw).hexdigest() == FORCED and spec["max_new_tokens"] == 0 and
                inputs == PROMPT+forced and not tokens, "forced archive changed")
        negative = dict(spec, forced_ids=forced+[1])
    bad = read(folder/"overflow/result.json")
    require(read(folder/"overflow.json") == negative and bad["status"] == "CONFIG" and
            "exceeds context 512" in bad["error"] and not (folder/"overflow/batches.jsonl").exists(),
            "expected overflow rejection before any batches")


def one(folder, greedy):
    key = folder.name
    context = read(folder/"context-report.json")
    check = read(folder/"full/reference-check.json")
    spec = read(folder/"full.json")
    real = read(folder/"full/summary.json")
    timing = read(folder/"timing/summary.json")
    trajectory(real, timing)
    ids = real["generated_ids"]
    inputs = real["input_ids"]
    n = len(inputs)
    contract(folder, greedy, spec, inputs, ids)
    require(spec["mode"] == "full" and spec["ledger"] == "digest" and spec["context"] == CONTEXT and
            spec["sampling"] == "greedy" and spec["schedule"] == "pipeline" and
            spec["norm_policy"] == "resident" and spec["kv_block"] == 128 and spec["windows_per_node"] == 2
            and spec["eos_id"] == 0 and spec["prompt_ids"] == PROMPT and spec["replay_ids"] == [],
            "experiment drift")
    manifest = read(folder/"full/manifest.json")
    require(manifest["mode"] == "full" and manifest["experiment"] == spec
            and manifest["hardware"] == read(HARDWARE) and
            manifest["model"]["image"]["sha256"] == IMAGES[key] and
            read(folder/"timing/manifest.json") == dict(manifest, mode="timing",
                                                        experiment=read(folder/"timing.json")),
            "manifest drift")
    for mode, run in (("full", real), ("timing", timing)):
        require(0 < n <= CONTEXT and run["kv_valid_range"] == [0, n] and
                read(folder/mode/"result.json") == run, "result or valid range")
        coverage(run, n)
        if greedy:
            generation(run, PROMPT, LIMIT, None if mode == "full" else ids)
        else:
            require(run["stop_reason"] == "prefix_complete" and not run["generated_ids"]
                    and not run["replayed_ids"] and n == CONTEXT, "forced prefix")
    for obj in (check, context):
        require(obj["numeric_valid"] is True and obj["measured_hardware"] is False and
                obj["revision"] == REVISION and obj["image_sha256"] == IMAGES[key] and
                obj["precision"] == spec["precision"] == real["precision"] == key.split("-")[1] and
                obj["elements"] == 147072*n and obj["differing_binary32"] == 0 and
                obj["prompt_ids"] == PROMPT, "wrong numerical result or model")
    require(check["id"] == spec["id"] == real["id"] and
            check["reference"] == "siant-numpy-ordered-binary32-v1" and check["numeric_checked"] is True
            and check["input_ids"] == inputs and check["generated_ids"] == ids and
            check["forced_ids"] == spec["forced_ids"] and check["max_new_tokens"] == spec["max_new_tokens"]
            and check["first_mismatch"] is None and check["max_abs_error"] == 0, "wrong reference")
    samples(check["positions"], inputs, ids)
    for k in (*COUNTERS, "batches_bytes", "batches_sha256", "kv_valid_range"):
        require(context[k] == real[k], f"stored metric drift {k}")
    require(context["corpus_sha256"] == digest(CORPUS) and context["status"] == "OK" and
            context["timing_identical"] is True and context["frame_replayable"] is False and
            context["overflow_position_rejected"] == CONTEXT+1 and
            context["validation_sha256"] == check["validation_sha256"], "context or input identity")
    for filename in ("manifest", "summary", "validation-summary", "validation"):
        field = filename.replace("-", "_")+"_sha256"
        require(check[field] == digest(folder/"full"/(filename+".json")), f"invalid digest {filename}")
    return context


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--forced", type=Path, required=True)
    parser.add_argument("--greedy", type=Path, required=True)
    parser.add_argument("--teacher", type=Path, required=True)
    args = parser.parse_args()
    teacher(args.teacher, args.greedy)
    for name, source in (("forced", args.forced), ("greedy", args.greedy)):
        total = 0
        for key in IMAGES:
            try:
                context = one(source/key, name == "greedy")
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"{name}/{key}: {exc}") from exc
            total += context["elements"]
        print(name, len(IMAGES), "archives,", total, "binary32 results bound to raw validation files")


if __name__ == "__main__":
    main()
