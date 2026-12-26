"""Run the P3 serial and double-buffered plans with the same synthetic DDR."""

import argparse
import csv
import json
from pathlib import Path
import struct
import subprocess

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "configs/experiments/p3-w8a8.json"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


def measure(simulator, output, base, hardware, schedule, nodes):
    # Eight nodes need sixteen 64 KiB windows for the pipeline. The serial
    # sweep always keeps the lab-4 budget, including the eight-node run.
    name = f"{schedule}-{nodes}"
    path = output / name
    path.mkdir()
    buffers = 1 if schedule == "serial" else 2
    count = max(hardware["fabric"]["window_count"], nodes * buffers)
    fabric = dict(hardware["fabric"], window_count=count)
    hw = dict(hardware, id="sweep-" + name, node_count=nodes, fabric=fabric)
    ex = dict(base, id=name, mode="full", hardware="hardware.json", schedule=schedule,
              rows=4096, replan=False, repetitions=1, trace=False)
    save(path / "hardware.json", hw)
    save(path / "experiment.json", ex)
    subprocess.run([simulator, "--experiment", "experiment.json", "--output", "run"],
                   cwd=path, timeout=60, check=True)
    run = load(path / "run/result.json")
    manifest = load(path / "run/manifest.json")
    if manifest["source"]["measured_hardware"] is not False or manifest["hardware"] != hw:
        raise ValueError(f"{name}: hardware provenance changed")
    for key, value in {
        "status": "OK", "mode": "full", "numeric_checked": True, "numeric_valid": True,
        "schedule": schedule, "node_count": nodes, "window_count": count,
        "windows_per_node": buffers, "rows": 4096, "macs": 4096 ** 2,
        "ddr_read_bytes": 4096 ** 2 + 4 * 4096 + nodes * 4100,
        "ddr_write_bytes": 4 * 4096,
    }.items():
        if type(run.get(key)) is not type(value) or run[key] != value:
            raise ValueError(f"{name}: unexpected {key} = {run.get(key)!r}")
    actual = struct.unpack("<4096f", bytes.fromhex(run["output_hex"]))
    for row, value in enumerate(actual):
        if value != 128 * (3 * (row % 5 - 2) + 2) * (1 + row % 7):
            raise ValueError(f"{name}: output mismatch at row {row}")
    duration = run["sim_time_ns"]
    if not 0 < run["ddr_busy_ns"] <= duration:
        raise ValueError(f"{name}: shared DDR exceeded the observation interval")
    if run["ddr_busy_ns"] * hw["ddr"]["bandwidth_Bps"] < (
            run["ddr_read_bytes"] + run["ddr_write_bytes"]) * 10**9:
        raise ValueError(f"{name}: shared DDR bandwidth exceeded")
    fields = ("schedule", "node_count", "window_count", "windows_per_node", "sim_time_ns",
              "macs", "gemv_calls", "command_bytes", "control_bytes", "request_frames",
              "response_frames", "ddr_read_bytes", "ddr_write_bytes", "ddr_busy_ns",
              "ddr_wait_ns", "control_busy_ns", "control_wait_ns", "cpu_busy_ns",
              "dma_busy_ns", "overlap_ns", "wait_ns", "window_occupancy_fraction")
    row = {k: run[k] for k in fields}
    row.update(window_budget_bytes=count * fabric["window_bytes"],
               ddr_utilization=run["ddr_busy_ns"] / duration,
               max_axi_bytes=max(n["peak_axi_bytes"] for n in run["nodes"]),
               max_dtcm_bytes=max(n["peak_dtcm_bytes"] for n in run["nodes"]),
               cpu_utilization=run["cpu_busy_ns"] / (duration * nodes),
               dma_utilization=run["dma_busy_ns"] / (duration * nodes))
    return row, manifest["build"]


def compare(simulator, output):
    base = load(BASE)
    hw = load(BASE.parent / base["hardware"])
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("comparison needs a new or empty output directory")
    output.mkdir(parents=True, exist_ok=True)
    results = []
    build = None
    for schedule in ("serial", "pipeline"):
        for nodes in (1, 2, 4, 8):
            row, current = measure(simulator, output, base, hw, schedule, nodes)
            if build is not None and build != current:
                raise ValueError("simulator changed during sweep")
            build = current
            if nodes == 1:
                baseline = row["sim_time_ns"]
            row["speedup"] = baseline / row["sim_time_ns"]
            row["parallel_efficiency"] = row["speedup"] / nodes
            results.append(row)
    save(output / "comparison.json", {
        "schema_version": 1, "measured_hardware": False, "build": build,
        "workload": base["workload"], "ddr": hw["ddr"], "control": hw["control"],
        "data_per_node": hw["data"], "command_per_node": hw["command"],
        "speedup_reference": "one node using the same schedule",
        "window_policy": "8 total except for the 8-node pipeline, which requires 16",
        "results": results,
    })
    with (output / "comparison.csv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)
    print("schedule  nodes  windows  time (ms)  speedup  shared DDR")
    for row in results:
        print(f"{row['schedule']:8}  {row['node_count']:5}  {row['window_count']:7}"
              f"  {row['sim_time_ns'] / 1e6:9.3f}  {row['speedup']:6.2f}x"
              f"  {row['ddr_utilization']:10.1%}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        compare(args.simulator.resolve(strict=True), args.output.resolve())
    except (OSError, KeyError, subprocess.SubprocessError, TypeError, ValueError) as exc:
        parser.exit(1, f"W8A8 comparison failed: {exc}\n")
