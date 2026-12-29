#!/usr/bin/env python3
"""Build the self-contained SiANT review using the evidence shipped with this release."""
import argparse
from collections import Counter
from contextvars import ContextVar
from pathlib import Path
import csv
import hashlib
import io
import json
import math
import re
import struct
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import qwen_results

KEYS = ["canonical-w4a8", "canonical-w8a8", "canonical-f32", "balanced-w4a8",
        "balanced-w8a8", "fitted-w4a8"]
SCHEDULES = ("paired", "pipeline")
LIMIT = 512
N = 147072
HOST = "cd1e65be5197acda6064539d8b8b9e6f22de3ac10e727573b08f64a1960f5d7f"
TIMING = "5fe923ebec4aa32894b99b179ce4711f36e5ba0a550d692003d292faff9135b6"
NATIVE = "3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85"
ROTARY = "580e4be12c1c34aa6da3e7712f96bcde4763f0cc2b0afd31c4645e25ec6c05e0"


def require(ok, what):
    if not ok:
        raise ValueError(what)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Sources:
    """Read precisely the inputs listed for this report and hash the bytes actually parsed."""
    def __init__(self, runs, info):
        self.runs = runs
        self.pins = pinned_inputs(info)
        self.seen = set()

    def read(self, file):
        if not file.is_relative_to(self.runs):
            # Repository-local corpus files have separate SHA-256 pins in the quality report.
            return checked_bytes(file)
        name = file.relative_to(self.runs).as_posix()
        require(name in self.pins, f"unlisted review input: {name}")
        data = checked_bytes(file)
        require(sha(data) == self.pins[name], f"changed review input: {name}")
        self.seen.add(name)
        return data

    def finish(self):
        missing = sorted(set(self.pins) - self.seen)
        require(not missing, f"unused review inputs: {missing[:3]}")


def pinned_inputs(info):
    require(set(info) == {"revision", "hal", "wire", "timing", "preview"} and
            type(info["preview"]) is bool and re.fullmatch(r"[0-9a-f]{40}", info["revision"]) and
            all(re.fullmatch(r"[0-9a-f]{64}", info[key]) for key in ("hal", "wire", "timing")), "review metadata")
    pins = {}
    for row in (ROOT / "inputs.sha256").read_text(encoding="ascii").splitlines():
        pin, sep, name = row.partition("  ")
        require(sep and re.fullmatch(r"[0-9a-f]{64}", pin) and
                re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*(?:/[A-Za-z0-9][A-Za-z0-9_.+-]*)+", name)
                and name not in pins and not name.startswith("d9387a0/"), "review input list")
        pins[name] = pin
    require(info["timing"] == pins["f5277be/comparison.json"], "timing identity")
    qwen = qwen_results.pins()
    require(pins.keys().isdisjoint(qwen), "duplicate Qwen inputs")
    pins.update(qwen)
    pins["d9387a0/review.json"] = info["hal"]
    pins["d9387a0/wire.json"] = info["wire"]
    return pins


def checked_bytes(file):
    require(file.is_file() and not file.is_symlink(), str(file))
    with file.open("rb") as stream:
        data = stream.read((8 << 20) + 1)
    require(len(data) <= (8 << 20), f"oversize review input: {file}")
    return data


ACTIVE = ContextVar("review_sources", default=None)


def file_bytes(file):
    sources = ACTIVE.get()
    return checked_bytes(file) if sources is None else sources.read(file)


def read(file, pin=None):
    data = file_bytes(file)
    if pin is not None:
        require(pin == sha(data), str(file))
    return json.loads(data)


def score(hex_le):
    x = struct.unpack("<f", bytes.fromhex(hex_le))[0]
    require(math.isfinite(x), "non-finite score")
    return x


def host_sources(runs):
    folder = runs / "dc076eb/long"
    summary = read(folder / "summary.json", HOST)
    require(summary["complete"] and not summary["hardware_verified"], "host scope")
    cases, short = {}, {}
    for key in KEYS:
        common = None
        for mode in SCHEDULES:
            fn = f"{key}-{mode}.json"
            host = read(folder / fn)["host"]
            require(host["ok"] and not host["hardware_verified"] and not host["deployable"]
                    and host["schedule"] == mode, fn)
            require(all(host[k] == v for k, v in summary["cases"][fn].items() if k not in ("mcu_frames", "resident_crosscheck")), fn)
            rows, selected = host["steps"], host["generated_ids"]
            require(len(rows) == LIMIT and len(selected) == 508 and
                    [r["position"] for r in rows] == list(range(LIMIT)) and
                    [r["top1"] for r in rows[4:]] == selected and
                    [r["input_id"] for r in rows] == host["input_ids"] ==
                    [504, 3575, 282, 4649, 314] + selected[:-1], fn)
            require(sum(r["batches"] for r in rows) == host["workload_batches"] and
                    all(r["bytes"] == 4*N and r["checkpoints"] == 333 and
                        score(r["top1_f32le"]) >= score(r["top2_f32le"]) for r in rows), fn)
            cases[key, mode] = host
            steps = [[r["input_id"], r["top1"], r["top2"], score(r["top1_f32le"]),
                      score(r["top2_f32le"]), r["sha256"]] for r in rows]
            view = dict(steps=steps, image=host["image_sha256"], digest=host["checkpoints_sha256"])
            require(common is None or common == view, f"{key} scheduling disagreement")
            common = view
        short[key] = dict(common, work={s: [r["batches"] for r in cases[key, s]["steps"]]
                                        for s in SCHEDULES})
    return cases, short


def runtime_records(runs, cases, pin, wire_pin, preview):
    folder = runs / "d9387a0"
    report = read(folder / "review.json", pin)
    trace = read(folder / "wire.json", wire_pin)
    require(report["complete"] and report["hardware_verified"] is False and not report["timed"]
            and not report["deployable"] and trace["review_sha256"] == pin, "HAL scope")
    require(report["schema"] == "siant-hal-segments-review-v1" and
            trace["schema"] == "siant-hal-wire-review-v1" and
            not any(trace[k] for k in ("hardware_verified", "timed", "numerical_run", "deployable")) and
            report["full_sha256"] == trace["full_sha256"], "wire evidence")
    result = []
    seen, wire = set(), set()
    for row in report["runs"]:
        key, mode = row["key"], row["schedule"]
        kind, rx = row["kind"], row["rx"]
        first, last = row["first"], row["last"]
        require(0 <= first <= last < LIMIT and rx in (0, 2) and
                kind in ("segment", "continuous"), "HAL record")
        require((kind == "segment" and last-first < 16) or
                (kind == "continuous" and first == 0 and row["restore_frames"] == 0),
                "session or segment")
        h = cases[key, mode]
        require(row["image_sha256"] == h["image_sha256"] and
                row["workload_batches"] == sum(t["batches"] for t in h["steps"][first:last+1]),
                "HAL and C work")
        token = key, mode, kind, rx, first, last
        require(token not in seen, "duplicate HAL interval")
        seen.add(token)
        count = last + 1 - first
        method = "steady" if kind == "continuous" else "resume"
        path = f"{key}/{mode}/{method}/{first}/{count}/{16 if method == 'steady' else 0}"
        wire.add(path)
        channel = trace["traces"][path]
        pages = channel["pages"]
        require(channel["image_sha256"] == row["image_sha256"] and
                len(pages) == (32 if kind == "continuous" else 1), "wire pages")
        start = first
        for i, page in enumerate(pages):
            end = start + page["count"]
            traffic = page["traffic"]
            require(start == page["past"] and start < end <= last + 1 and
                    traffic["decode"]["frames"] == sum(s["batches"] for s in h["steps"][start:end]) and
                    traffic.get("restore", {}).get("frames", 0) == (0 if i else row["restore_frames"]) and
                    traffic.get("startup", {}).get("frames", 0) == (0 if i else 16), "wire work")
            start = end
        require(start == last + 1, "wire endpoint")
        result.append(dict(key=key, mode=mode, kind=kind, rx=rx, lo=first, hi=last,
                           work=row["workload_batches"], restored=row["restore_frames"],
                           io=row["mmio"], digest=row["report_sha256"]))
    require(set(trace["traces"]) == wire, "unreferenced wire trace")
    if not preview:
        expected = set()
        grids = {("canonical-w4a8", 2), ("canonical-w8a8", 0), ("canonical-f32", 2)}
        for key in KEYS:
            for schedule in SCHEDULES:
                for rx in (0, 2):
                    expected.update((key, schedule, "segment", rx, lo, hi)
                                    for lo, hi in ((0, 0), (127, 128), (255, 256), (383, 384), (510, 511)))
        for key, rx in grids:
            expected.update((key, "paired", "segment", rx, lo, lo + 15) for lo in range(0, LIMIT, 16))
        for key, rx in (("canonical-w4a8", 2), ("canonical-w8a8", 0)):
            expected.add((key, "paired", "continuous", rx, 0, LIMIT - 1))
        require(seen == expected, "incomplete final coverage")
    return result


