"""End-to-end test for synthetic calibration and explicit simulation overlays."""
import argparse
import copy
import csv
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/calibration"))
import fit
from attach import materialize
from siant_image import read_json, require

SOURCE = ROOT/"configs/calibration/synthetic.json"
BASE = ROOT/"configs/hardware/lab-4.json"


def rejects(fn, *args):
    try:
        fn(*args)
    except (OSError, ValueError):
        return
    raise AssertionError("accepted invalid observations or evidence")


def exercise():
    raw = SOURCE.read_bytes()
    assets = fit.fit(raw)
    doc = read_json(raw)
    profile = read_json(assets["profile.json"])
    results = read_json(assets["calibration.json"])
    # Exact values from the original Python 3.10 synthetic fixture. Summing
    # ratios with compensation moves both held-out means up one binary64 ULP.
    holdout = {g["key"]: g["holdout"]["mape"] for g in results["groups"]}
    require(holdout["data"].hex() == "0x1.6b3e11ac98196p-11" and
            holdout["op-45-1"].hex() == "0x1.2f2948d8982b9p-8", "changed MAPE reduction")
    require(fit.digest(assets["calibration.json"]) ==
            "14ff2312d02427124c4617d40119acf6d543169d252b3c9b0dfe6178f2009afe",
            "changed synthetic report")
    require(results["observations_sha256"] == fit.digest(raw)
            and results["profile_sha256"] == fit.digest(assets["profile.json"])
            and results["samples_sha256"] == fit.digest(assets["samples.csv"]), "broken evidence")
    require(profile["dispatch_cycles"] == 53 and profile["axi_cycles_per_byte_ppm"] == 1250000
            and profile["dtcm_cycles_per_byte_ppm"] == 375000 and profile["source"] == "synthetic"
            and results["measured_hardware"] is False, "wrong CPU estimates")
    require(profile["ops"] == [dict(op=33, fmt=1, scale_ppm=2000000, extra_cycles=14),
                              dict(op=33, fmt=2, scale_ppm=1250000, extra_cycles=19),
                              dict(op=45, fmt=1, scale_ppm=6000000, extra_cycles=0)], "instruction estimates")
    for k, b, s, t in (("data", 50000000, 1900, 300), ("ddr", 250000000, 160, 70),
                       ("control", 100000000, 1300, 0)):
        require(results["links"][k] == dict(bandwidth_Bps=b, setup_ns=s, turnaround_ns=t), "link estimates")
    rows = list(csv.DictReader(io.StringIO(assets["samples.csv"].decode("ascii"))))
    require(len(rows) == len(doc["samples"]) == 74 and len(results["groups"]) == 9 and
            sum(g["holdout"]["count"] for g in results["groups"]) == 27, "sample census")
    require(all(int(r["error"]) == int(r["predicted"])-int(r["observed"]) for r in rows) and
            all(g["train"]["mae"] == 0 and g["holdout"]["mae"] > 0 for g in results["groups"]), "residuals")
    # The fit sorts each split by sample ID before producing its CSV and
    # reducing errors. Input serialization changes only the source digest.
    reversed_doc = dict(doc, samples=doc["samples"][::-1])
    reordered = fit.fit(fit.encoded(reversed_doc))
    require(assets["samples.csv"] == reordered["samples.csv"] and
            results["groups"] == read_json(reordered["calibration.json"])["groups"],
            "sample order changed metrics")
    # Reversing sample order and perturbing every holdout point cannot move the fitted parameters.
    other = copy.deepcopy(doc)
    other["samples"].reverse()
    for r in other["samples"]:
        if r["split"] == "holdout":
            r["observed"] += 100000
    again = fit.fit(fit.encoded(other))
    require(assets["profile.json"] == again["profile.json"]
            and results["links"] == read_json(again["calibration.json"])["links"]
            and assets["samples.csv"] != again["samples.csv"], "holdout leaked into fitting")
    measured = dict(doc, source="measured", measured_hardware=True,
                    conditions=dict(doc["conditions"], firmware="1"*64))
    # This temporary in-memory example checks schema behavior only.
    require(read_json(fit.fit(fit.encoded(measured))["profile.json"])["source"] == "fitted", "source label")
    for data in (dict(doc, measured_hardware=True), dict(doc, source="measured"),
                 dict(doc, samples=doc["samples"][:-4]), dict(doc, fit_eligible=False),
                 {"source": "synthetic_counter", "fit_eligible": False, "cases": []}):
        rejects(fit.fit, fit.encoded(data))
    rejects(fit.fit, raw.replace(b'"schema_version":', b'"schema_version": 1, "schema_version":'))
    for sentinel in (dict(id="s002"), dict(id="=expression"), dict(split="test"), dict(unit="ns"),
                     dict(count=True), dict(count=17), dict(count=3), dict(group="op-99-5"),
                     dict(group=1), dict(observed=0), dict(observed=10.0), dict(observed=1 << 32)):
        corrupted = copy.deepcopy(doc)
        corrupted["samples"][0].update(sentinel)
        rejects(fit.fit, fit.encoded(corrupted))
    for key, updates in (("op-33-1", dict(arithmetic_base_cycles=1, axi_bytes=50000)),
                         ("data", dict(change=1)), ("axi", dict(bytes=16))):
        corrupted = copy.deepcopy(doc)
        for r in corrupted["samples"]:
            if r["group"] == key and r["split"] == "train":
                r.update(updates)
        rejects(fit.fit, fit.encoded(corrupted))
    return profile


