#!/usr/bin/env python3
"""Repeat the W4 selection and native admission probe in a private workspace."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare_probe(previous, current, simulator):
    """Only the two executable identities may vary between builds."""
    expected = dict(previous)
    for name, path in (("simulator", simulator), ("engine", simulator.with_name("siant-sim-engine"))):
        expected[name] = sha(path)
    # JSON value equality alone treats False as 0 and True as 1.
    if json.dumps(current, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
        raise ValueError("combined W4 admission or build identity changed")


def replay(args):
    scripts = [sys.executable, "-IB"]
    archive = args.check
    models = ["--models", args.models]
    previous = archive / "admission.json"
    subprocess.run([*scripts, HERE / "check_combined_w4.py", *models, "--baseline", args.baseline,
                    "--check", archive, "--admission", previous], check=True)
    original = json.loads(previous.read_bytes())
    with tempfile.TemporaryDirectory(prefix="combined-w4-", dir=Path.cwd()) as tmp:
        directory = Path(tmp)
        fresh = directory / "scores"
        # Release the scoring process and its image buffers before the probe.
        subprocess.run([*scripts, HERE / "combined_w4.py", *models, "--output", fresh],
                       cwd=directory, check=True)
        for name in ("selection.json", "quality.json"):
            if (fresh / name).read_bytes() != (archive / name).read_bytes():
                raise ValueError("combined W4 output changed: " + name)
        run = subprocess.run([*scripts, HERE / "test_combined_w4_admission.py", *models,
                              "--check", fresh, "--simulator", args.simulator],
                             cwd=directory, stdout=subprocess.PIPE, check=True)
        current = json.loads(run.stdout)
        compare_probe(original, current, args.simulator)
        print(json.dumps({"selection": sha(fresh / "selection.json"), "quality": sha(fresh / "quality.json"),
                          "probe": current, "measured_hardware": False}, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("models", "baseline", "check", "simulator"):
        parser.add_argument("--" + key, required=True, type=lambda s: Path(s).absolute())
    replay(parser.parse_args())
