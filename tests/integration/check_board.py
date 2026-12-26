"""Take FW1's synthetic command board through a real P1 simulation."""

import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from check_endpoints import AXI_BYTES, DTCM_BYTES, Case, FILL, FILLED, check_driver
from check_lab import ROOT, expected_time, load, run


def require(value, expected, field):
    if type(value) is not type(expected) or value != expected:
        raise AssertionError(f"{field}: expected {expected!r}, got {value!r}")


def verify(simulator, drivers, work):
    target = ROOT / "configs/targets/node0.json"
    board = work / "board"
    subprocess.run([ROOT / "tools/firmware/siant-fw", "check", "--target", target,
                    "--output", board], cwd=work, timeout=30, check=True,
                   stdout=subprocess.DEVNULL)
    caps = load(board / "capabilities.json")
    for key, value in {"isa": "0.1", "profile": "command", "node_id": 0,
                       "synthetic": True, "hardware_verified": False,
                       "max_batch": 16, "status": "planned", "deployable": False}.items():
        require(caps[key], value, key)
    require(sorted(caps["ops"]), ["COPY", "FILL", "HALT", "NOP", "REPORT", "RESET"], "ops")
    require(caps["pools"]["axi"]["bytes"], AXI_BYTES, "AXI")
    require(caps["pools"]["dtcm"]["bytes"], DTCM_BYTES, "DTCM")

    baseline = load(ROOT / "configs/hardware/lab-1.json")
    exported = load(board / "hardware.json")
    # Compare overlapping fields before attaching synthetic costs. No inferred
    # hardware interfaces, unmeasured performance, or missing values are accepted.
    for key in ("schema_version", "isa_version", "node_count"):
        require(exported[key], baseline[key], key)
    for section, names in {
        "mcu": ("device", "clock_hz", "vos", "boost", "tcm_axi_shared",
                "axi_pool_bytes", "dtcm_pool_bytes", "dma_alignment_bytes"),
        "command": ("baud", "bits_per_byte", "max_records", "event_slots"),
    }.items():
        for key in names:
            require(exported[section][key], baseline[section][key], f"{section}.{key}")
    for key in ("cost", "ddr", "scheduler", "fabric", "data", "control"):
        if key in exported:
            raise AssertionError(f"board export unexpectedly supplied {key} assumptions")
    combined = {**baseline, **exported}
    (work / "combined.json").write_text(json.dumps(combined), encoding="utf-8")
    experiment = load(ROOT / "configs/experiments/p1-fill.json")
    experiment["hardware"] = "combined.json"
    source = work / "experiment.json"
    source.write_text(json.dumps(experiment), encoding="utf-8")
    result = run(simulator, source, work / "result")
    require(result["status"], "OK", "status")
    require(result["request_hex"], FILL.hex(), "FILL request")
    require(result["response_hex"], FILLED.hex(), "FILL reply")
    require(result["output_hex"], "a5" * 32, "AXI bytes")
    require(result["sim_time_ns"], expected_time(combined), "synthetic time")
    # Generation is offline even when there is no cross-compiler installed.
    # Run the emitted test vectors against *both* implementations, in order.
    generated = work / "generated"
    subprocess.run([ROOT / "tools/firmware/siant-fw", "generate", "--target", target,
                    "--output", generated], cwd=work, timeout=30, check=True,
                   stdout=subprocess.DEVNULL)
    samples = load(generated / "project/vectors.json")["samples"]
    require([s["op"] for s in samples], ["RESET", "FILL", "COPY"], "generated steps")
    require(samples[1]["request"], FILL.hex(), "generated request")
    require(samples[1]["response"], FILLED.hex(), "generated response")
    cases = [Case(s["op"], bytes.fromhex(s["request"]), bytes.fromhex(s["response"]))
             for s in samples]
    for driver in drivers:
        check_driver(driver, cases)
    print(f"{exported['id']} / {caps['profile']}: FW1 export + lab-1 costs + P1 verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator", type=Path)
    parser.add_argument("drivers", type=Path, nargs="+")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="siant board ") as tmp:
        verify(args.simulator.resolve(), args.drivers, Path(tmp))
