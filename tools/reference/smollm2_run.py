#!/usr/bin/env python3
"""Validate a numeric SmolLM2 run, including generation after a forced prefix.

Only the run protocol is implemented here. The frozen CPU oracle supplies the
model, token steps, ordered binary32 rules, checkpoints and tolerance decisions.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smollm2_cpu as cpu
from siant_image import CONFIG, CONTEXT, REVISION, canonical, checked_open, read_json, require

ORACLE = "e6f61459d6810e1dc14c7f661f90659e0e21ee8074942874662174bb14ea79e9"
NAME = "siant-smollm2-run-v1"
STEP = ("position", "input_id", "past_after", "phase", "start_ns", "end_ns", "host_start_ns", "failed_batch")


def check_oracle():
    path = Path(cpu.__file__).resolve()
    require(path == Path(__file__).resolve().with_name("smollm2_cpu.py") and
            sha256(path.read_bytes()).hexdigest() == ORACLE, "unexpected ordered CPU reference")


def token(value):
    return type(value) is int and 0 <= value < CONFIG["vocab_size"]


def trajectory(exp, run):
    """Check supplied history independently of any computed score vectors."""
    prompt, forced, eos = exp["prompt_ids"], exp["forced_ids"], exp["eos_id"]
    generated, limit = run["generated_ids"], exp["max_new_tokens"]
    require(token(eos) and type(limit) is int and 0 <= limit <= CONTEXT and
            all(type(xs) is list and all(map(token, xs)) for xs in
                (prompt, forced, generated, run["input_ids"])) and prompt, "invalid ID list, EOS or count")
    prefix = prompt + forced
    require(len(prefix)+max(0, limit-1) <= CONTEXT, "context exhausted")
    require((0 < len(generated) <= limit if limit else not generated) and eos not in generated[:-1],
            "generation exceeds limit or continues after EOS")
    if not limit:
        reason = "prefix_complete"
    elif generated[-1] == eos:
        reason = "eos"
    else:
        require(len(generated) == limit, "stopped before the requested limit")
        reason = "max_new_tokens"
    require(run["stop_reason"] == reason, "wrong stop reason")
    inputs = prefix + generated[:-1]
    require(run["input_ids"] == inputs and type(run["past"]) is int and run["past"] == len(inputs)
            and run["kv_valid_range"] == [0, len(inputs)], "feedback history or KV range")
    first = len(prefix)-1 if limit else None
    phases = ["prefill"]*len(prompt)+["forced"]*len(forced)+["decode"]*(len(inputs)-len(prefix))
    rows = run["positions"]
    require(len(rows) == len(inputs), "position count")
    for i, row in enumerate(rows):
        require((row["position"], row["phase"], row["input_id"], row["past_after"]) ==
                (i, phases[i], inputs[i], i+1) and row["failed_batch"] is None, "wrong position or phase")
    times = [r["end_ns"] for r in rows[first:]] if limit else []
    require(run["token_times_ns"] == times and run["ttft_ns"] == (times[0] if times else None)
            and run["sim_time_ns"] == rows[-1]["end_ns"], "sampling time alignment")
    return first


def bind_model(asset, spec):
    for key in ("revision", "model_id", "image", "tokenizer", "source_files", "aliases",
                "converter", "quantization", "kv_dtype", "context", "precision", "channel_balance", "row_fit"):
        require((key in asset) == (key in spec) and canonical(asset.get(key)) == canonical(spec.get(key)),
                "model identity mismatch "+key)
    require(asset["image_bytes"] == spec["image"]["bytes"] and asset["id"] == spec["model_id"] and
            (asset["layers"], asset["heads"], asset["kv_heads"], asset["hidden_size"],
             asset["intermediate_size"], asset["vocab_size"]) ==
            tuple(CONFIG[key] for key in ("num_hidden_layers", "num_attention_heads", "num_key_value_heads",
                                           "hidden_size", "intermediate_size", "vocab_size")),
            "wrong model dimensions or image size")


def read_run(directory, spec):
    binding = {}
    docs = {}
    for name in ("manifest", "summary", "validation-summary"):
        with checked_open(directory/(name+".json"), limit=4 << 20) as file:
            data = file.read()
        binding[name.replace("-", "_")+"_sha256"] = sha256(data).hexdigest()
        docs[name] = read_json(data)
    manifest, run, mini = docs["manifest"], docs["summary"], docs["validation-summary"]
    exp = manifest["experiment"]
    require(exp["workload"] in ("decoder", "smollm2-135m") and exp["sampling"] == "greedy" and
            exp["context"] == CONTEXT and manifest["mode"] == run["mode"] == exp["mode"] in ("functional", "full")
            and exp["replay_ids"] == run["replayed_ids"] == [], "expected numeric greedy execution")
    require(run["status"] == "OK" and run["executed_numeric"] is mini["executed_numeric"] is True,
            "incomplete numeric run")
    bind_model(manifest["model"], spec)
    first = trajectory(exp, run)
    trace = cpu.Validation(directory/"validation.json")
    meta = trace.meta
    require(meta["executed_numeric"] is True and len(trace) == len(mini["steps"]) == run["past"],
            "validation count or numeric mode")
    require(type(exp["repetitions"]) is int and exp["repetitions"] > 0 and
            exp["precision"] == spec["precision"], "precision or repetitions")
    for record in (run, mini, meta):
        require(record["id"] == exp["id"] and record["precision"] == spec["precision"] and
                type(record["repetition"]) is int and record["repetition"] == exp["repetitions"],
                "mismatched run identity")
    if exp["repetitions"] > 1:
        filename = f"validation-{run['repetition']}.json"
        require(run["validation_file"] == filename and cpu.Validation(directory/filename).digest == trace.digest,
                "last repetition differs from validation.json")
    else:
        require(run["validation_file"] == "validation.json", "wrong validation name")
    binding.update(validation_sha256=trace.digest, id=run["id"], workload=exp["workload"],
                   mode=run["mode"], repetition=run["repetition"])
    return exp, run, mini["steps"], trace, first, binding


def verify_step(actual, summary, compact, batches):
    for key in STEP:
        require(canonical(actual[key]) == canonical(compact[key]) == canonical(summary[key]),
                "position evidence mismatch "+key)
    require(len(actual["layers"]) == len(compact["layers"]) == CONFIG["num_hidden_layers"], "layer count")
    for i, (a, b) in enumerate(zip(actual["layers"], compact["layers"], strict=True)):
        batch = a["producer_batch"]
        require(type(batch) is type(b["producer_batch"]) is int and 1 <= batch <= batches and
                batch == b["producer_batch"] and type(b["layer"]) is int and b["layer"] == i,
                "producer batch mismatch")


def evaluate(model, directory):
    check_oracle()
    spec = model.spec
    exp, run, compact, trace, first, binding = read_run(directory, spec)
    limit = exp["max_new_tokens"]
    fixed = exp["prompt_ids"]+exp["forced_ids"]
    adapter = dict(name=NAME, adapter_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                   oracle_sha256=ORACLE, eos_id=exp["eos_id"], first_sample_position=first,
                   stop_reason=run["stop_reason"])
    report = dict(**binding, schema_version=1, reference="siant-numpy-ordered-binary32-v1",
                  implementation_version=cpu.np.__version__, revision=REVISION, precision=model.precision,
                  image_sha256=spec["image"]["sha256"], measured_hardware=False, run_adapter=adapter,
                  prompt_ids=exp["prompt_ids"], forced_ids=exp["forced_ids"], max_new_tokens=limit,
                  input_ids=[], generated_ids=[], positions=[], numeric_checked=True, numeric_valid=True,
                  first_mismatch=None, atol=cpu.ATOL, rtol=cpu.RTOL, max_abs_error=0.0,
                  elements=0, differing_binary32=0)
    for key in ("channel_balance", "row_fit"):
        if key in spec:
            report.update(converter=spec["converter"])
            report[key] = spec[key]
    sequence = cpu.Sequence(model)
    for pos in range(len(trace)):
        # The reference must choose its own continuation. Never consume an
        # alleged next token from the simulator to advance the numerical CPU.
        current = fixed[pos] if pos < len(fixed) else report["generated_ids"][-1]
        expected = sequence.step(current)
        actual = trace.at(pos)
        verify_step(actual, run["positions"][pos], compact[pos], run["batch_count"])
        point = cpu.checkpoint_report(actual, expected, model)
        report["positions"].append(dict(position=pos, input_id=current, **point))
        report["input_ids"].append(current)
        report["elements"] += point["elements"]
        report["differing_binary32"] += point["differing_binary32"]
        report["max_abs_error"] = max(report["max_abs_error"], *point["max_abs_by_field"].values())
        issue = point["first_mismatch"]
        if first is not None and pos >= first:
            observed, best = point["greedy"], point["reference_greedy"]
            require(observed["id"] == run["generated_ids"][pos-first], "sample disagrees with actual logits")
            report["generated_ids"].append(best["id"])
            if observed["id"] != best["id"] and issue is None:
                issue = dict(position=pos, field="greedy", actual=observed, reference=best)
        if issue is not None:
            report["numeric_valid"] = False
            report["first_mismatch"] = report["first_mismatch"] or issue
            if limit:
                break
    if report["numeric_valid"]:
        require(report["input_ids"] == run["input_ids"] and report["generated_ids"] == run["generated_ids"],
                "incorrect generated history")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="new report, defaults to RUN/reference-check.json")
    args = parser.parse_args()
    try:
        check_oracle()
        output = args.output or args.run/"reference-check.json"
        require(not output.exists(), "a new output path is required")
        from tokenizers import Tokenizer, __version__ as version
        require(version == "0.21.4", "tokenizers==0.21.4 required")
        model = cpu.Image(args.model)
        result = evaluate(model, args.run)
        tokenizer = Tokenizer.from_file(str(args.model.parent/"tokenizer.json"))
        result["generated_text"] = tokenizer.decode(result["generated_ids"], skip_special_tokens=False)
        result["tokenizer"] = model.spec["tokenizer"]
        with output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, allow_nan=False, ensure_ascii=False)
            stream.write("\n")
        print(json.dumps({k: result[k] for k in ("precision", "generated_ids", "numeric_valid", "elements",
                                                "differing_binary32", "first_mismatch")}))
        return 0 if result["numeric_valid"] else 4
    except (KeyError, TypeError, IndexError, ImportError, OSError, OverflowError, ValueError) as err:
        print("smollm2-run:", err, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
