"""SmolLM2 numeric run protocol and optional real ordered CPU comparisons."""
from argparse import ArgumentParser
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/reference"))
import smollm2_run as adapter
from siant_image import DIGESTS, manifest, require

PROMPT = [504, 3575, 282, 4649, 314]
# Fixed real W8 choices. The forced 260 occupies an input position even if this
# run chooses 260 as the experimental EOS marker.
CASES = {
    "control": ([504], [], 1, 0, [6515], "max_new_tokens"),
    "combined": (PROMPT, [260], 1, 0, [3575], "max_new_tokens"),
    "custom-eos": (PROMPT, [], 4, 260, [260], "eos"),
    "forced-eos": (PROMPT, [260], 2, 260, [3575, 282], "max_new_tokens"),
}
PROGRAM = ROOT/"tools/reference/smollm2_run.py"
FROZEN = ROOT/"tools/reference/smollm2_cpu.py"


def history(prompt, forced, cap, eos, choices, reason):
    exp = dict(prompt_ids=prompt, forced_ids=forced, max_new_tokens=cap, eos_id=eos)
    ids = prompt+forced+choices[:-1]
    phases = ["prefill"]*len(prompt)+["forced"]*len(forced)+["decode"]*len(choices[:-1])
    positions = [dict(position=i, phase=phase, input_id=token, past_after=i+1, end_ns=i+1, failed_batch=None)
                 for i, (phase, token) in enumerate(zip(phases, ids, strict=True))]
    times = [len(prompt)+len(forced)+i for i in range(len(choices))]
    run = dict(generated_ids=choices, input_ids=ids, positions=positions, stop_reason=reason, past=len(ids),
               kv_valid_range=[0, len(ids)], token_times_ns=times, ttft_ns=times[0] if times else None,
               sim_time_ns=len(ids))
    return exp, run


class Protocol(unittest.TestCase):
    def test_sampling_boundary(self):
        for name, first in (("control", 0), ("combined", 5), ("custom-eos", 4), ("forced-eos", 5)):
            exp, run = history(*CASES[name])
            self.assertEqual(adapter.trajectory(exp, run), first)
        self.assertIsNone(adapter.trajectory(*history([0], [0], 0, 0, [], "prefix_complete")))

    def test_last_position_is_still_scored(self):
        exp, run = history([0]*511, [49151], 1, 49151, [49151], "eos")
        self.assertEqual(adapter.trajectory(exp, run), 511)
        with self.assertRaisesRegex(ValueError, "context"):
            adapter.trajectory(dict(exp, max_new_tokens=2), run)

    def test_early_eos_only_ends_sampled_history(self):
        exp, run = history([3], [2], 4, 2, [0, 2], "eos")
        self.assertEqual(adapter.trajectory(exp, run), 1)
        for choices, stop in (([2, 1], "max_new_tokens"), ([0], "max_new_tokens"),
                              ([0, 2], "max_new_tokens"), ([], "eos")):
            with self.assertRaises(ValueError):
                adapter.trajectory(*history([3], [2], 4, 2, choices, stop))

    def test_different_histories(self):
        exp, run = history(*CASES["forced-eos"])
        for key, replacement in (("generated_ids", [3575, 282, 260]), ("past", 8),
                                 ("kv_valid_range", [0, 8]), ("input_ids", run["input_ids"]+[282]),
                                 ("token_times_ns", [5, 6]), ("stop_reason", "eos"), ("ttft_ns", 5)):
            with self.assertRaises(ValueError):
                adapter.trajectory(exp, dict(run, **{key: replacement}))
        run["positions"][5]["phase"] = "decode"
        with self.assertRaisesRegex(ValueError, "phase"):
            adapter.trajectory(exp, run)

    def test_bad_tokens(self):
        exp, run = history(*CASES["control"])
        for bad in (False, -1, 49152, 0.0):
            with self.assertRaises(ValueError):
                adapter.trajectory(dict(exp, eos_id=bad), run)
            with self.assertRaises(ValueError):
                adapter.trajectory(dict(exp, forced_ids=[bad]), run)

    def test_oracle_and_image_identity(self):
        adapter.check_oracle()
        spec = manifest("w8a8", DIGESTS["w8a8"])
        asset = dict(spec, id=spec["model_id"], image_bytes=spec["image"]["bytes"],
                     layers=30, heads=9, kv_heads=3, hidden_size=576, intermediate_size=1536, vocab_size=49152)
        adapter.bind_model(asset, spec)
        for patch in (dict(row_fit={}), dict(channel_balance=None), dict(image_bytes=1),
                      dict(heads=3), dict(precision="w4a8"), dict(quantization="none")):
            with self.assertRaises(ValueError):
                adapter.bind_model(dict(asset, **patch), spec)

    def test_producer_and_metadata(self):
        row = dict(position=0, input_id=2, past_after=1, phase="prefill", start_ns=0, end_ns=10,
                   host_start_ns=8, failed_batch=None)
        actual = dict(row, layers=[dict(layer=i, producer_batch=i+1) for i in range(30)])
        compact = deepcopy(actual)
        adapter.verify_step(actual, row, compact, 30)
        for patch in (dict(position=False), dict(phase="decode")):
            with self.assertRaises(ValueError):
                adapter.verify_step(actual, dict(row, **patch), compact, 30)
        compact["layers"][0]["producer_batch"] = True
        with self.assertRaises(ValueError):
            adapter.verify_step(actual, row, compact, 30)


