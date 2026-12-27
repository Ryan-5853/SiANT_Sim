#!/usr/bin/env python3
"""One-factor OSPI data-phase sensitivity for the two four-node W8A8 schedules."""
import argparse
from dataclasses import replace
import csv
import hashlib
import io
import math
import os
from pathlib import Path
import re
import subprocess
import sys

from design_sweep import (Case, DIGESTS, IDS, PROMPT, REVISION, ROOT, WEIGHTS, canonical,
                          inputs, read_json, require, small)
from paired_sweep import table
from siant_image import checked_open

REFERENCE = ROOT / "tests/simulator/paired_w8_reference.csv"
ROUTES = (0, 2)
SCHEDULES = ("pipeline", "paired")
BASE = 64_000_000
PINS = ("PD11", "PD12", "PE2", "PD13", "PE7", "PE8", "PE9", "PE10", "PF10", "PG6")
SIGNALS = tuple(f"IO{i}" for i in range(8)) + ("CLK", "NCS")
LAB = dict(hardware_verified=False, deployable=False)
OFFLINE = dict(**LAB, external_access=False, scope="synthetic_mmio", repeat_matched=True)
PLL = dict(m=5, n=104, p=1)
CLOCK = dict(hse_hz=25_000_000, pll1=PLL, cpu_hz=520_000_000, ahb_hz=260_000_000,
             axi_hz=260_000_000, uart_hz=120_000_000, uart_source="PLL2_Q", boost=False)


def matches(doc, label, **expected):
    """Reject missing fields, including missing nulls, and bool/int substitutions."""
    require(isinstance(doc, dict), f"{label}: expected object")
    for key, value in expected.items():
        require(key in doc and canonical(doc[key]) == canonical(value), f"{label}: {key}")


def sha(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "invalid SHA256")
    return value


def one(rows, key, target):
    found = [r for r in rows if canonical(r.get(key)) == canonical(target)]
    require(len(found) == 1, f"expected one {key}={target}")
    return found[0]


def route(suite, clocks, boot, resources, digest, rx):
    name = f"ospi-rx{rx}"
    project = "ospi/" + name
    row = suite["projects"][project]
    image = one(clocks["images"], "project", project)
    probe = one(boot["images"], "rx_stream", rx)
    binary = sha(row["sha256"]["SiANT_H723ZE.bin"])
    matches(row, project, rx_stream=rx, runtime_linked=False, report_sha256=digest)
    matches(resources, project, **LAB, kind="cubemx-ospi-resources", schema_version=1, flashed=False,
            controller="OCTOSPI1", manager_port=1, clock_source="D1HCLK", kernel_hz=CLOCK["ahb_hz"],
            prescaler=4, bus_hz=65_000_000, dqs=False, physical_protocol=None, measured_bandwidth=None,
            uart_rx_stream=rx, uart_tx_stream=1, mdma_channel=0, mdma_request=22,
            part=suite["part"], package="LQFP144", cube=suite["cube"], firmware=suite["firmware"],
            vendor_tree_sha256=sha(row["source_sha256"]), ioc_sha256=sha(row["ioc_sha256"]))
    for ext in ("elf", "bin", "hex"):
        key = f"SiANT_H723ZE.{ext}"
        matches(resources["build"]["sha256"], project, **{key: sha(row["sha256"][key])})
    pins = resources["pins"]
    require(set(pins) == set(PINS), f"{project}: expected IO0..7, CLK and NCS")
    for i, (pin, signal) in enumerate(zip(PINS, SIGNALS)):
        matches(pins[pin], pin, port="P1", pin=pin, signal="OCTOSPIM_P1_" + signal,
                af=9 if i < 4 or signal == "CLK" else 10, blocked_by=None)
    matches(probe, project, resource_report_sha256=digest, vendor_tree_sha256=row["source_sha256"],
            board_ioc_sha256=row["ioc_sha256"])
    matches(probe["probe"], project, name=f"rx{rx}", bind_passed=True, external_access=False,
            hardware_verified=False)
    matches(probe["probe"]["checked"], project, pads=len(PINS), prescaler=4, mdma_request=22)
    matches(resources["command_resources"]["clock"], project, **CLOCK, source="HSE", ahb_div=2,
            provenance="synthetic-nominal")
    matches(image, project, name=name, bin_sha256=binary)
    matches(image["nominal"], project, **CLOCK, actual_baud=3_000_000, brr=40, partition="00")
    matches(image["st_readback"], project, cpu_hz=CLOCK["cpu_hz"], ahb_hz=resources["kernel_hz"],
            axi_hz=CLOCK["axi_hz"], uart_hz=CLOCK["uart_hz"])
    ospi = image["octospi"]
    matches(ospi, project, kernel=resources["clock_source"], divisor=resources["prescaler"],
            nominal_hz=resources["bus_hz"], mdma_request=22)
    matches(ospi["registers"], project, RCC_D1CCIPR=0, OCTOSPI1_DCR2=ospi["divisor"] - 1,
            MDMA_C0TBR=22)
    hclk = clocks["assumed_hse_hz"] * PLL["n"] // (PLL["m"] * PLL["p"] * 2)
    require(hclk == resources["kernel_hz"] == ospi["nominal_hz"] * ospi["divisor"],
            f"{project}: inconsistent nominal clock")
    return dict(project=project, bin_sha256=binary, resource_sha256=digest, rx_stream=rx,
                ioc_sha256=row["ioc_sha256"], kernel=ospi["kernel"], kernel_hz=hclk,
                divisor=ospi["divisor"], nominal_hz=ospi["nominal_hz"], mdma_request=22)