def timing_records(runs, cases, view_pin=None):
    folder = runs / "f5277be"
    summary = read(folder / "timing" / "summary.json", TIMING)
    if view_pin:
        view = read(folder / "comparison.json", view_pin)
        require(not view["hardware_verified"] and not view["numeric"] and
                view["timing_summary_sha256"] == TIMING, "Timing classification")
        views = {(v["key"], v["schedule"], v["data_Bps"]): v for v in view["runs"]}
        require(len(views) == len(view["runs"]) == 12, "Timing views")
    data = []
    for key in KEYS[:3]:
        for mode in SCHEDULES:
            h = cases[key, mode]
            for speed in (64, 52):
                rate = speed * 10**6
                name = f"{key}-{mode}-{rate}.json"
                point = summary["points"][name]
                digest = summary["result_sha256"][name]
                result = read(folder / "timing" / name, digest)
                durations, kv, batches = [], [], []
                start = 0
                for i, (row, step) in enumerate(zip(result["steps"], h["steps"], strict=True)):
                    require(row["position"] == i and row["start_ns"] == start < row["end_ns"] and
                            row["input_id"] == step["input_id"] and row["frames"] == step["batches"], name)
                    durations.append(row["end_ns"] - start)
                    start = row["end_ns"]
                    kv.append(row["kv_read_bytes"])
                    batches.append(row["frames"])
                totals = point["all_positions"]
                ttft = sum(durations[:5])
                rest = sorted(durations[5:])
                require(ttft == point["ttft_ns"] and start == totals["duration_ns"] and
                        point["tokens_per_second"] == 507e9 / sum(rest) and
                        rest[253] == point["token_interval_median_ns"] and
                        rest[481] == point["token_interval_p95_ns"] and
                        sum(kv) == totals["kv_read_bytes"] and sum(batches) == totals["frames"], name)
                if view_pin:
                    v = views[key, mode, rate]
                    require(v["result_sha256"] == digest and v["image_sha256"] == h["image_sha256"]
                            and v["elapsed_ns"] == durations and v["input_ids"] == h["input_ids"]
                            and v["batches"] == batches and v["request_sha256"] == result["request_sha256"]
                            and v["reply_sha256"] == result["reply_sha256"], "Timing and live C")
                names = ["frames", "kv_read_bytes", "load_bytes", "store_bytes", "request_bytes",
                         "reply_bytes", "macs", "duration_ns", "dma_segments", "dma_commits",
                         "cpu_utilization_mean", "dma_utilization_mean", "uart_utilization_mean",
                         "ddr_utilization", "window_occupancy_fraction"]
                data.append(dict(key=key, mode=mode, speed=speed, times=durations, kv=kv, digest=digest,
                                 ttft=ttft, rate=point["tokens_per_second"], median=rest[253], p95=rest[481],
                                 **{k: totals[k] for k in names}))
    return data


def native_records(runs, cases):
    folder = runs / "d5-native-512"
    native = read(folder / "comparison.json", NATIVE)
    rotary = read(folder / "rotary-capture.json", ROTARY)
    h = cases["canonical-f32", "paired"]
    require(native["firmware_sha256"] == h["checkpoints_sha256"] and native["input_ids"] == h["input_ids"]
            and native["generated_ids"] == h["generated_ids"] and not native["numeric_valid"] and
            rotary["report_sha256"] == NATIVE and not rotary["numeric_valid"], "native inputs")
    result = dict(shared=native["common_outside_by_position"], digest=NATIVE)
    for label in ("uncached", "cached"):
        run, capture = native[label], rotary[label]
        require(run["selection_matches"] == capture["raw_selection_matches"] == 508 and
                run["outside"] == capture["outside"] == sum(r["outside"] for r in run["steps"]) and
                run["elements"] == capture["compared"] and not run["numeric_valid"], "native accounting")
        positions = []
        for i, (r, step) in enumerate(zip(run["steps"], h["steps"], strict=True)):
            require(r["position"] == i and r["input_id"] == step["input_id"] and
                    all(r["ordered"][k] == step[k] for k in ("top1", "top2", "top1_f32le", "top2_f32le")),
                    "native position")
            a = r["native"]
            require((a is None) == (label == "cached" and i < 4) and
                    (i < 4 or (a["top1"] == step["top1"] and a["top2"] == step["top2"])), "rank")
            rank = [a["top1"], a["top2"], score(a["top1_f32le"]), score(a["top2_f32le"])] if a else None
            fields = {k: v for k, v in r["outside_by_field"].items() if v}
            require(sum(fields.values()) == r["outside"], "field exceptions")
            positions.append(dict(n=r["outside"], fields=fields, rank=rank, worst=r["worst"] if fields else None))
        result[label] = dict(rows=positions, n=run["outside"], total=run["elements"],
                             layers=run["outside_by_layer"], logits=run["logits_outside"],
                             positions=run["positions_outside"], calls=capture["rotary_calls"],
                             witness=run["disjoint_witness"])
    return result



AREAS = {
    "TABLE": (0x08000000, 0x08000400), "FLASH": (0x08000400, 0x08080000),
    "DTCM": (0x20000000, 0x20018000), "SYS": (0x20018000, 0x2001c000),
    "STACK": (0x2001c000, 0x20020000), "AXI": (0x24000000, 0x24050000),
    "DMA": (0x30004000, 0x30008000),
}



PARAMS = ("baud", "data_Bps", "ddr_Bps", "gemv_ppm", "setup_ns")
SENSITIVITY = "5581564098a66a6cf7c38c91d1df470724ef6ced7eefebbfbe87483255e0c613"
DOUBLE = "95d8d02c0994d8a6a0d2bceac1c853415a787a17ea44643a07e53783a8649447"
EDGE = "c9b8ed53347be36959bbcdd238ecdc5d5e5b648a615e01b0b2484435e15e918f"


def sensitivity_records(runs, cases):
    root = runs / "0fbcf98"
    summary = read(root / "summary.json", SENSITIVITY)
    experiment = read(root / "experiment.json", summary["experiment_sha256"])
    view = read(root / "reference.json", experiment["reference_sha256"])
    c = read(root / "firmware.json", experiment["firmware_sha256"])["host"]
    require(c == cases["canonical-w4a8","paired"] and experiment["baseline_summary_sha256"] == TIMING
            and experiment["service_ratio"] == [5,4] and experiment["only_named_parameter_changes"]
            and not summary["measured_hardware"] and not summary["numeric"] and
            [summary[k] for k in ("matched_cases","matched_pages","matched_positions")] == [6,192,3072],
            "service controls")
    order = ["command","payload","ddr","gemv","setup"]
    base = [3000000,52000000,320000000,1000000,2000]
    windows = [("ttft",0,4),("steady",5,511),("block_0",5,127),("block_1",128,255),
               ("block_2",256,383),("block_3",384,511)]
    comparisons = {}
    for i, name in enumerate(["baseline"]+order):
        doc = read(root / (name+".json"),summary["sha256"][name])
        target = base[:]
        if i > 0:
            target[i-1] = target[i-1]*4//5 if i <= 3 else target[i-1]*5//4
        require(doc["parameters"] == experiment["parameters"][name] == dict(zip(PARAMS,target,strict=True))
                and all(doc[k] == view[k] == summary[k] for k in ("request_sha256","reply_sha256"))
                and doc["pages"] == view["pages"], "fixed inputs and frames")
        times, start = [], 0
        for j,(row,old) in enumerate(zip(doc["steps"],view["steps"],strict=True)):
            require(row["position"] == j and row["input_id"] == c["input_ids"][j] and
                    row["start_ns"] == start < row["end_ns"] and
                    all(row[k] == old[k] for k in ("frames","load_bytes","store_bytes","request_sha256",
                        "reply_sha256","request_bytes","reply_bytes","dma_commits","macs"))
                    and (i or row["end_ns"] == old["end_ns"]), "sensitivity step")
            times.append(row["end_ns"]-start)
            start = row["end_ns"]
        require(len(times)==512, "incomplete perturbation")
        totals = []
        for window,lo,hi in windows:
            interval = summary["cases"][name]["intervals"][window]
            elapsed = sum(times[lo:hi+1])
            require(interval == dict(first=lo,last=hi,duration_ns=elapsed,mean_ns=elapsed/(hi+1-lo)),
                    "service interval")
            totals.append(elapsed)
        comparisons[name] = totals
    for j,(key,lo,hi) in enumerate(windows):
        baseline = comparisons["baseline"][j]
        expected = []
        for name in order:
            dt = comparisons[name][j]-baseline
            expected.append(dict(name=name,delta_ns=dt,latency_fraction=dt/baseline,mean_delta_ns=dt/(hi-lo+1)))
        require(summary["latency_rankings"][key] == sorted(expected,key=lambda x:-x["delta_ns"]),
                "sensitivity order")
    return dict(digest=SENSITIVITY, data=comparisons, experiment=summary["experiment_sha256"])