def simulate(root, binary, profile):
    evidence = root/"fit"
    hw = root/"scenario"
    fit.publish(SOURCE, evidence)
    rejects(fit.publish, SOURCE, evidence)
    overlay = materialize(BASE, SOURCE, evidence, hw)
    require(not overlay["measured_system"] and not overlay["default_links"] and
            overlay["adjusted_op_fmt"] == [[33, 1], [33, 2], [45, 1]], "overlay coverage")
    spec = read_json((ROOT/"configs/experiments/p7-cost-example.json").read_bytes())
    spec.update(hardware="scenario/hardware.json", prompt_ids=[2], forced_ids=[])
    cfg = root/"experiment.json"
    cfg.write_bytes(fit.encoded(spec))
    out = root/"sim"
    subprocess.run([binary, "--experiment", cfg, "--output", out], check=True, timeout=80)
    info = read_json((out/"manifest.json").read_bytes())
    require(info["cost_profile"] == profile and not info["source"]["measured_hardware"]
            and info["source"]["cpu"] == "synthetic", "simulation attribution")
    run = read_json((out/"result.json").read_bytes())
    require(run["status"] == "OK" and run["numeric_valid"] is True, "decoder result")
    verified = set()
    with (out/"events.jsonl").open("rb") as fp:
        for event in map(json.loads, fp):
            if event["type"] != "instruction_start":
                continue
            c = event["cost"]
            op = c["op"], c["fmt"]
            scale, extra = {(33, 2): (1250000, 19), (45, 1): (6000000, 0),
                            (33, 1): (2000000, 14)}.get(op, (1000000, 0))
            arithmetic = (c["arithmetic_base_cycles"]*scale+999999)//1000000
            traffic = (c["axi_bytes"]*5+3)//4 + (c["dtcm_bytes"]*3+7)//8
            require(event["cycles"] == 53+max(arithmetic, traffic)+extra, "wrong instruction cost")
            verified.add(op)
    require({(33, 2), (45, 1), (4, 0)} <= verified, "missing trace coverage")
    bad = dict(read_json(BASE.read_bytes()))
    bad["mcu"]["clock_hz"] = 550000000
    (root/"clock.json").write_bytes(fit.encoded(bad))
    rejects(materialize, root/"clock.json", SOURCE, evidence, root/"bad")
    # Keep valid JSON and canonical formatting. Changing either mean by
    # exactly one representable value must still prevent publication.
    report = evidence/"calibration.json"
    original = report.read_bytes()
    for key in ("data", "op-45-1"):
        changed = read_json(original)
        row = next(g["holdout"] for g in changed["groups"] if g["key"] == key)
        row["mape"] = math.nextafter(row["mape"], math.inf)
        report.write_bytes(fit.encoded(changed))
        rejects(materialize, BASE, SOURCE, evidence, root/"bad")
        require(not (root/"bad").exists(), "published a modified MAPE")
        report.write_bytes(original)
    for name in ("samples.csv", "profile.json", "calibration.json"):
        path = evidence/name
        original = path.read_bytes()
        path.write_bytes(original+b" ")
        rejects(materialize, BASE, SOURCE, evidence, root/"bad")
        require(not (root/"bad").exists(), "published invalid scenario")
        path.write_bytes(original)
    print("calibration, blind observations, profile mismatch and simulated Tiny execution passed")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--simulator", type=Path, required=True)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        simulate(Path(tmp), args.simulator.resolve(), exercise())