def archive(acceptance, verify, destination=None):
    """Bind the two Linux builds, their pin reports, synthetic probes and clock readbacks."""
    files = {}

    def read(path, key):
        with checked_open(path, limit=1 << 20) as fd:
            data = fd.read((1 << 20) + 1)
        require(len(data) <= 1 << 20, "archive metadata too large")
        files[key] = data
        return read_json(data), hashlib.sha256(data).hexdigest()

    suite, sid = read(acceptance, "acceptance.json")
    clocks, cid = read(verify, "verify-clocks.json")
    boot, bid = read(acceptance.parent / "ospi/resource-boot.json", "ospi/resource-boot.json")
    matches(suite, "acceptance", **LAB, kind="siant-h723-linux-lab", schema_version=1,
            flashed=False, mmio="synthetic", external_access=False, part="STM32H723ZET6",
            measured_bandwidth=None, physical_protocol=None)
    matches(suite["boot_sha256"], "acceptance", ospi=bid)
    matches(clocks, "clocks", **OFFLINE, kind="siant-h723-hal-clocks", schema_version=1, flashed=False,
            cpu_model="Cortex-M7", assumed_hse_hz=CLOCK["hse_hz"], measured_hz=None,
            acceptance_sha256=sid, wheel_sha256=sha(suite["wheel_sha256"]))
    matches(boot, "boot", **OFFLINE, kind="cubemx-ospi-bind", schema_version=1,
            cpu_model="Cortex-M7", cpu_model_verified=True, physical_protocol=None,
            wheel_sha256=suite["wheel_sha256"])
    routes = []
    for rx in ROUTES:
        key = f"ospi/ospi-rx{rx}/ospi-resources.json"
        resources, digest = read(acceptance.parent / key, key)
        routes.append(route(suite, clocks, boot, resources, digest, rx))
    require(len({r["bin_sha256"] for r in routes}) == len(ROUTES), "duplicate binary")
    if destination:
        for key, data in files.items():
            path = destination / key
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as fd:
                fd.write(data)
    lines = len(SIGNALS) - 2
    return dict(acceptance_sha256=sid, clocks_sha256=cid, boot_sha256=bid,
                assumed_hse_hz=CLOCK["hse_hz"], routes=routes, scope="synthetic_mmio",
                data_lines=lines, assumed_transfers_per_clock=1, assumed_mode="SDR",
                data_phase_upper_Bps=routes[0]["nominal_hz"] * lines // 8,
                measured_bandwidth=None, physical_protocol=None, hardware_verified=False)



def matrix(upper):
    require(type(upper) is int and upper == 65_000_000, "unexpected v3 SDR ceiling")
    for percent in (None, 100, 80, 50, 25):
        bandwidth = BASE if percent is None else upper * percent // 100
        control = Case("w8-n4-res", "ospi", norm="resident", data=bandwidth)
        yield percent, control
        yield percent, replace(control, key=control.key + "-paired", schedule="paired")


