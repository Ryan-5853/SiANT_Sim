#!/usr/bin/env python3
"""Measure bounded decoder designs on a fixed, real eight-position trajectory per precision."""
import argparse
import concurrent.futures
import csv
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from decoder_suite import ROOT, REVISION, WEIGHTS, canonical, ledger, read_json, require
from siant_image import DIGESTS, checked_open

BASE = "w8-n4-row"
PROMPT = [504, 3575, 282, 4649, 314]
IDS = {"f32": [260, 3575, 282, 260], "w8a8": [260, 3575, 282, 260], "w4a8": [3807, 281, 260, 1798]}
SMALL_FILES = ("summary.json", "manifest.json", "validation-summary.json", "reference-check.json", "plan.json")
GROUPS = ("scale", "schedule", "window", "transport", "tile", "precision", "residency", "clock", "combined")


@dataclass(frozen=True)
class Case:
    key: str
    group: str
    nodes: int = 4
    schedule: str = "pipeline"
    per_node: int = 2
    windows: int = 8
    window_bytes: int = 65536
    norm: str = "stream"
    tile: int = 128
    kv: int = 128
    precision: str = "w8a8"
    data: int = 64000000
    ddr: int = 320000000
    baud: int = 3000000
    clock: int = 520000000
    boost: bool = False


def cases(scope):
    """Each factor changes against the four-node, dual-window pipeline unless named otherwise."""
    baseline = Case(BASE, "scale", schedule="row-sharded", per_node=1)
    pipe = Case("w8-n4-pipe", "scale")
    yield baseline
    yield pipe
    if scope == "smoke":
        return
    for n in (1, 2, 8):
        yield replace(baseline, key=f"w8-n{n}-row", nodes=n)
        yield replace(pipe, key=f"w8-n{n}-pipe", nodes=n, windows=max(8, n*2))
    yield Case("w8-n4-serial", "schedule", schedule="serial", per_node=1)
    for n in (1, 2, 4, 8):
        yield Case(f"w8-n{n}-batch", "scale", nodes=n, schedule="batched", windows=max(8, n*2))
    for n in (4, 8):
        yield Case(f"w8-n{n}-one", "window", nodes=n, per_node=1)
    yield Case("w8-n4-dist", "residency", norm="distributed")
    yield Case("w8-n4-res", "residency", norm="resident")
    for p, key in (("w4a8", "w4"), ("f32", "f32")):
        yield Case(f"{key}-n4-pipe", "precision", precision=p)
        yield Case(f"{key}-n4-row", "precision", precision=p, schedule="row-sharded", per_node=1)
    if scope == "core":
        return
    for kib in (32, 48):
        yield Case(f"w8-n4-window{kib}", "window", window_bytes=kib*1024)
    for rows in (32, 64, 256):
        yield Case(f"w8-n4-tile{rows}", "tile", tile=rows)
    yield Case("w8-n4-kv2", "tile", kv=2)
    for speed in (32, 128, 256):
        yield Case(f"w8-n4-data{speed}", "transport", data=speed*1000000)
    for speed in (80, 160, 640, 1280):
        yield Case(f"w8-n4-ddr{speed}", "transport", ddr=speed*1000000)
    for baud in (1500000, 6000000, 12000000):
        yield Case(f"w8-n4-baud{baud}", "transport", baud=baud)
    yield Case("w8-n4-cpu260", "clock", clock=260000000)
    yield Case("w8-n4-cpu550", "clock", clock=550000000, boost=True)
    yield Case("w8-n8-ddr640", "transport", nodes=8, windows=16, ddr=640000000)
    yield Case("w8-n8-res", "residency", nodes=8, windows=16, norm="resident")
    # These are sensitivity limits. Neither power nor electrical feasibility is inferred.
    for n in (4, 8):
        yield Case(f"w8-n{n}-wide", "combined", nodes=n, windows=n*2,
                   data=128000000, baud=6000000, ddr=640000000, norm="resident")


def inputs(case, model, work):
    hw = read_json((ROOT/"configs/hardware/lab-4.json").read_bytes())
    hw.update(id=case.key, node_count=case.nodes)
    hw["mcu"].update(clock_hz=case.clock, boost=case.boost)
    hw["command"]["baud"] = case.baud
    hw["fabric"].update(window_count=case.windows, window_bytes=case.window_bytes)
    hw["data"]["bandwidth_Bps"] = case.data
    hw["ddr"]["bandwidth_Bps"] = case.ddr
    exp = read_json((ROOT/f"configs/experiments/p5-smollm2-{case.precision}.json").read_bytes())
    exp.update(id=case.key, schedule=case.schedule, windows_per_node=case.per_node, norm_policy=case.norm,
               model=os.path.relpath(model, work), hardware="hardware.json", kv_block=case.kv,
               tile_rows=case.tile, forced_ids=[], max_new_tokens=4, mode="full")
    require(exp["prompt_ids"] == PROMPT and exp["precision"] == case.precision and exp["trace"] is False,
            "unexpected decoder fixture")
    return hw, exp


