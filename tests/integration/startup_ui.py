#!/usr/bin/env python3
"""Drive P1–P5 through the public CLI and inspect the resulting UI timelines."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ROOT / "configs/experiments"


def generate(simulator, images, folder):
    cases = [
        ("p1-fill", "", 200000),
        ("p2-gemv", "", 200000),
        ("p3-w8a8", "", 200000),
        ("tiny-dense", "", 200000),
        ("tiny-dense", "-tx", 1),
        ("tiny-dense", "-cpu", 173400),
        ("tiny-dense", "-control", 400000),
        ("p5-smollm2-w8a8", "", 200000),
    ]
    for workload, suffix, deadline in cases:
        name = workload + suffix
        run = folder / name
        config = json.loads((CONFIGS / (workload + ".json")).read_bytes())
        hardware = json.loads((CONFIGS / config["hardware"]).read_bytes())
        if suffix == "-control":
            hardware["control"]["setup_ns"] = 450000
        hw = folder / (name + "-hardware.json")
        hw.write_text(json.dumps(hardware), encoding="utf-8")
        config.update(hardware=hw.name, timeout_ns=deadline, max_retries=0, trace=True)
        if workload.startswith("p5-"):
            config.update(model=str(images / "w8a8/manifest.json"), prompt_ids=[504],
                          forced_ids=[], mode="timing", ledger="digest")
        experiment = folder / (name + ".json")
        experiment.write_text(json.dumps(config), encoding="utf-8")
        result = subprocess.run([simulator, "--experiment", experiment, "--output", run],
                                cwd=folder, capture_output=True, text=True, timeout=30)
        if result.returncode != 3:
            raise ValueError(f"{name} expected exit 3, got {result.returncode}: {result.stderr[-256:]}")
        data = json.loads((run / "result.json").read_bytes())
        if data["status"] != "TIMEOUT" or data["sim_time_ns"] != deadline:
            raise ValueError(f"{name} did not reach the expected startup deadline")
        print(name, deadline, data["status"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--simulator", required=True, type=Path)
    parser.add_argument("--images", required=True, type=Path)
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="startup-ui-", dir=Path.cwd()) as directory:
        generate(args.simulator.absolute(), args.images.absolute(), Path(directory))
        env = dict(os.environ, SIANT_WEBUI_STARTUP=directory)
        subprocess.run([args.node, "--test", "tests/webui/timeline.test.mjs"], cwd=ROOT,
                       check=True, env=env, timeout=90)