def test_real(output, models, simulator, names):
    """Use only a scratch experiment. The historical checker is executed first."""
    image = models/"w8a8/manifest.json"
    template = json.loads((ROOT/"configs/experiments/p5-smollm2-w8a8.json").read_bytes())
    for name in names:
        prompt, forced, cap, eos, chosen, reason = CASES[name]
        experiment = dict(template, id="run-"+name, prompt_ids=prompt, forced_ids=forced, max_new_tokens=cap,
                          eos_id=eos, trace=False, ledger="digest", schedule="pipeline", windows_per_node=2,
                          hardware=os.path.relpath(ROOT/"configs/hardware/lab-4.json", output),
                          model=os.path.relpath(image, output))
        config = output/(name+".json")
        run = output/name
        with config.open("x") as fp:
            json.dump(experiment, fp)
        subprocess.run([simulator, "--experiment", config, "--output", run], check=True, timeout=360)
        record = json.loads((run/"summary.json").read_bytes())
        inputs = prompt+forced+chosen[:-1]
        require(record["input_ids"] == inputs and record["past"] == len(inputs) and
                record["generated_ids"] == chosen and record["stop_reason"] == reason and
                record["batches_file"] is None, "unexpected actual decoder history")
        command = ["--model", image, "--run", run]
        old = run/"frozen.json"
        before = subprocess.run([sys.executable, "-IB", FROZEN, *command, "--output", old],
                                capture_output=True, text=True, timeout=120)
        if name == "control":
            require(before.returncode == 0, before.stderr)
        else:
            message = "invalid sampling mode" if eos == 0 else "expected a numeric greedy decoder run"
            require(before.returncode == 2 and message in before.stderr and not old.exists(),
                    "unexpected frozen result "+before.stderr)
        print(name, "original status", before.returncode, before.stderr.strip(), flush=True)
        subprocess.run([sys.executable, "-IB", PROGRAM, *command], check=True, timeout=180)
        report = json.loads((run/"reference-check.json").read_bytes())
        require(report["numeric_valid"] is True and report["elements"] == 147072*len(inputs)
                and report["differing_binary32"] == 0 and report["input_ids"] == inputs and
                report["generated_ids"] == chosen and report["run_adapter"]["stop_reason"] == reason and
                report["run_adapter"]["first_sample_position"] == len(prompt)+len(forced)-1,
                "new reference coverage")
        if name == "control":
            report.pop("run_adapter")
            require(report == json.loads(old.read_bytes()), "legacy report differs")


def historical():
    """Check a restored archive without writing a new file next to historical evidence."""
    parser = ArgumentParser(allow_abbrev=False)
    parser.add_argument("--historical", type=Path, required=True, help="d4273f8 archive directory")
    parser.add_argument("--models", type=Path, required=True, help="directory containing all three image families")
    args = parser.parse_args()
    cases = (("canonical", "93efa2f097d5", ("f32", "w8a8", "w4a8")),
             ("balanced", "smollm2-channel-v1", ("w8a8", "w4a8")),
             ("fitted", "smollm2-w4-row-v1", ("w4a8",)))
    count = elements = 0
    with TemporaryDirectory(dir=Path.cwd(), prefix="siant-historical-") as tmp:
        for family, subfolder, precisions in cases:
            for precision in precisions:
                image = args.models/subfolder/precision/"manifest.json"
                for variant in ("forced", "greedy"):
                    run = args.historical/family/(precision+"-"+variant)/"run"
                    out = Path(tmp)/(str(count)+".json")
                    subprocess.run([sys.executable, "-IB", PROGRAM, "--model", image, "--run", run,
                                    "--output", out], check=True, timeout=180, stdout=subprocess.DEVNULL)
                    data = json.loads(out.read_bytes())
                    data.pop("run_adapter")
                    old = json.loads((run/"reference-check.json").read_bytes())
                    require(data == old and data["numeric_valid"] is True and data["differing_binary32"] == 0,
                            "archived report mismatch: "+str(run))
                    count += 1
                    elements += data["elements"]
    require((count, elements) == (12, 13236480), "historical coverage")
    print(count, "matching legacy reports,", elements, "binary32 values")


def real():
    parser = ArgumentParser(allow_abbrev=False)
    parser.add_argument("--simulator", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="optional new folder to retain the compact-ledger experiments")
    parser.add_argument("--cases", choices=tuple(CASES), nargs="+", default=tuple(CASES))
    args = parser.parse_args()
    if args.output:
        args.output.mkdir()
        test_real(args.output, args.images, args.simulator, args.cases)
    else:
        with TemporaryDirectory(dir=Path.cwd(), prefix="siant-generation-") as tmp:
            test_real(Path(tmp), args.images, args.simulator, args.cases)


if __name__ == "__main__":
    if "--historical" in sys.argv:
        historical()
    elif "--simulator" in sys.argv:
        real()
    else:
        unittest.main()
