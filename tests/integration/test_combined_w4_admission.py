#!/usr/bin/env python3
"""Optional native acceptance probe on regenerated, distinctly named W4A8 images."""
from argparse import ArgumentParser
from contextlib import redirect_stdout
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import combined_w4 as experiment
import check_combined_w4 as check
from combined_w4_plan import lock, need


def probe(simulator, models, folder, proofs, step):
    def digest(path):
        return sha256(path.read_bytes()).hexdigest()
    record = dict(simulator=digest(simulator), engine=digest(simulator.with_name("siant-sim-engine")), models={})
    template = json.loads((lock.ROOT / "configs/experiments/p5-smollm2-w4a8.json").read_bytes())
    for name in ("both", "qkv", "ffn", "row"):
        directory = models / lock.IMAGES["row4"] if name == "row" else folder / name
        path = directory / "manifest.json"
        spec = json.loads(path.read_bytes())
        weight = spec["image"]["sha256"]
        need(weight == proofs[name]["weight_sha256"], "model identity")
        config = dict(template, id="combined-test-" + name, model=os.path.relpath(path, folder),
                      hardware=os.path.relpath(lock.ROOT / "configs/hardware/lab-4.json", folder),
                      prompt_ids=[504], forced_ids=[], max_new_tokens=1, ledger="digest",
                      schedule="pipeline", windows_per_node=2)
        exp, run = folder / (name + ".json"), folder / (name + "-output")
        exp.write_text(json.dumps(config), encoding="ascii")
        result = subprocess.run([simulator, "--experiment", exp, "--output", run],
                                capture_output=True, text=True, timeout=120)
        status = dict(code=result.returncode, message=result.stderr.strip(), weight=weight, manifest=digest(path))
        if name != "row":
            need(status["code"] == 2 and status["message"] == "model: wrong image revision or conversion rule",
                 "unexpected native admission result for " + name)
        else:
            need(result.returncode == 0, "baseline simulator failed: " + result.stderr)
            summary = json.loads((run / "summary.json").read_bytes())
            validation = json.loads((run / "validation.json").read_bytes())
            need(len(validation["steps"]) == 1 and summary["input_ids"] == [504] and
                 summary["generated_ids"] == [step["top1"]], "wrong prefix or selected token")
            raw = struct.pack("<49152f", *validation["steps"][0]["logits"])
            need(sha256(raw).hexdigest() == step["logits_sha256"], "baseline logit mismatch")
            status.update(input_ids=summary["input_ids"], generated_ids=summary["generated_ids"],
                          logits_sha256=sha256(raw).hexdigest())
        record["models"][name] = status
    return record


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--check", required=True, type=Path)
    parser.add_argument("--simulator", required=True, type=Path)
    args = parser.parse_args()
    selection = check.raw_json(args.check / "selection.json", check.SELECTION)
    result = check.raw_json(args.check / "quality.json", check.QUALITY)
    need(selection["sources"] == experiment.plan.sources(), "different experiment code")
    step = result["splits"]["samples"]["rows"][0]["row"]["steps"][0]
    with TemporaryDirectory(dir=Path.cwd()) as tmp:
        folder = Path(tmp)
        torch = experiment.torch
        torch.set_num_threads(2)
        torch.set_num_interop_threads(1)
        torch.manual_seed(0)
        torch.use_deterministic_algorithms(True)
        with torch.inference_mode(), redirect_stdout(sys.stderr):
            framework = experiment.audit.Framework(args.models / lock.SOURCE)
            _, extra = experiment.audit.split_ids(framework)
            candidates, proofs = experiment.build(args.models, folder, framework, extra)
            need(proofs == selection["proofs"], "regenerated images differ from selection")
            del candidates, framework
        print(json.dumps(probe(args.simulator, args.models, folder, proofs, step), sort_keys=True))


if __name__ == "__main__":
    main()