def double_records(runs, cases):
    item = read(runs/"d5-double-512/double.json", DOUBLE)
    require(item["original_sha256"] == NATIVE and item["diagnostic_only"] and not item["measured_hardware"]
            and not item["original_numeric_valid"] and item["controls"]["elements"] == 75300864
            and item["controls"]["max_absolute"] <= 1e-9, "double scope")
    result = {}
    ids = cases["canonical-f32","paired"]["generated_ids"]
    for name in ("ordered","cached","uncached"):
        part = item[name]
        rows = item["ranks"][name]
        require(len(rows) == len(ids) == part["equal_top2"] == part["certified_pairs"] == 508,
                "double coverage")
        counts = [0]*512
        for exception in part["exceptions"]:
            counts[exception["position"]] += 1
        require(sum(counts) == part["outside"] and part["compared"] == (75104256 if name=="cached" else 75300864),
                "double exceptions")
        scores = []
        for i,(r,token) in enumerate(zip(rows,ids,strict=True),4):
            a,b,c = r["scores"]
            x,y = r["max_values"]
            require(r["position"] == i and r["winner"] == token and r["top1_match"] and r["top2_match"]
                    and r["max_error"] == abs(x-y) and r["lead"] == a-b and r["second_lead"] == b-c
                    and r["slack"] == a-b-2*abs(x-y) > 0
                    and r["pair_slack"] == min(a-b,b-c)-2*abs(x-y) > 0, "double position")
            scores.append([r["lead"],r["max_error"],r["slack"],r["pair_slack"]])
        low = min(rows,key=lambda r:r["slack"])
        pair = min(rows,key=lambda r:r["pair_slack"])
        require(low == part["tightest"] and pair == part["weakest_pair"], "double minimum")
        result[name] = dict(scores=scores, counts=counts, low=low["position"], pair=pair["position"],
                            n=part["outside"], compared=part["compared"], closer=part.get("original_exceptions"))
    return dict(digest=DOUBLE, controls=item["controls"], witness=item["witness"], data=result)


def main_call(lane, summary, nodes):
    change = lane["audit"]["insertion"]
    require(change["bytes"] == 56 and len(change["rejected_changes"]) == 6 and
            change["addition"] == "  extern void fixture_start(void);\r\n  fixture_start();\r\n"
            and lane["linked_objects"]["auto.o"] == change["service_object_sha256"]
            and {k for k,v in lane["original_objects"].items() if lane["linked_objects"][k]!=v}=={"main.c.obj"},
            "guest main change")
    for i,node in enumerate(nodes):
        boot = node["boot"]
        require(boot["starts"] == 1 and boot["input_words"] == [i,0,1,2,3] and boot["outcome"] == 8
                and boot["pc"] == lane["entry"] and boot["unset_rejected"]
                and [r["function"] for r in boot["calls"]] == ["fixture_start","hal_prepare","__wrap_fw_ospi_bind",
                   "hal_prepare","__wrap_fw_ospi_bind","fw_ospi_bind","hal_service"]
                and [r["lr"]-5 for r in boot["calls"]] == lane["sequence"]["bl_sites"],
                "uninterrupted startup calls")
    cases = lane["result"]["identity_checks"]
    require(len(cases)==summary["identity_cases"] and len(cases) == (5 if summary["generated_ids"] else 0),
            "identity suite")
    if cases:
        for n,k in enumerate(("missing","bad_slot","bad_id","duplicate","wrong_slot"),1):
            r=cases[k]
            require(r["observed"] == r["boot"]["outcome"] == n and not r["boot"]["stores"]
                    and r["io"] == r["irq"] == {} and r["boot"]["stopped_at"] == lane["sequence"]["idle"],
                    "invalid virtual identity accepted")


def memory_map(lane, summary, nodes, edge):
    a, r = lane["audit"], summary["regions"]
    require(a["regions"] == r and set(r) == set(AREAS), "all physical areas")
    p = a["programs"]
    require(len(p) == 7 and len(a["rejected"]) == 14, "link controls")
    if edge is None:
        require(set(a["spill"]) == set(AREAS) | {"model_return"}, "spill coverage")
    else:
        require(edge["elf_sha256"] == summary["elf_sha256"] and edge["rx"] == summary["rx"]
                and edge["model_return_reserved"] == 4 and set(edge["regions"]) == set(AREAS), "load edge")
        main_call(lane,summary,nodes)
    for name, (start, end) in AREAS.items():
        area = r[name]
        require((area["start"], area["end"]) == (start, end)
                and 0 <= area["used"] <= end - start == area["used"] + area["free"], "area "+name)
        if edge is None:
            failed = a["spill"][name]
            require(failed["added"] == area["free"] + 1 and failed["reason"].endswith("overflowed by 1 byte"),
                    "linker overflow " + name)
        else:
            require(edge["regions"][name] == dict(base=start,capacity=end-start,used=area["used"],
                    safe_added=area["free"]-(4 if name=="FLASH" else 0),rejected_added=area["free"]+1),
                    "exact fit and overflow " + name)
    table, code, data = [t for t in p if t["bytes"]]
    require([e["flags"] for e in (table, code, data)] == [4, 5, 6], "PT_LOAD flags")
    require(table["vma"] == table["lma"] == AREAS["TABLE"][0] and table["bytes"] == 716 and
            code["vma"] == code["lma"] == AREAS["FLASH"][0] and
            code["lma"] + code["bytes"] == data["lma"] == a["startup"]["_sidata"] and
            data["vma"] == AREAS["SYS"][0] == a["startup"]["_sdata"] and
            data["vma"] + data["bytes"] == a["startup"]["_edata"] and
            data["vma"] + data["span"] == a["startup"]["_ebss"], "physical load addresses")
    require(a["vectors_sha256"] == table["sha256"] == summary["vectors_sha256"], "vector binding")
    require(lane["entry"] == lane["vectors"]["1"] and lane["vectors"]["0"] == AREAS["STACK"][1]
            and all(x & 1 and code["vma"] < x < data["lma"]
                    for k, x in lane["vectors"].items() if k != "0"), "entry, MSP and IRQ pointers")
    for s in p:
        require(0 <= s["bytes"] <= s["span"] and (s["offset"]-s["vma"]) % s["alignment"] == 0,
                "segment span or alignment")
        regions = [name for name, (lo, hi) in AREAS.items() if lo <= s["vma"] < s["vma"]+s["span"] <= hi]
        require(len(regions) == 1, "outside physical memory")
        name = regions[0]
        expected = s["span"] + (data["bytes"] if name == "FLASH" else 0)
        require(r[name]["used"] == expected and r[name]["start"] == s["vma"], "run region")
    require(len({s["vma"] for s in p}) == len(AREAS), "overlapping ranges")
    flash = a["flash"]
    require(flash == summary["flash"] and flash["end"] == data["lma"] + data["bytes"] and
            flash["high_water"] == flash["end"]-AREAS["TABLE"][0] and
            flash["high_water"] == sum(s["bytes"] for s in p) + flash["vector_gap"] and
            flash["vector_gap"] == r["TABLE"]["free"] and flash["payload"] == sum(s["bytes"] for s in p)
            and flash["end"] + flash["tail"] == AREAS["FLASH"][1] and flash["return_slot"] == 4
            and flash["usable_tail"] == flash["tail"]-4 == r["FLASH"]["free"]-4 and
            (edge or a["spill"]["model_return"] == dict(added=flash["tail"], reason="overlap with model return address")),
            "Flash extent")
    depth = []
    for idx, node in enumerate(nodes):
        m = node["memory"]
        t = m["store_trace"]
        require(m["node"] == idx and m["flash_sha256"] == flash["mapping_sha256"]
                and m["exception_stacking"] is False and m["worst_case_bytes"] is None and
                t["stack_peak_bytes"] is None and 0 < t["min_traced_depth"] <= t["deepest_store"] <=
                t["reserved"] == 16384 and (t["bottom"],t["top"]) == AREAS["STACK"] and
                0 < t["observed_stores"] and code["vma"] <= t["deepest_store_pc"] < data["lma"],
                "observed stack and guards")
        require(m["guards"] == [[r[k]["end"] - r[k]["free"], r[k]["end"]] for k in ("SYS","AXI","DMA")],
                "unused ranges")
        depth.append(t["deepest_store"])
    require(depth == summary["deepest_stores"], "stack depths")
    return dict(regions=r, payload=flash["payload"], extent=flash["high_water"],
                tail=flash["usable_tail"], top=max(depth), faults=len(a["rejected"])+8, identity=summary.get("identity_cases",0))