def small(path, limit=4 << 20):
    with checked_open(path, limit=limit) as fd:
        data = fd.read(limit+1)
        require(len(data) <= limit, "oversized metadata")
    return read_json(data), hashlib.sha256(data).hexdigest()


def summarize(case, run, digest):
    s, sh = small(run/"summary.json")
    m, mh = small(run/"manifest.json")
    miniature, vh = small(run/"validation-summary.json")
    ref, rh = small(run/"reference-check.json")
    p = case.precision
    expected_hw, expected_ex = inputs(case, Path("unused"), Path("."))
    expected_ex["model"] = m["experiment"]["model"]
    require(canonical(expected_hw) == canonical(m["hardware"]) and canonical(expected_ex) ==
            canonical(m["experiment"]), "design differs from manifest")
    require(m["model"]["image"]["sha256"] == DIGESTS[p] and m["model"]["revision"] == REVISION,
            "model identity")
    require(s["id"] == ref["id"] == miniature["id"] == case.key and s["status"] == "OK" and
            s["mode"] == m["mode"] == ref["mode"] == "full" and s["executed_numeric"] is True and
            s["precision"] == ref["precision"] == p and s["node_count"] == case.nodes and
            s["schedule"] == case.schedule and s["windows_per_node"] == case.per_node and
            s["window_count"] == case.windows and s["window_bytes"] == case.window_bytes and
            s["norm_policy"] == case.norm, f"{case.key} identity")
    require(ref["manifest_sha256"] == mh and ref["summary_sha256"] == sh and
            ref["validation_summary_sha256"] == vh and ref["image_sha256"] == DIGESTS[p] and
            ref["numeric_valid"] is True and ref["numeric_checked"] is True and
            ref["differing_binary32"] == 0 and ref["elements"] == 8*147072, "ordered comparison")
    require(s["generated_ids"] == ref["generated_ids"] == IDS[p] and
            s["input_ids"] == ref["input_ids"] == PROMPT+IDS[p][:-1] and s["past"] == 8 and
            s["macs"] == 1077083136 and s["kv_write_bytes"] == 8*46080 and
            s["host_ddr_read_bytes"] == 8*196608 and s["distinct_weight_bytes"] == WEIGHTS[p],
            "trajectory or work changed")
    nodes, duration = s["nodes"], s["sim_time_ns"]
    require([x["node"] for x in nodes] == list(range(case.nodes)) and
            0 < s["ttft_ns"] < duration and math.isclose(
                s["tokens_per_second"], 3e9/(duration-s["ttft_ns"]), rel_tol=1e-10), "node/time")
    peaks = {k: max(x[k] for x in nodes) for k in
             ("uart_busy_ns", "dma_busy_ns", "cpu_busy_ns", "axi_high_water_bytes", "dtcm_high_water_bytes")}
    require(peaks["axi_high_water_bytes"] <= expected_hw["mcu"]["axi_pool_bytes"] and
            peaks["dtcm_high_water_bytes"] <= expected_hw["mcu"]["dtcm_pool_bytes"] and
            s["ddr_allocated_bytes"] <= expected_hw["ddr"]["capacity_bytes"], "capacity")
    ceilings = {k: peaks[k+"_busy_ns"] for k in ("uart", "dma", "cpu")}
    ceilings.update(ddr=s["ddr_busy_ns"], control=s["control_busy_ns"])
    require(all(0 <= v <= duration for v in ceilings.values()), "resource overbooked")
    peak = max(ceilings, key=ceilings.get)
    require(len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest), "ledger format")
    index = dict(key=case.key, group=case.group, ledger_sha256=digest, summary_sha256=sh,
                 manifest_sha256=mh, reference_check_sha256=rh)
    stats = dict(key=case.key, group=case.group, precision=p, nodes=case.nodes, schedule=case.schedule,
                 windows=case.windows, per_node=case.per_node, window_bytes=case.window_bytes, norm=case.norm,
                 tile=case.tile, kv=case.kv, baud=case.baud, data_Bps=case.data, ddr_peak_Bps=case.ddr,
                 clock_hz=case.clock, boost=case.boost, numeric_elements=ref["elements"],
                 node_seconds_per_token=case.nodes/s["tokens_per_second"], measured_watts=None,
                 busiest_resource=peak, busiest_fraction=ceilings[peak]/duration,
                 uart_peak_fraction=ceilings["uart"]/duration, dma_peak_fraction=ceilings["dma"]/duration,
                 cpu_peak_fraction=ceilings["cpu"]/duration, peak_axi_bytes=peaks["axi_high_water_bytes"],
                 peak_dtcm_bytes=peaks["dtcm_high_water_bytes"], total_window_bytes=case.windows*case.window_bytes)
    for k in ("sim_time_ns", "ttft_ns", "tokens_per_second", "token_interval_median_ns",
              "token_interval_p95_ns", "batch_count", "macs", "command_bytes", "ddr_read_bytes",
              "ddr_write_bytes", "ddr_allocated_bytes", "ddr_utilization", "ddr_wait_ns",
              "control_utilization", "window_occupancy_fraction", "weight_read_bytes", "weight_read_factor",
              "norm_read_bytes", "norm_reused_bytes", "norm_reserved_bytes_per_node",
              "overlap_ns", "overlap_fraction", "wait_ns", "cpu_busy_max_over_mean"):
        stats[k] = s[k]
    return index, stats, m["build"]


