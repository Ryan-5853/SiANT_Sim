"""Export a synthetic benchmark report and a separate, observation-free design.

The input is the validated host report. No measurement parser, device access,
conversion to fitted data or hardware eligibility flag is provided.
"""
from collections import defaultdict
import csv
from hashlib import sha256
import json

from config import publish

FEATURES = ("arithmetic_base_cycles", "axi_bytes", "dtcm_bytes")
ARGUMENTS = tuple(f"arg{j}" for j in range(7))
READINGS = ("start", "stop", "cycles", "guard_us")
RAW = ("source", "hardware_verified", "fit_eligible", "id", "sample", "scope", "access",
       "records", "request_bytes", "op", "fmt", "flags", *ARGUMENTS, *FEATURES, "signature", *READINGS)
DESIGN = ("id", "split", "group", "count", "bytes", *FEATURES)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check_source(row):
    require(row["source"] == "synthetic_counter" and row["hardware_verified"] is False
            and row["fit_eligible"] is False, "only synthetic counters can be exported")


def integers(values):
    require(all(type(v) is int and 0 <= v < 1 << 32 for v in values), "expected unsigned benchmark fields")


def points(report):
    check_source(report)
    check_source(report["nop_sweep"])
    for name, series, total in (("core", report["cases"], 407), ("nops", report["nop_sweep"]["cases"], 5)):
        require(len(series) == total, "missing benchmark point")
        for index, item in enumerate(series):
            check_source(item)
            require(item["index"] == index and len(item["args"]) == 7 and len(item["samples"]) == 100,
                    "invalid benchmark shape")
            require(item["scope"] in ("empty", "kernel", "dsp", "traffic", "dispatch")
                    and item["access"] in ("regular", "read", "write", "copy"), "unknown benchmark scope")
            integers([item["index"], item["op"], item["fmt"], item["flags"], item["signature"],
                      *item["args"], *(item[k] for k in FEATURES)])
            if name == "nops":
                count = 1 << index
                integers([item["records"], item["request_bytes"]])
                require(item["records"] == count and item["request_bytes"] == 20 + 32 * count
                        and item["scope"] == "dispatch" and item["op"] == 0, "invalid NOP point")
            else:
                require("records" not in item and "request_bytes" not in item, "unexpected batch")
            yield f"{name}-{index}", item


def design(points):
    """Keep disjoint training/hold-out features, with no timing observations."""
    shapes = defaultdict(set)
    for _, case in points:
        if case["scope"] == "dispatch" and case["op"]:
            shapes[case["op"], case["fmt"]].add(case["arithmetic_base_cycles"])
    require(len(shapes) == 20 and all(len(s) == 3 for s in shapes.values()), "missing operator shapes")
    for name, case in points:
        row = {"id": name}
        if "records" in case:
            n = case["records"]
            row.update(group="dispatch", count=n)
            held = n in (4, 16)
        elif case["scope"] == "traffic" and case["access"] == "copy":
            # Read plus write. Do not mix memset and read/reduce slopes.
            a, d = case["axi_bytes"], case["dtcm_bytes"]
            require(bool(a) != bool(d), "copy must stay within one pool")
            row.update(group="axi" if a else "dtcm", bytes=a + d)
            held = a + d in (1024, 16384)
        elif case["scope"] == "dispatch" and case["op"]:
            op, fmt = case["op"], case["fmt"]
            row.update(group=f"op-{op}-{fmt}", **{k: case[k] for k in FEATURES})
            # Keep all three placements of the middle length together.
            held = row[FEATURES[0]] == sorted(shapes[op, fmt])[1]
        else:
            # Ignore the duplicate NOP, empty and diagnostic-only scopes.
            continue
        row["split"] = "holdout" if held else "train"
        yield row


def write_samples(path, points):
    with path.open("x", encoding="ascii", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(RAW)
        for name, case in points:
            n = case.get("records", int(case["scope"] == "dispatch"))
            common = (case["source"], "false", "false", name, case["scope"], case["access"],
                      n, 20 + 32 * n if n else 0, case["op"], case["fmt"], case["flags"],
                      *case["args"], *(case[k] for k in FEATURES), case["signature"])
            for i, sample in enumerate(case["samples"]):
                raw = tuple(sample[k] for k in READINGS)
                integers(raw)
                require(raw[2] == ((raw[1] - raw[0]) & 0xffffffff) and raw[2] == 97 + i % 11 and raw[3] == 1,
                        "unexpected synthetic count")
                out.writerow((*common[:4], i, *common[4:], *raw))


def export(report, output):
    """Publish the raw table and feature plan together in a fresh directory."""
    series = list(points(report))
    plan = list(design(series))
    require(len(plan) == 197 and len({item["group"] for item in plan}) == 23, "invalid design coverage")
    with publish(output) as folder:
        write_samples(folder / "raw.csv", series)
        with (folder / "design.csv").open("x", encoding="ascii", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=DESIGN, lineterminator="\n")
            writer.writeheader()
            writer.writerows(plan)
        raw = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        (folder / "report.json").write_text(raw, encoding="utf-8")
        files = {name: sha256((folder / name).read_bytes()).hexdigest()
                 for name in ("raw.csv", "design.csv", "report.json")}
        manifest = dict(schema_version=1, kind="siant-synthetic-bench", source="synthetic_counter",
                        hardware_verified=False, fit_eligible=False, measured_hardware=False,
                        observations=False, driver_sha256=report["build"]["driver_sha256"],
                        points=len(series), raw_rows=100 * len(series), design_rows=len(plan),
                        train=sum(row["split"] == "train" for row in plan),
                        holdout=sum(row["split"] == "holdout" for row in plan), files=files)
        (folder / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n",
                                              encoding="ascii")
    return manifest