def raw_boot(path, item):
    raw = file_bytes(path / "checkpoints.bin")
    journal = read(path / "evidence.json", item["evidence_sha256"])
    require(not journal["hardware_verified"] and not journal["flashed"] and not journal["deployable"]
            and sha(raw) == item["checkpoints_sha256"] and item["bytes"] == len(raw)
            and all(math.isfinite(x) for x, in struct.iter_unpack("<f",raw)), "raw checkpoints")
    tiny = item["model"] == "tiny-dense"
    vocab, size, inputs, output = ((64, 8960, [2,5,7,7,18], [7,18,18]) if tiny else (49152, 588288, [504], []))
    require(len(raw) == size, "checkpoint size")
    for summary, lane in zip(item["routes"], journal["routes"], strict=True):
        arm, host = lane["result"]["arm"], lane["result"]["c"]
        require(lane["rx"] == summary["rx"] and arm["input_ids"] == inputs and
                arm["generated_ids"] == summary["generated_ids"] == output and
                sha(raw) == arm["checkpoints_sha256"] == host["checkpoints_sha256"], "cold workload")
        for k, v in host.items():
            if k != "observations":
                require(arm[k] == v, "C and M7 " + k)
        offset = 0
        require(len(arm["steps"]) == len(inputs), "steps")
        for pos, row in enumerate(arm["steps"]):
            end = offset+row["bytes"]
            block = raw[offset:end]
            offset = end
            logits = block[-4*vocab:]
            values = struct.unpack("<%df" % vocab,logits)
            ordered = sorted(range(vocab), key=lambda i: -values[i])
            require(row["position"] == pos and row["input_id"] == inputs[pos]
                    and sha(block) == row["sha256"] and sha(logits) == row["logits_sha256"] and
                    ordered[:2] == [row["top1"],row["top2"]] and ordered[0] == summary["top1"][pos]
                    and all(logits[4*j:4*j+4].hex() == row["top%d_f32le" % (i+1)]
                            for i,j in enumerate(ordered[:2])), "raw top two choices")
        require(offset == len(raw), "trailing buffer")
        stats = arm.get("observations",arm)
        hal = stats["hal19"]
        require(hal["startup"] and hal["entry"] == "vector" and len(hal["nodes"]) == 4 and
                hal["hardware_verified"] is False and hal["deployable"] is False and
                hal["physical_protocol"] is None and hal["elf_sha256"] == summary["elf_sha256"]
                and stats["uart_rx_stream"] == lane["rx"], "emulator scope")
        yield lane, summary, hal["nodes"]


def fit_records(runs, cold, revision):
    result, edges = [], {}
    if revision=="5fe02d5":
        index = read(runs/revision/"edges.json", EDGE)
        require(index["schema"]=="siant-autoboot-link-v1" and not any(index[k] for k in
                ("flashed","hardware_verified","deployable")) and [r["rx"] for r in index["routes"]]==[0,2],
                "link boundary report")
        edges = {r["rx"]:r for r in index["routes"]}
    for name in ("tiny","smol0","smol2"):
        path = runs / revision / name
        item = read(path/"summary.json")
        require(item["ok"] and not item["deployable"] and not item["flashed"] and not item["hardware_verified"]
                and item["irq_stacking"] is False and item["stack_worst_case"] is None, "physical load scope")
        for lane, s, nodes in raw_boot(path, item):
            sample = next(x for x in cold if x["model"] == item["model"] and x["rx"] == s["rx"])
            require(sample["digest"] == item["checkpoints_sha256"] and
                    all(s[k] == sample[k] for k in ("generated_ids","top1","commits","segments","mcu_frames","kernels")),
                    "relocated execution")
            detail = memory_map(lane,s,nodes,edges.get(s["rx"]))
            result.append(dict(detail,rx=s["rx"],model=item["model"],elf=s["elf_sha256"]))
    require([t["rx"] for t in result] == [0,2,0,2], "in-range routes")
    return result