def location(root, case):
    return root / str(case.data) / case.key


def settings(case, model, work):
    hw, exp = inputs(case, model, work)
    exp["ledger"] = "digest"
    return hw, exp


def run_point(simulator, root, case, model):
    work = location(root, case)
    work.mkdir(parents=True)
    hardware, experiment = settings(case, model, work)
    for name, data in (("hardware", hardware), ("experiment", experiment)):
        with (work / (name + ".json")).open("x", encoding="utf-8") as fd:
            fd.write(canonical(data) + "\n")
    run = work / "run"
    env = os.environ.copy()
    for prefix in ("OPENBLAS", "OMP", "MKL", "NUMEXPR", "BLIS"):
        env[prefix + "_NUM_THREADS"] = "1"
    env["VECLIB_MAXIMUM_THREADS"] = "1"
    print(f"{case.schedule} {case.data} B/s", flush=True)
    with (work / "build.log").open("x") as log:
        subprocess.run([simulator, "--experiment", work / "experiment.json", "--output", run],
                       check=True, timeout=1800, stdout=log, stderr=subprocess.STDOUT, env=env)
        subprocess.run([sys.executable, "-B", ROOT / "tools/reference/smollm2_cpu.py", "--model", model,
                        "--run", run], check=True, timeout=900, stdout=log, stderr=subprocess.STDOUT, env=env)


def validate_timing(summary):
    times = summary["token_times_ns"]
    duration = summary["sim_time_ns"]
    require(len(times) == 4 and all(type(t) is int and t > 0 for t in times) and
            times[0] == summary["ttft_ns"] and times[-1] == duration, "token times")
    intervals = sorted(b - a for a, b in zip(times, times[1:]))
    require(intervals[0] > 0 and summary["token_interval_median_ns"] == intervals[1] and
            summary["token_interval_p95_ns"] == intervals[2] and
            math.isclose(summary["tokens_per_second"], 3e9 / sum(intervals), rel_tol=1e-12),
            "steady token intervals")
    last = size = end = 0
    require(len(summary["positions"]) == 8, "position count")
    for pos, step in enumerate(summary["positions"]):
        count = step["batch_count"]
        matches(step, "position", position=pos, input_id=summary["input_ids"][pos], start_ns=end,
                past_after=pos + 1, first_batch=last + 1, last_batch=last + count, failed_batch=None,
                phase="prefill" if pos < 5 else "decode")
        sha(step["batches_sha256"])
        require(count > 0 and step["batches_bytes"] > 0 and end < step["end_ns"], "position span")
        last, end, size = last + count, step["end_ns"], size + step["batches_bytes"]
        if pos >= 4:
            require(end == times[pos - 4], "position/token time")
    matches(summary, "digest ledger", submitted_batches=last, batch_count=last, request_frames=last,
            response_frames=last, batches_bytes=size, batches_file=None, ledger="digest",
            frame_replayable=False)
    sha(summary["batches_sha256"])


def utilization(summary, hardware):
    duration = summary["sim_time_ns"]
    nodes = summary["nodes"]
    require([n["node"] for n in nodes] == list(range(4)), "node ordering")
    stats = {}
    for resource in ("uart", "dma", "cpu"):
        busy = [n[resource + "_busy_ns"] for n in nodes]
        require(all(type(t) is int and 0 < t <= duration for t in busy), f"{resource} service")
        stats[resource + "_mean_fraction"] = sum(busy) / (4 * duration)
        stats[resource + "_peak_fraction"] = max(busy) / duration
    for resource in ("ddr", "control"):
        busy = summary[resource + "_busy_ns"]
        require(0 < busy <= duration and math.isclose(summary[resource + "_utilization"],
                busy / duration, rel_tol=1e-12), f"{resource} service")
        stats[resource + "_fraction"] = busy / duration
    for pool in ("axi", "dtcm"):
        peak = max(n[pool + "_high_water_bytes"] for n in nodes)
        require(0 < peak <= hardware["mcu"][pool + "_pool_bytes"], f"{pool} pool")
        stats["peak_" + pool + "_bytes"] = peak
    require(0 < summary["ddr_allocated_bytes"] <= hardware["ddr"]["capacity_bytes"] and
            0 <= summary["window_occupancy_fraction"] <= 1 and
            sum(summary["primary_ns"].values()) == 4 * duration, "memory or time accounting")
    return stats