def execute(args, case):
    work = args.output/case.key
    model = args.images/case.precision/"manifest.json"
    work.mkdir()
    hw, exp = inputs(case, model, work)
    for name, content in (("hardware", hw), ("experiment", exp)):
        (work/(name+".json")).write_text(json.dumps(content, indent=2)+"\n", encoding="utf-8")
    final = work/"run"
    # Limit temporary space to one ledger per worker. Only publish compact, verified evidence.
    with TemporaryDirectory(dir=work, prefix=".pending-") as tmp, (work/"build.log").open("x") as log:
        run = Path(tmp)/"run"
        subprocess.run([args.simulator, "--experiment", work/"experiment.json", "--output", run],
                       check=True, timeout=1800, stdout=log, stderr=subprocess.STDOUT)
        subprocess.run([sys.executable, "-B", ROOT/"tools/reference/smollm2_cpu.py", "--model", model,
                        "--run", run], check=True, timeout=900, stdout=log, stderr=subprocess.STDOUT)
        n, digest = ledger(run/"batches.jsonl")
        item, stats, build = summarize(case, run, digest)
        require(n == stats["batch_count"] > 0, "batch ledger")
        if args.keep_ledgers:
            run.rename(final)
        else:
            final.mkdir()
            for file in SMALL_FILES:
                shutil.copyfile(run/file, final/file)
        with (work/"verified.json").open("x", encoding="utf-8") as fd:
            fd.write(canonical(item)+"\n")
    print(f"{case.key:21} {stats['sim_time_ns']:13} ns {stats['tokens_per_second']:.6f} token/s "
          f"{stats['busiest_resource']} {stats['busiest_fraction']:.2%}", flush=True)
    return item, stats, build


def aggregate(rows):
    require(len({canonical(row[2]) for row in rows}) == 1, "mixed simulator builds")
    indexed = {r[0]["key"]: r[1] for r in rows}
    require(len(indexed) == len(rows) and BASE in indexed, "baseline or duplicate design")
    single = {s["schedule"]: s for s in indexed.values() if s["nodes"] == 1 and s["group"] == "scale"}
    for s in indexed.values():
        base = indexed[BASE]
        s["rate_vs_baseline"] = s["tokens_per_second"]/base["tokens_per_second"]
        s["ttft_vs_baseline"] = s["ttft_ns"]/base["ttft_ns"]
        one = single.get(s["schedule"]) if s["group"] == "scale" else None
        speed = s["tokens_per_second"]/one["tokens_per_second"] if one else None
        s["scale_speedup"] = speed
        s["scale_efficiency"] = speed/s["nodes"] if speed else None
    design = dict(schema_version=1, kind="decoder-design-v1", revision=REVISION, measured_hardware=False,
                  baseline=BASE, prompt_ids=PROMPT, max_new_tokens=4, results=[r[0] for r in rows])
    return design, list(indexed.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new folder only")
    parser.add_argument("--scope", choices=("smoke", "core", "extended"), default="core")
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=1, help="concurrent host processes")
    parser.add_argument("--keep-ledgers", action="store_true", help="retain full traces, several GiB")
    args = parser.parse_args()
    args.images = args.images.resolve(strict=True)
    args.simulator = args.simulator.resolve(strict=True)
    args.output.mkdir(parents=True)
    args.output = args.output.resolve(strict=True)
    selected = list(cases(args.scope))
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        tasks = [pool.submit(execute, args, c) for c in selected]
        try:
            rows = [task.result() for task in tasks]
        except BaseException:
            for task in tasks:
                task.cancel()
            raise
    d, metrics = aggregate(rows)
    with (args.output/"metrics.csv").open("x", newline="", encoding="utf-8") as fd:
        writer = csv.DictWriter(fd, list(metrics[0]))
        writer.writeheader()
        writer.writerows(metrics)
    with (args.output/"design.json").open("x", encoding="utf-8") as fd:
        fd.write(canonical(d)+"\n")
    print(len(rows), "designs checked;", sum(s["numeric_elements"] for s in metrics), "binary32 values")


if __name__ == "__main__":
    main()