def package_pins(runs):
    directory = runs/"lab-h723-v3/pins"
    raw = file_bytes(directory/"pin-review.json")
    data = json.loads(raw)
    require((data["part"], data["package"], data["view"]) == ("STM32H723ZET6", "LQFP144", "top")
            and all(data[k] is False for k in ("flashed", "hardware_verified", "deployable")),
            "pin review scope")
    fields = ["position", "pin", "cube_name", "type", "signal", "ospi_signal", "af"]
    rows = data["pins"]
    require(len(rows) == 144 and all(set(row) == set(fields) and type(row["position"]) is int
            and row["position"] == n for n, row in enumerate(rows, 1)), "pin position")
    groups = {"I/O": 114, "Power": 27, "Boot": 1, "Reset": 1, "MonoIO": 1}
    require(data["types"] == groups and Counter(row["type"] for row in rows) == groups, "pin types")
    require(sum(bool(row["signal"]) for row in rows) == 6 and
            sum(bool(row["ospi_signal"]) for row in rows) == 16 and
            all(row["signal"] == row["ospi_signal"] or
                (not row["signal"] and row["ospi_signal"].startswith("OCTOSPIM_P1_") and
                 row["af"] in (9, 10)) for row in rows), "pin assignments")
    dest = io.StringIO(newline="")
    writer = csv.DictWriter(dest, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    original = file_bytes(directory/"pin-review.csv")
    require(dest.getvalue().encode("utf-8") == original, "pin CSV")
    return dict(rows=rows, csv=sha(original), report=sha(raw), suite=data["acceptance_sha256"],
                source=data["datasheet_revision"], projects=data["inputs"])


def cold_records(runs):
    result = []
    for tag in ("tiny", "smol0", "smol2"):
        path = runs / "6aa8be4" / tag
        item = read(path / "summary.json")
        require(item["ok"] and not item["deployable"] and not item["flashed"]
                and not item["hardware_verified"], "reset scope")
        for _, route, _ in raw_boot(path, item):
            result.append(dict(model=item["model"], digest=item["checkpoints_sha256"], size=item["bytes"], **route))
    require([t["rx"] for t in result] == [0, 2, 0, 2], "cold start routes")
    for x, y in (result[:2], result[2:]):
        require(x["digest"] == y["digest"] and x["transport_sha256"] == y["transport_sha256"]
                and x["elf_sha256"] != y["elf_sha256"], "cold start agreement")
    return result


QUALITY = "f6233e7d1a0d7f2c6a354c0919161bc3de49932633a7c634706c4add1ce23d5b"
QUALITY_SUMMARY = "ec61ab08e89b19447e124475c1cd89b5ff3088bb57342c205c9c43904a825dd0"
SELECT = "8c527ea3dca630cc1b29dbc13eb496de4dbec2bb3d32023a14033f4e7a074f98"
COMBINED = "50ab45aabd9d54fae6ac5ce7a268c3eebf165eae443dac88316ded6c025a45de"
ADMISSION = "ae3c9d8aed94ce6be6d3e1ae8f72be51bc66953c17de9a893c8ee2c42d3c010e"
SEQUENTIAL = "3eadc8d5a80125450fe7b7085412517f45c01ae9c7b715924c34118a27dbc5d8"
SAMPLING = "0ad903e264197cef28b282cc68153ce495fd46687c49d12ca8c48db248e9bfa0"
IMAGES = ("w4", "w8", "f32", "channel4", "channel8", "row4")


def quality_records(runs, cases):
    q = read(runs/"d5-quality/quality.json", QUALITY)
    summary = read(runs/"d5-quality/summary.json", QUALITY_SUMMARY)
    require(summary["report_sha256"] == QUALITY and summary["archive_valid"] and
            not q["numeric_valid"] and not q["measured_hardware"], "quality scope")
    for tag, key in zip(IMAGES, KEYS, strict=True):
        h = cases[key, "paired"]
        require(h["image_sha256"] == q["weight_sha256"][tag] and
                q["greedy"][tag] == h["generated_ids"][:4], "different quality model")
    combo = runs/"d5-combined-w4"
    plan = read(combo/"selection.json", SELECT)
    report = read(combo/"quality.json", COMBINED)
    native = read(combo/"admission.json", ADMISSION)
    options = ("row", "qkv", "ffn", "both")
    pick = plan["selection"]["summary"]
    require(plan["selected"] == min(options, key=lambda k: pick[k]["mean_kl"]) == "row"
            and plan["evaluation"] == ["row", "both"] and plan["token_ids"] == q["token_ids"]
            and all(pick[k]["predictions"] == 129 for k in options)
            and report["selection_sha256"] == SELECT and not report["measured_hardware"]
            and [native["models"][k]["code"] for k in options] == [0, 2, 2, 2], "candidate decision")
    packed = {}
    for split, name, length in (("samples", "smollm2-corpus.json", 8), ("holdout", "channel-balance.json", 24)):
        sentences = read(ROOT.parents[1]/"configs/models"/name, q["corpus_sha256"][name])[split]
        require(len(sentences) == length, "wrong text set")
        groups = summary["common_two_threads"][split]
        rows = []
        for text, ids, raw in zip(sentences, q["token_ids"][split], q["observations"][split], strict=True):
            scores = {}
            oracle = raw["scores"]["teacher2"]["steps"]
            for image in (*IMAGES, "teacher2"):
                source = raw["scores"][image]
                steps = source["steps"]
                require(ids[1:] == [s["label"] for s in steps] and
                        math.isclose(sum(s["nll"] for s in steps), source["nll_sum"], rel_tol=1e-10), "token NLL")
                matches = sum(a["top1"] == b["top1"] for a, b in zip(steps, oracle, strict=True))
                scores[image] = [source["nll_sum"], matches]
            rows.append(dict(text=text, n=len(ids)-1, scores=scores))
        count = sum(x["n"] for x in rows)
        for image, group in groups.items():
            require(count == group["predictions"] and
                    sum(r["scores"][image][1] for r in rows) == group["top1_equal"] and
                    math.isclose(math.exp(sum(r["scores"][image][0] for r in rows)/count),
                                 group["perplexity"], rel_tol=1e-10), "sample aggregation")
        for variant, original in (("channel4", "w4"), ("channel8", "w8"), ("row4", "w4")):
            changes = summary["paired_changes"][variant][split]
            require(sum(x["scores"][variant][0] < x["scores"][original][0] for x in rows)
                    == changes["sentences_lower_nll"], "sample improvements")
        scores = report["splits"][split]["summary"]
        require(scores["row"]["top1_equal"] == groups["row4"]["top1_equal"] and
                math.isclose(scores["row"]["perplexity"], groups["row4"]["perplexity"], rel_tol=1e-10),
                "row control not reproduced")
        packed[split] = dict(rows=rows, groups=groups, combo=scores)
    return dict(splits=packed, changes=summary["paired_changes"], selection=pick, digest=QUALITY,
                combo_digest=COMBINED, choice_digest=SELECT, admission_digest=ADMISSION,
                images=q["weight_sha256"], greedy=q["greedy"], order=IMAGES)


def sequential_records(runs, cases):
    src = read(runs/"d5-sequential-512/sequential.json", SEQUENTIAL)
    require(src["cpu_threads"] == 1 and src["numeric_valid"] is False and
            not src["measured_hardware"], "sequential scope")
    series = []
    base = cases["canonical-f32", "paired"]
    for tag in ("short", "greedy", "forced", "forced_uncached"):
        data = src["routes"][tag]
        n = 7 if tag == "short" else LIMIT
        require(len(data["steps"]) == n == data["top1_equal"] and data["elements"] == n*N and
                len(data["exceptions"]) == data["outside"] == sum(t["outside"] for t in data["steps"])
                and data["numeric_valid"] is False, tag)
        for idx, row in enumerate(data["steps"]):
            require(row["position"] == idx and row["native"]["top1"] == row["ordered"]["top1"],
                    "ranked position")
            if tag == "greedy":
                h = base["steps"][idx]
                require(row["input_id"] == h["input_id"] and row["ordered"]["top1"] == h["top1"],
                        "same greedy input")
        series.append(dict(tag=tag, n=n, outside=data["outside"], positions=data["positions_outside"],
                           logits=data["logits_outside"], calls=data["calls"], matches=data["top1_equal"],
                           earliest=data["first"], counts=[t["outside"] for t in data["steps"]]))
    return dict(routes=series, digest=SEQUENTIAL)


def sampling_records(runs):
    folder = runs/"744dd9c"
    index = read(folder/"files.json", SAMPLING)
    cases = []
    for name in ("control", "combined", "custom-eos", "forced-eos"):
        def checked(filename):
            key = f"{name}/{filename}.json"
            return read(folder/"generation"/key, index[key])

        record, summary = checked("reference-check"), checked("summary")
        exp = checked("manifest")["experiment"]
        original = read(folder/"generation"/(name+".json"), index[name+".json"])
        require("norm_policy" not in original and exp == {**original, "norm_policy": "stream"},
                "sampling experiment and historical manifest differ")
        require(exp["precision"] == "w8a8" and exp["mode"] == "full" and exp["sampling"] == "greedy", "sampling mode")
        fixed = exp["prompt_ids"] + exp["forced_ids"]
        select = record["run_adapter"]
        chosen = record["generated_ids"]
        require(record["manifest_sha256"] == index[name+"/manifest.json"] and
                record["summary_sha256"] == index[name+"/summary.json"] and record["numeric_valid"] and
                record["differing_binary32"] == 0 and record["measured_hardware"] is False and
                record["input_ids"] == fixed+chosen[:-1] and record["elements"] == len(record["input_ids"])*N
                and select["first_sample_position"] == len(fixed)-1 and select["eos_id"] == exp.get("eos_id", 0)
                and select["stop_reason"] == summary["stop_reason"] and chosen == summary["generated_ids"],
                "generation evidence")
        cases.append(dict(name=name, prompt=exp["prompt_ids"], forced=exp["forced_ids"], eos=select["eos_id"],
                          first=len(fixed)-1, chosen=chosen, end=select["stop_reason"], count=record["elements"]))
    require(sum(t["count"] for t in cases) == 2794368, "sample coverage")
    return dict(cases=cases, digest=SAMPLING)


WAVE = "cf9e00e630e608daa90beeed181d2bd03673c4d4d640722a6f0e09f317e03e4a"
GAPS = {16: "be9f7655061b0ab4c5660b8a69fdf1c182e9a3fc492c5392c654efe4d6054088",
        512: "230ff4baf79531ce9212893c1565ca5e23261cd32ac9113332d1d121a672ffe1"}
WORKER = "a04c69611a77d4861ad5db0a2854892b1151b6cbaece57fa35f5378038fe37ef"
MEMORY = "543a9ee07f5a8fd6bccd73173cfdfc9a3559ed2af5396fe51baa3399980cb083"
IRQ = "e0285d1adb351ca08e53981386872dc039c8a16ddac6cb01c5c2e0aafb31086c"
WITNESS = "47a6d7c5adad2377d176bf59749c7bdee9e67e9da7cf30e75e5fcc2da9f02275"


def gap_point(p, n):
    s = p["summary"]
    require(s["faster"] + s["slower"] + s["tied"] == n, "paired outcomes")
    durations = []
    sides = []
    for i, key in enumerate(("base", "wave")):
        v = p[key]["values"]
        require(len(v) == n and all(
            r[0] == 614700 + r[5] + r[6] + r[7] + r[4]*p["gap_ns"] and r[7] == sum(r[9:13])
            and r[4] == v[0][4] + 30*(j//128) for j, r in enumerate(v)), "critical path")
        work = [r[0] for r in v]
        require(sum(work[:5]) == s["ttft_ns"][i] and sum(work[5:]) == s["steady_ns"][i],
                "prompt and steady split")
        totals = [sum(r[k] for r in v[5:]) for k in (5, 6, 7, 4)]
        totals[-1] *= p["gap_ns"]
        totals.append((n-5)*614700)
        require(sum(totals) == s["steady_ns"][i], "phase totals")
        sides.append(dict(time=sum(work[5:]), first=sum(work[:5]), parts=totals,
                          critical=[v[0][4], v[-1][4]]))
        durations.append(work)
    gains = [a-b for a, b in zip(*durations, strict=True)]
    require([min(gains), max(gains)] == s["saved_range_ns"] and min(gains) == max(gains),
            "position dependence changed")
    return dict(n=n, baud=p["baud"], gap=p["gap_ns"]//1000, delta=gains[0], sides=sides)


def gap_records(runs, cases):
    root = runs/"894b23d"
    frozen = read(runs/"ba4c83e/index.json", WAVE)
    require(frozen["synthetic_timing"] and frozen["hardware_verified"] is False
            and not frozen["deployable"] and frozen["positions"] == 512, "wave scope")
    dirs = {n: root/f"p{n}" for n in GAPS}
    tables = {n: read(dirs[n]/"index.json", pin) for n, pin in GAPS.items()}
    require(all(t["positions"] == n and not t["hardware_verified"] and t["source"] == "synthetic"
                and t["mode"] == "Timing" and t["engine_sha256"] == WORKER
                for n, t in tables.items()), "gap scope")
    finished = []
    wins = losses = 0
    for fmt, name in (("w4a8", "c00bb81/packed-input"), ("w8a8", "8731d7d/full")):
        base, group = runs/name, runs/"ba4c83e"/fmt
        head = read(base/"index.json", tables[512]["bases"][fmt])
        proposal = read(group/"index.json", tables[512]["waves"][fmt])
        host = read(group/"host.json", frozen["files"][fmt+"/host.json"])["host"]
        normal = cases["canonical-"+fmt, "paired"]
        require(host["ok"] and not host["hardware_verified"] and not host["deployable"]
                and all(host[k] == normal[k] for k in
                        ("checkpoints_sha256", "generated_ids", "input_ids", "image_sha256")),
                "overlap changed C output")
        for rate in (52, 64):
            fn = f"{fmt}-{rate}000000.json"
            points = {n: read(dirs[n]/fn, tables[n]["reports"][fn]) for n in tables}
            require(len(points[16]) == 9 and len(points[512]) == 4, "missing trials")
            for point in points[512]:
                match, = [r for r in points[16] if (r["baud"], r["gap_ns"]) == (point["baud"], point["gap_ns"])]
                require(all(point[k]["values"][:16] == match[k]["values"] for k in ("base", "wave")),
                        "gap prefix disagreement")
                wins += point["summary"]["faster"]
                losses += point["summary"]["slower"]
            full = []
            for key, folder, idx in (("base", base, head), ("wave", group, proposal)):
                speed = str(rate*1_000_000)
                doc = read(folder/(speed+".json"), idx["result_sha256"][speed])
                steps = doc["steps"]
                require(len(steps) == 512 and all(
                    t["input_id"] == h["input_id"] and t["sha256"] == h["sha256"] and
                    t["end_ns"]-t["start_ns"] == v[0] for t, h, v in
                    zip(steps, normal["steps"], points[512][0][key]["values"], strict=True)),
                    "Full anchor")
                full.append(dict(uart=sum(t["uart_bytes"] for t in steps), work=sum(t["frames"] for t in steps)))
            require(full[1]["work"] == host["workload_batches"], "work frames")
            finished.append(dict(fmt=fmt, speed=rate, full=full,
                                 long=[gap_point(p, 512) for p in points[512]],
                                 short=[gap_point(p, 16) for p in points[16]]))
    require((wins, losses) == (6144, 2048), "paired result coverage")
    return dict(views=finished, win=wins, loss=losses, digest=WAVE, pins=GAPS, worker=WORKER)


def fault_records(runs):
    archive = read(runs/"4db7cc9/index.json", MEMORY)
    mem = read(runs/"4db7cc9/memory/summary.json", archive["files"]["memory/summary.json"])
    heading = read(runs/"d9c5146/index.json", IRQ)
    irq = read(runs/"d9c5146/summary.json", heading["files"]["summary.json"])
    require(mem["ok"] and not any(mem[k] for k in ("flashed", "hardware_verified", "deployable",
            "exec_on_target", "external_access", "host_release_allowed")) and mem["stack_peak_bytes"] is None
            and mem["device"] == "STM32H723ZET6" and len(mem["bounds"]) == mem["images"] == 10, "image scope")
    require(irq["ok"] and irq["synthetic"] and not irq["deployable"] and not irq["hardware_verified"]
            and irq["worst_case_bytes"] is None and not irq["physical_protocol"], "IRQ model scope")
    records = []
    for result in irq["results"]:
        key = f"auto-rx{result['rx']}"
        memory = mem["bounds"][key]
        require(memory["elf_sha256"] == result["elf_sha256"] and len(result["cases"]) == 20,
                "mismatched IRQ build")
        records.append(dict(rx=result["rx"], cases=len(result["cases"]), dtcm=memory["dtcm_free"],
                            tail=memory["flash_tail"], dma=memory["dma_tail"], elf=result["elf_sha256"]))
    require([x["rx"] for x in records] == [0, 2], "two IRQ routes")
    return dict(memory=MEMORY, irq=IRQ, records=records, sections=mem["allocated_sections"],
                images=mem["images"], negative=mem["faults_rejected"], bounds=mem["linker_one_byte_rejections"])


def first_error(runs):
    case = read(runs/"a3d7346/f32-witness.json", WITNESS)
    need = case["first"]
    require(case["diagnostic_only"] and not case["numeric_valid"] and not case["measured_hardware"]
            and case["mutations_rejected"] == 19 and need["absolute_error"] > need["allowed"]
            and (need["position"], need["layer"], need["field"], need["index"]) == (0, 12, "x", 116)
            and case["input_sha256"]["native"] == NATIVE and case["input_sha256"]["double"] == DOUBLE
            and case["input_sha256"]["sequential"] == SEQUENTIAL, "wrong F32 witness")
    return dict(case, digest=WITNESS)


ATTENTION = "a276e64d8a27663e3a77264eee65bb6c89957cef334e0d330d7f7bf9555f2f4f"
PROJECTION = "f6c9890bca1e3f4817037e15a64825ffa7ad7a43806a347a65c5e418ddc7a2c4"
COMPACT = "511756bc38bf5c7fa9575a371b5641701961ee257ab485ccd8ed5df61664069a"


ALL_ATTENTION = "c8088a6fb194c94f651afe36a834f52d20012f3dc0018a1d615b280b07ca7f8a"


def all_queries(full, original, ids):
    keys = ("precision", "weights_sha256", "manifest_sha256", "trajectory_sha256",
            "input_ids_sha256", "probe_stdin_sha256", "rows_sha256", "batches", "att_steps", "att_ends")
    require(all(full[k] == original[k] for k in keys) and full["fp64_samples"] == original["selections"]
            and full["four_stdout_sha256"] == original["probe_stdout_sha256"], "four-query projection")
    records = full["positions"]
    require(len(records) == len(ids) == 512, "full query count")
    aggregate = hashlib.sha256()
    steps = heads = batches = 0
    for p, (record, token) in enumerate(zip(records, ids, strict=True)):
        blocks = p//128+1
        require(record["position"] == p and record["input_id"] == token
                and record["att_steps"] == 9*blocks and record["att_ends"] == 9
                and record["batches"] == 132+9*(blocks-1) and record["max_abs_ordered"] == 0
                and re.fullmatch(r"[0-9a-f]{64}", record["sha256"]), f"query {p}")
        steps += record["att_steps"]
        heads += record["att_ends"]
        batches += record["batches"]
        aggregate.update(bytes.fromhex(record["sha256"]))
    require(aggregate.hexdigest() == full["positions_sha256"], "query digests")
    require(steps == full["checked_states"] == full["att_steps"] == 11520
            and heads == full["checked_heads"] == full["att_ends"] == 4608
            and batches == full["batches"] == 74496
            and 512*640 + steps*66 + heads*192 == full["checked_binary32"] == 1972736, "full coverage")
    for sample in original["selections"]:
        # Validate the node sequence used to label all positions against the four detailed traces.
        blocks = sample["blocks"]
        for i, block in enumerate(blocks):
            expected = [117+(3+3*len(blocks))*node+3*i for node in range(3)]
            require(block["node_batches"] == expected, "query batches")
    return [[r["batches"], r["att_steps"], r["sha256"]] for r in records]


LAYER0 = "ee82cb5b151b4fa39bc3eb6a282674f844743a02a4ef17c131d9348bebdf5cf4"
LAYER_WIDTHS = {name: (1536 if name in {"gate", "up", "silu", "product"} else 576)
                for name in ("embedding", "heads", "o", "h", "post_norm", "gate", "up", "silu", "product", "down", "x")}


def validate_layer_edge(vectors, key):
    values = {k: score(vectors[k][key]) for k in LAYER_WIDTHS}
    for out, value in [("h", values["embedding"]+values["o"]),
                       ("product", values["silu"]*values["up"]), ("x", values["h"]+values["down"])]:
        require(struct.pack("<f", value).hex() == vectors[out][key], f"layer-0 {out} {key}")
    return values


def layer_diagnostics(report, attention, down, ids):
    keys = ("precision", "weights_sha256", "manifest_sha256", "trajectory_sha256",
            "input_ids_sha256", "probe_stdin_sha256")
    require(all(report[k] == attention[k] for k in keys), "layer-0 trajectory")
    require(report["batches"] == sum(304+9*(i//128) for i in range(512)) and
            report["checked_binary32"] == sum(LAYER_WIDTHS.values())*512 and
            set(report["tensors_sha256"]) == LAYER_WIDTHS.keys() and
            all(re.fullmatch(r"[0-9a-f]{64}", v) for v in report["tensors_sha256"].values()), "layer-0 counts")
    expected_heads = {q["position"]: q["sha256"]["heads"] for q in attention["fp64_samples"]}
    positions = (0, 1, 127, 128, 255, 256, 383, 384, 511)
    samples = []
    for p, sample in zip(positions, report["samples"], strict=True):
        extra = 9*(p//128)
        require((sample["position"], sample["input_id"], sample["silu_batch"], sample["batches"]) ==
                (p, ids[p], 249+extra, 304+extra), "layer-0 coordinates")
        vectors, checks = sample["vectors"], sample["reference_only_integer_checks"]
        require(set(vectors) == LAYER_WIDTHS.keys() and set(checks) == {"o", "up", "gate", "down"},
                "layer-0 samples")
        if p in expected_heads:
            require(vectors["heads"]["sha256"] == expected_heads[p], "head outputs")
        if p == 0:
            ref = checks["down"]
            require(ref["scale_f32le"] == down["activation_scale_f32le"] and
                    (ref["first_dot"], ref["last_dot"]) == (down["first_dot"], down["last_dot"]) and
                    ref["codes_sha256"] == down["sha256"]["activation_i8"] and
                    ref["dots_sha256"] == down["sha256"]["dot_i32le"] and
                    vectors["down"]["sha256"] == down["sha256"]["output_f32le"], "initial Down")
        start = validate_layer_edge(vectors, "first_f32le")
        end = validate_layer_edge(vectors, "last_f32le")
        values = {k: [start[k], end[k], vectors[k]["sha256"]] for k in LAYER_WIDTHS}
        samples.append(dict(p=p, vectors=values))
    require(report["scalar_integer_dots"] == len(samples)*(2*576+2*1536), "integer checks")
    return dict(batches=report["batches"], checked=report["checked_binary32"], samples=samples,
                dots=report["scalar_integer_dots"], tensors=report["tensors_sha256"])


def kernel_records(runs, cases):
    attention = read(runs/"5fcc95c/quantized-attention.json", ATTENTION)
    full = read(runs/"d6e585a/quantized-attention-all.json", ALL_ATTENTION)
    require(full["schema"] == "siant-quantized-attention-all-1" and full["ordered_bitwise_equal"] is True
            and all(full[k] == attention[k] for k in ("model_id", "revision", "positions", "kv_block",
                    "query_heads", "kv_heads", "dim", "plans_sha256", "norm_policy", "scope")), "full probe")
    layer = read(runs/"f4098b6/quantized-layer0.json", LAYER0)
    require(layer["schema"] == "siant-quantized-layer0-1" and layer["ordered_bitwise_equal"] is True
            and layer["scope"] == "embedding-through-layer0-residual" and layer["widths"] == LAYER_WIDTHS
            and layer["measured_hardware"] is False and
            all(full[k] == layer[k] for k in ("layer", "nodes", "schedule", "model_id", "revision", "positions",
                "kv_block", "plans_sha256", "norm_policy")), "layer-0 source")
    projection = read(runs/"a7d608e/quantized-projections.json", PROJECTION)
    require(attention["schema"] == "siant-quantized-attention-1" and attention["ordered_bitwise_equal"]
            and attention["positions"] == 512 and attention["kv_block"] == 128 and
            projection["schema"] == "siant-quantized-projections-1" and projection["bitwise_equal"]
            and projection["position"] == 0 and projection["token"] == 504, "kernel scope")
    for data in (projection, attention, full):
        require(data["layer"] == 0 and data["schedule"] == "paired" and data["nodes"] == 4
                and data["measured_hardware"] is False, "layer-0 scope")
    items = []
    for fmt, a, b, c, tail in zip(("w8a8", "w4a8"), attention["cases"], projection["cases"],
                                  full["cases"], layer["cases"], strict=True):
        key = "canonical-" + fmt
        host = cases[key, "paired"]
        ids = host["input_ids"]
        encoded = json.dumps(ids, separators=(",", ":")).encode()
        require(a["precision"] == b["precision"] == fmt and
                a["weights_sha256"] == b["weights_sha256"] == host["image_sha256"] and
                a["manifest_sha256"] == b["manifest_sha256"] and
                a["input_ids_sha256"] == sha(encoded) and
                a["probe_stdin_sha256"] == sha("".join(f"{i}\n" for i in ids).encode()), fmt)
        read(runs/f"dc076eb/long/{key}-paired.json", a["trajectory_sha256"])
        require([s["position"] for s in a["selections"]] == [1, 127, 128, 511], "attention samples")
        for s in a["selections"]:
            limit = s["position"] + 1
            blocks = [(i, min(128, limit-i)) for i in range(0, limit, 128)]
            require([(x["first"], x["count"]) for x in s["blocks"]] == blocks
                    and all(len(x["node_batches"]) == 3 for x in s["blocks"]), "causal blocks")
            for kind in ("direct_fp64", "relative_angle_fp64"):
                m = s[kind]
                require(abs(m["fp64"] - m["ordered"]) == m["max_abs"] and
                        0 <= m["head"] < 9 and 0 <= m["lane"] < 64, "FP64 anchor")
        require(a["checked_states"] == 9*sum(len(s["blocks"]) for s in a["selections"])
                and a["checked_heads"] == 9*len(a["selections"]) and a["checked_binary32"] == 339344
                and a["att_steps"] == 9*sum(i//128+1 for i in range(512)) and a["att_ends"] == 9*512,
                "attention coverage")
        targets = []
        for proj, label in zip(b["projections"], ("Q", "Down"), strict=True):
            require(proj["rows"] == 576 and proj["columns"]*len(proj["sample_rows"]) == proj["sampled_codes"],
                    "projection sample coverage")
            targets.append(dict(label=label, rows=proj["rows"], columns=proj["columns"],
                                scale=score(proj["activation_scale_f32le"]), first=proj["first_dot"],
                                last=proj["last_dot"], samples=proj["sample_rows"], codes=proj["sampled_codes"]))
        items.append(dict(key=key, checked=c["checked_binary32"], states=c["checked_states"],
                          queries=all_queries(c, a, ids), aggregate=c["positions_sha256"],
                          layer=layer_diagnostics(tail, c, b["projections"][1], ids),
                          heads=c["checked_heads"], steps=a["att_steps"], batches=a["batches"],
                          samples=a["selections"], weights=a["weights_sha256"], trajectory=a["trajectory_sha256"],
                          targets=targets, replayed=b["replayed_batches"]))
    return dict(cases=items, attention=ATTENTION, projection=PROJECTION, full=ALL_ATTENTION,
                layer=LAYER0, widths=LAYER_WIDTHS)


def digest_records(runs, cases):
    folder = runs/"04fc1c4/compact"
    index = read(folder/"index.json", COMPACT)
    receipt = index["receipt"]
    require(receipt["archived_ledgers_scanned"] and not index["frame_replayable"]
            and not receipt["native_f32_checked"] and not receipt["measured_hardware"], "decoder scope")
    sources = index["files"]
    require(set(sources) == {f"{key}/{name}" for key in ("canonical", "balanced", "fitted")
                             for name in ("suite.json", "metrics.csv")}, "compact file list")
    size = 0
    rows = []
    for section in ("canonical", "balanced", "fitted"):
        for name in ("metrics.csv", "suite.json"):
            key = section + "/" + name
            data = file_bytes(folder/key)
            require(sha(data) == sources[key], key)
            size += len(data)
        suite = json.loads(data)
        require(suite["ordered_bitwise_equal"] and suite["replay_identical"]
                and not suite["frame_replayable"] and suite["native_f32_valid"] is None, section)
        group = {}
        for r in suite["results"]:
            key = section + "-" + r["precision"]
            host = cases[key, "paired"]
            mode = r["mode"]
            steps = r["positions"]
            require(r["image_sha256"] == host["image_sha256"] and r["build"] == receipt["build"] and
                    r["ledger"] == "digest" and not r["frame_replayable"] and
                    [p["position"] for p in steps] == list(range(r["past"])) and
                    sum(p["batch_count"] for p in steps) == r["batch_count"] and
                    sum(p["batches_bytes"] for p in steps) == r["batches_bytes"], key)
            if mode == "replay":
                other = group[key]
                require(all(r[k] == other[k] for k in ("ledger_sha256", "input_ids", "positions",
                            "sim_time_ns", "batch_count", "plan_sha256")) and
                        not r["numeric_checked"] and r["numeric_valid"] is None and
                        r["replayed_ids"] == other["generated_ids"], "greedy/replay")
            else:
                require(r["numeric_checked"] and r["numeric_valid"] and r["elements"] == N*r["past"]
                        and r["differing_binary32"] == 0 and r["max_abs_error"] == 0, "ordered comparison")
                if mode == "greedy":
                    require(r["generated_ids"] == host["generated_ids"][:4] and
                            r["input_ids"] == host["input_ids"][:8], "short generation")
                    group[key] = r
            rows.append(dict(key=key, mode=mode, batches=r["batch_count"], size=r["batches_bytes"],
                             ns=r["sim_time_ns"], checked=r.get("elements"), ledger=r["ledger_sha256"],
                             ids=r["input_ids"], generated=r["generated_ids"] or r["replayed_ids"],
                             positions=[[p["first_batch"], p["last_batch"], p["batches_bytes"],
                                         p["batches_sha256"]] for p in steps]))
    require({(r["key"], r["mode"]) for r in rows} ==
            {(key, m) for key in KEYS for m in ("forced", "greedy", "replay")}, "decoder cases")
    require(len(rows) == receipt["cases"] == 18 and sum(r["checked"] or 0 for r in rows) == receipt["ordered_elements"]
            and sum(r["batches"] for r in rows) == receipt["batches"]
            and sum(r["size"] for r in rows) == receipt["bytes"]
            and sum(len(r["ids"]) for r in rows if r["checked"]) == receipt["numeric_positions"]
            and sum(len(r["ids"]) for r in rows if not r["checked"]) == receipt["replay_positions"], "receipt")
    return dict(index=COMPACT, cases=rows, receipt=receipt, size=size)


GREEDY = {
    "w8a8": "077b7e0e183feffed30b5337be6b69073a1e6f7a81e439fef22611b7e6371c68",
    "w4a8": "6652365642302c74fef9af8a1daebae91fd3697fe95163f6fd1d5572965e753b",
}
ORACLE_INPUTS = "d69fb4efeb0f0d172e2d93c1406542bb2d47644dee6905aab62a47904f3d2d69"
CACHE_RECORD = "9fb092e/kv-through-511.json"
CACHE_PIN = "e49139a25dea76dbcdc92b1002b5a185243d2da10ee7ecb1aced0f8efcf0c13d"


def greedy_inputs(key):
    entries = {"Full": "dc076eb/long/full512.json",
            "Host": "dc076eb/long/summary.json",
            "attention": "3c78dcc/attention/summary.json",
            "metadata": f"3c78dcc/attention/vectors/canonical-{key}/metadata.json",
            "paired": f"dc076eb/long/canonical-{key}-paired.json",
            "pipeline": f"dc076eb/long/canonical-{key}-pipeline.json"}
    if key != "f32":
        entries["wave"] = f"ba4c83e/{key}/52000000.json"
    return entries


F32_CPU = "66a66fb015174cf612641a9a9a882a00a293b6e986c6229f04d323c28bbcecec"
F32_CACHE = "ec2dc900fea59650c15c6953f6e0e07e1cc7fbbb49d36197a08dda834c4e2c74"
F32_INPUTS = "08302d4289a71373693a1b2938f4d77acfae043a44343607a27c7d300f27365b"


def f32_segments(runs, runtime):
    kv = read(runs/"7dcd8eb/kv-f32.json", F32_CACHE)
    require(kv["schema"] == "siant-layer-kv-f32-512-1" and
            all(kv[k] is False for k in ("hardware_verified", "continuous_hal", "simulated_timing")),
            "F32 cache scope")
    entries = kv["independent_hal_segments"]
    joined = sorted((r["schedule"], r["rx"], r["mmio"], r["first"], r["last"], r["report_sha256"])
                    for r in entries)
    other = sorted((r["mode"], r["rx"], r["io"], r["lo"], r["hi"], r["digest"])
                   for r in runtime if r["key"] == "canonical-f32" and r["kind"] == "segment")
    covered = {(s, rx, p) for s, rx, _, first, last, _ in joined for p in range(first, last+1)}
    require(joined == other and len(joined) == len(set(joined)) == 52 and len(covered) == 539 and
            sum(row["last"]+1-row["first"] for row in entries) == 548 and
            {p for s, rx, p in covered if s == "paired" and rx == 2} == set(range(512)),
            "F32 independent segments")
    require(kv["totals"] == dict(c_sessions=2, c_positions=1024, hal_segments=52,
                                 hal_positions_with_repeats=548, rejected=9), "F32 cache coverage")
    cache = kv["cases"]["canonical-f32"]
    require(set(cache["sessions"]) == {"steadyfp", "steadyfl"} and
            all(s["backend"] == "c" for s in cache["sessions"].values()), "F32 session kind")
    return cache, entries


def inputs_for(runs, file, expected, names):
    data = file_bytes(runs/file)
    require(sha(data) == expected, "greedy inputs")
    pins = {line[66:]: line[:64] for line in data.decode("ascii").splitlines()}
    require(set(pins) == {p for k in names for p in greedy_inputs(k).values()}, "greedy evidence list")
    return pins


def greedy_cases(runs, cases, kernels, preview, runtime):
    quantized = inputs_for(runs, "b049142/inputs.sha256", ORACLE_INPUTS, GREEDY)
    floating = inputs_for(runs, "799a44a/inputs.sha256", F32_INPUTS, ["f32"])
    require(all(quantized[p] == floating[p] for p in quantized.keys() & floating.keys()),
            "F32 and quantized source mismatch")
    f32, segments = f32_segments(runs, runtime)
    kv = read(runs/CACHE_RECORD, CACHE_PIN)
    end = kv["w8_rx0_through"]
    require(kv["schema"] == "siant-layer-kv-512-2" and kv["hardware_verified"] is False
            and kv["simulated_timing"] is False and end in (255, 511)
            and (preview or end == 511), "unverified cache coverage")
    steps = 5*512+end+1
    totals = kv["totals"]
    require(totals["route_positions"] == steps == totals["pages"]*16 and totals["routes"] == 6
            and totals["compared_kv_bytes"] == steps*46080 and totals["checkpoint_bytes"] == steps*4*N,
            "cache byte totals")
    source = {item["key"]: item["layer"]["tensors"] for item in kernels["cases"]}
    results = {}
    for precision, pin in {**GREEDY, 'f32': F32_CPU}.items():
        key = "canonical-"+precision
        float_case = precision == "f32"
        tag = "799a44a" if float_case else "b049142"
        pins = floating if float_case else quantized
        report = read(runs/tag/f"ordered-greedy-512-{precision}.json", pin)
        cache = f32 if float_case else kv["cases"][key]
        schema = "siant-ordered-f32-512-1" if float_case else "siant-ordered-greedy-512-1"
        require(report["archives_sha256"] == {k: pins[p] for k, p in greedy_inputs(precision).items()},
                "greedy source")
        require(report["schema"] == schema and report["precision"] == precision and
                report["hardware_verified"] is False and report["native_comparison"] is False, "CPU scope")
        require(report["positions"] == 512 and report["selections"] == 508 and
                report["fed_back_tokens"] == 507 and report["last_selection_fed_back"] is False and
                report["elements"] == 512*N and report["checkpoint_bytes"] == 512*4*N and
                report["logits_bytes"] == 512*4*49152 and report["kv_bytes"] == 512*46080, "CPU coverage")
        require(all(report[k] == cache[k] for k in ("positions", "image_sha256", "checkpoints_sha256",
                    "logits_sha256", "kv_bytes", "keys_sha256", "values_sha256", "kv_sha256", "kv_steps_sha256")),
                "CPU and cache")
        layers = report["residual_sha256"]
        require(len(layers) == 30 and [dict(layer=i, **row) for i, row in enumerate(layers)] == cache["residual_sha256"],
                "all-layer residuals")
        if float_case:
            combined = sha(b"".join(bytes.fromhex(row[k]) for row in layers for k in ("h", "x")))
            require(combined == report["residuals_sha256"] == cache["residual_pairs_sha256"],
                    "F32 joint residuals")
        else:
            require(layers[0] == {k: source[key][k] for k in ("h", "x")}, "first-layer residuals")
        m7 = {"w4a8": "steady4x", "w8a8": "steady8x"}.get(precision)
        for name, s in cache["sessions"].items():
            count = end+1 if name == "steady8x" else 512
            require(s["positions"] == count == 16*s["pages"], "page count")
            if count == 512:
                require(all(s[k] == report[k] for k in ("checkpoints_sha256", "logits_sha256", "kv_sha256")),
                        "full KV and residuals")
        for sched in SCHEDULES:
            host = cases[key, sched]
            for k in ("input_ids", "generated_ids"):
                require(report[k+"_sha256"] == sha(json.dumps(host[k], separators=(",", ":")).encode()),
                        "ordered greedy IDs")
            require(host["image_sha256"] == report["image_sha256"] and
                    host["checkpoints_sha256"] == report["checkpoints_sha256"] and
                    report["prompt_ids"] == host["input_ids"][:5] and
                    report["last_generated_id"] == host["generated_ids"][-1], "ordered feedback")
            anchors = {a["position"]: a["kv_sha256"] for a in cache["anchors"]}
            for sample in report["samples"]:
                pos = sample["position"]
                step = host["steps"][pos]
                require(all(step[k] == sample[k] for k in ("input_id", "bytes", "logits_sha256", "sha256", "top1",
                        "top1_f32le", "top2", "top2_f32le")), "ordered position")
                if pos in anchors:
                    require(anchors[pos] == sample["kv_sha256"], "ordered KV step")
        results[key] = dict(layers=layers, digest=pin, zeros=report["negative_zero_locations"],
                            checked=report["elements"], kv=report["kv_sha256"], logits=report["logits_sha256"],
                            arm=cache["sessions"][m7]["positions"] if m7 else None, last=report["last_generated_id"])
    return dict(cases=results, inputs=ORACLE_INPUTS, cache=CACHE_PIN, totals=totals,
                f32_inputs=F32_INPUTS, f32_cache=F32_CACHE, f32_segments=segments)


def collect(evidence, info):
    runs = evidence / "runs"
    sources = Sources(runs, info)
    token = ACTIVE.set(sources)
    try:
        data = collect_sources(runs, info)
        sources.finish()
        return data
    finally:
        ACTIVE.reset(token)


def collect_sources(runs, info):
    cases, host = host_sources(runs)
    cold = cold_records(runs)
    kernels = kernel_records(runs, cases)
    runtime = runtime_records(runs, cases, info["hal"], info["wire"], info["preview"])
    return dict(info=info, keys=KEYS, host=host, qwen=qwen_results.collect(runs, file_bytes),
                kernels=kernels, ledger=digest_records(runs, cases),
                ordered=greedy_cases(runs, cases, kernels, info["preview"], runtime),
                quality=quality_records(runs, cases), sequential=sequential_records(runs, cases),
                sampling=sampling_records(runs), first=first_error(runs),
                fault=fault_records(runs), gaps=gap_records(runs, cases), pins=package_pins(runs),
                runtime=runtime,
                timing=timing_records(runs, cases, info["timing"]),
                native=native_records(runs, cases), cold=cold, fit=fit_records(runs,cold,"d40dd2a"),
                sensitivity=sensitivity_records(runs,cases), double=double_records(runs,cases),
                edge=EDGE,auto=fit_records(runs,cold,"5fe02d5"))


def render(evidence, info, template):
    payload = collect(evidence, info)
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True)
    require(template.count("@@DATA@@") == 1, "template")
    return template.replace("@@DATA@@", body.replace("<", r"\u003c")).encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--evidence", type=Path, required=True, help="directory containing runs/")
    parser.add_argument("--info", type=Path, required=True, help="revision and reviewed SHA-256 digests")
    parser.add_argument("--output", type=Path, required=True, help="new HTML file, or existing file with --check")
    parser.add_argument("--check", action="store_true", help="rebuild in memory and compare with the given file")
    args = parser.parse_args()
    template = (ROOT / "review.html.in").read_text(encoding="utf-8")
    result = render(args.evidence, read(args.info), template)
    if args.check:
        require(args.output.is_file() and not args.output.is_symlink() and result == args.output.read_bytes(),
                "different embedded report")
    else:
        with args.output.open("xb") as file:
            file.write(result)
    print("OK", args.output.name, sha(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError) as exc:
        sys.exit(f"review: {exc}")