def inspect(root, case, percent, baseline):
    work = location(root, case)
    run = work / "run"
    s, sid = small(run / "summary.json")
    m, mid = small(run / "manifest.json")
    ref, rid = small(run / "reference-check.json")
    mini, vid = small(run / "validation-summary.json")
    with checked_open(run / "validation.json", limit=32 << 20) as fd:
        rawid = hashlib.sha256(fd.read()).hexdigest()
    hw, exp = settings(case, Path("unused"), work)
    exp["model"] = m["experiment"]["model"]
    require(isinstance(exp["model"], str) and exp["model"] and
            canonical(small(work / "hardware.json")[0]) == canonical(hw) and
            canonical(small(work / "experiment.json")[0]) == canonical(exp), "changed input")
    matches(m, "manifest", hardware=hw, experiment=exp, mode="full")
    matches(m["model"], "model", revision=REVISION)
    matches(m["model"]["image"], "weights", sha256=DIGESTS["w8a8"])
    ids = IDS["w8a8"]
    fixed = dict(id=case.key, mode="full", precision="w8a8", generated_ids=ids,
                 input_ids=PROMPT + ids[:-1])
    matches(ref, "ordered reference", **fixed, reference="siant-numpy-ordered-binary32-v1",
            prompt_ids=PROMPT, forced_ids=[], max_new_tokens=4, revision=REVISION,
            image_sha256=DIGESTS["w8a8"], measured_hardware=False, numeric_valid=True,
            numeric_checked=True, differing_binary32=0, first_mismatch=None, elements=8 * 147072,
            manifest_sha256=mid, summary_sha256=sid, validation_summary_sha256=vid,
            validation_sha256=rawid)
    matches(mini, "validation", id=case.key)
    matches(s, "decoder", **fixed, status="OK", executed_numeric=True, node_count=4,
            schedule=case.schedule, windows_per_node=2, window_count=8, window_bytes=65536,
            norm_policy="resident", stop_reason="max_new_tokens", past=8, macs=1077083136,
            kv_write_bytes=8 * 46080, host_ddr_read_bytes=8 * 196608, distinct_weight_bytes=WEIGHTS["w8a8"])
    validate_timing(s)
    stats = utilization(s, hw)
    if case.data == BASE:
        anchor = one(baseline, "key", case.key)
        values = dict(key=case.key, nodes=case.nodes, schedule=case.schedule, windows=case.windows,
                      window_bytes=case.window_bytes, norm=case.norm, baud=case.baud, data_Bps=BASE,
                      ddr_peak_Bps=case.ddr, sim_time_ns=s["sim_time_ns"], ttft_ns=s["ttft_ns"],
                      batch_count=s["batch_count"], mcu_request_frames=s["mcu_request_frames"],
                      peak_axi_bytes=stats["peak_axi_bytes"], ledger_sha256=s["batches_sha256"])
        require({k: str(v) for k, v in values.items()} == anchor, f"{case.key}: P6 baseline drift")
    row = dict(schedule=case.schedule, data_Bps=case.data, assumed_percent=percent,
               anchor_verified=case.data == BASE, numeric_elements=ref["elements"],
               differing_binary32=ref["differing_binary32"])
    for key in ("ttft_ns", "sim_time_ns", "tokens_per_second", "token_interval_median_ns",
                "token_interval_p95_ns", "batch_count", "mcu_request_frames", "command_bytes",
                "data_read_bytes", "data_write_bytes", "ddr_read_bytes", "ddr_write_bytes",
                "ddr_wait_ns", "window_occupancy_fraction", "norm_reserved_bytes_per_node"):
        row[key] = s[key]
    row.update(stats)
    row.update(ledger_sha256=s["batches_sha256"], manifest_sha256=mid, summary_sha256=sid,
               reference_check_sha256=rid, validation_sha256=rawid)
    return row, m["build"], exp["model"]



