"""Black-box P1 checks, with new paths, independent timing and an altered link."""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from check_endpoints import FILL, FILLED

ROOT = Path(__file__).resolve().parents[2]


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def expected_time(config):
    command = config["command"]

    def ns(units, rate):
        return (units * 10**9 + rate - 1) // rate

    uart = ns(52 * command["bits_per_byte"], command["baud"])
    cpu = ns(config["cost"]["dispatch_cycles"] + 32, config["mcu"]["clock_hz"])
    return 2 * uart + cpu


def run(binary, experiment, output, *, expect_success=True):
    proc = subprocess.run(
        [binary, "--experiment", experiment, "--output", output],
        cwd=output.parent, capture_output=True, text=True, timeout=30, check=False,
    )
    if (proc.returncode == 0) != expect_success or proc.returncode < 0:
        raise AssertionError(f"{proc.args} returned {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    if not expect_success:
        if not (proc.stderr.strip() or proc.stdout.strip()):
            raise AssertionError("expected a diagnostic for a rejected input")
        return
    manifest = load(output / "manifest.json")
    if not isinstance(manifest, dict) or not manifest:
        raise AssertionError("empty experiment manifest")
    return load(output / "result.json")


def verify(binary, work):
    experiment = ROOT / "configs/experiments/p1-fill.json"
    cfg = load(experiment)
    hw = load(experiment.parent / cfg["hardware"])
    expected = {
        "id": "p1-fill", "mode": "full", "status": "OK", "numeric_checked": True,
        "request_frames": 1, "response_frames": 1, "instructions": 1, "next_seq": 2,
        "request_bytes": 52, "response_bytes": 52, "data_read_bytes": 0, "data_write_bytes": 0,
        "ddr_read_bytes": 0, "ddr_write_bytes": 0, "output_hex": "a5" * 32,
        "request_hex": FILL.hex(), "response_hex": FILLED.hex(), "sim_time_ns": 346830,
    }
    if expected_time(hw) != expected["sim_time_ns"]:
        raise AssertionError("lab-1 no longer matches the v0.1 timing baseline")

    def check(result):
        for k, value in expected.items():
            if result.get(k) != value or type(result[k]) is not type(value):
                raise AssertionError(f"{k}: expected {value!r}, got {result.get(k)!r}")

    original = work / "原始实验"
    check(run(binary, experiment, original))
    events = (original / "events.jsonl").read_text(encoding="utf-8").splitlines()
    if not events or any(not isinstance(json.loads(event), dict) for event in events):
        raise AssertionError("trace enabled without valid event records")
    before = {path.name: path.read_bytes() for path in original.iterdir() if path.is_file()}
    run(binary, experiment, original, expect_success=False)
    after = {path.name: path.read_bytes() for path in original.iterdir() if path.is_file()}
    if before != after:
        raise AssertionError("refused run changed an existing output directory")

    # Moving the input tests the config-relative path convention. Alter only the
    # UART rate so a fixed duration or reliance on a global profile cannot pass.
    inputs = work / "relocated inputs"
    inputs.mkdir()
    custom = inputs / "自定义.json"
    hw["command"]["baud"] = 2_000_000
    cfg.update(hardware="custom hardware.json", trace=False)
    (inputs / cfg["hardware"]).write_text(json.dumps(hw), encoding="utf-8")
    custom.write_text(json.dumps(cfg), encoding="utf-8")
    expected["sim_time_ns"] = expected_time(hw)
    if expected["sim_time_ns"] != 520162:
        raise AssertionError("unexpected alternate link budget")
    check(run(binary, custom, work / "alternate link"))

    custom.write_text('{"trace":true,' + json.dumps(cfg)[1:], encoding="utf-8")
    run(binary, custom, work / "duplicate key", expect_success=False)
    custom.write_text(json.dumps(dict(cfg, repetitions=True)), encoding="utf-8")
    run(binary, custom, work / "boolean count", expect_success=False)
    print("FILL at 3/2 Mbaud: 346830/520162 ns, portable paths and rejected inputs OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="siant P1 ") as tmp:
        verify(args.simulator.resolve(), Path(tmp))