def report(root, source):
    with checked_open(REFERENCE, limit=1 << 20) as fd:
        baseline = fd.read().replace(b"\r\n", b"\n")
    anchors = list(csv.DictReader(io.StringIO(baseline.decode("utf-8"))))
    rows = []
    controls = {}
    for percent, case in matrix(source["data_phase_upper_Bps"]):
        row, build, model = inspect(root, case, percent, anchors)
        if not rows:
            fixed = build, model
        require(fixed == (build, model), "mixed builds or model paths")
        if percent is None:
            controls[case.schedule] = row
        control = controls[case.schedule]
        for key in ("batch_count", "mcu_request_frames", "command_bytes", "data_read_bytes",
                    "data_write_bytes", "ddr_read_bytes", "ddr_write_bytes", "peak_axi_bytes",
                    "peak_dtcm_bytes", "norm_reserved_bytes_per_node"):
            require(row[key] == control[key], f"{case.key}: {key} changed with bandwidth")
        row["ttft_vs_64"] = row["ttft_ns"] / control["ttft_ns"]
        row["steady_vs_64"] = row["tokens_per_second"] / control["tokens_per_second"]
        rows.append(row)
    pairs = [dict(data_Bps=a["data_Bps"], paired_ttft_ratio=b["ttft_ns"] / a["ttft_ns"],
                  paired_steady_ratio=b["tokens_per_second"] / a["tokens_per_second"])
             for a, b in zip(rows[::2], rows[1::2])]
    return dict(kind="siant-ospi-sensitivity", schema_version=1, evidence=source,
                scope="synthetic_full_decoder", build=fixed[0], revision=REVISION,
                image_sha256=DIGESTS["w8a8"], prompt_ids=PROMPT, generated_ids=IDS["w8a8"],
                reference_csv_sha256=hashlib.sha256(baseline).hexdigest(),
                varying="data.bandwidth_Bps", baseline_Bps=BASE, schedules=list(SCHEDULES),
                resource_basis="busy_ns / sim_time_ns; peak = maximum across four nodes",
                steady_basis="3 / seconds from first to fourth generated token",
                ledger="digest", frame_replayable=False, pairs=pairs, rows=rows)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path, help="new directory for ten serial runs")
    group.add_argument("--check", type=Path, help="verify saved evidence without inference")
    cli.add_argument("--acceptance", type=Path, help="Linux acceptance.json with adjacent ospi/ reports")
    cli.add_argument("--clocks", type=Path, help="bound Linux verify-clocks.json")
    cli.add_argument("--simulator", type=Path, help="siant-sim executable")
    cli.add_argument("--images", type=Path, help="directory containing w8a8/manifest.json")
    cli.add_argument("--jobs", type=int, choices=[1], default=1, help="one worker, single-threaded BLAS")
    args = cli.parse_args()
    if bool(args.acceptance) != bool(args.clocks):
        cli.error("--acceptance and --clocks must be supplied together")
    if args.check:
        if args.simulator or args.images:
            cli.error("--check uses saved results only")
        root = args.check
    else:
        if not all((args.simulator, args.images, args.acceptance)):
            cli.error("--output requires --simulator, --images, --acceptance and --clocks")
        root = args.output
        root.mkdir(parents=True, exist_ok=False)
    saved = root / "archive"
    if args.output:
        source = archive(args.acceptance, args.clocks, saved)
        for _, case in matrix(source["data_phase_upper_Bps"]):
            run_point(args.simulator.resolve(strict=True), root, case,
                      (args.images / "w8a8/manifest.json").resolve(strict=True))
    source = archive(saved / "acceptance.json", saved / "verify-clocks.json")
    if args.acceptance:
        require(source == archive(args.acceptance, args.clocks), "different Linux archive")
    result = report(root, source)
    metrics = table(result["rows"]).encode("utf-8")
    if args.output:
        with (root / "metrics.csv").open("xb") as fd:
            fd.write(metrics)
        with (root / "ospi.json").open("x", encoding="utf-8") as fd:
            fd.write(canonical(result) + "\n")
    else:
        require(canonical(small(root / "ospi.json")[0]) == canonical(result), "stale ospi.json")
        with checked_open(root / "metrics.csv", limit=1 << 20) as fd:
            require(fd.read() == metrics, "stale metrics.csv")
    print("Verified ten simulated cases, both P6 anchors and ordered CPU evidence. No hardware measurements.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            subprocess.SubprocessError) as exc:
        sys.exit(f"ospi_sensitivity: {exc}")
