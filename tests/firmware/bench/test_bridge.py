"""Exercise the P7 observation contract with design features, never clock readings."""
from collections import Counter
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tools/calibration"))
sys.path.insert(0, str(ROOT / "tools/firmware"))
import bench_data
import fit
from config import Invalid


def rejected(action, *args):
    try:
        action(*args)
    except (ValueError, Invalid):
        return
    raise AssertionError(f"expected refusal by {action.__name__}")


def formula(row):
    # Pure integer formula, independent of raw samples or summary statistics.
    # There are no device identifiers or measured-mode options in this test.
    group = row["group"]
    if group == "dispatch":
        return row["count"] * 53
    if group in ("axi", "dtcm"):
        divisor = 4 if group == "axi" else 8
        return (row["bytes"] + divisor - 1) // divisor
    op, fmt = fit.OPS[group]
    compute = row["arithmetic_base_cycles"] * (16 + op % 3)
    traffic = (row["axi_bytes"] + 3) // 4 + (row["dtcm_bytes"] + 7) // 8
    return 53 + max(compute, traffic) + 7 * fmt + 5


def exercise_design(design):
    table = csv.DictReader(io.StringIO(design.decode("ascii")))
    assert table.fieldnames == ["id", "split", "group", "count", "bytes", *fit.FEATURES]
    samples = []
    for r in table:
        row = {k: (v if k in ("id", "split", "group") else int(v)) for k, v in r.items() if v}
        row.update(unit="cycles", observed=formula(row))
        samples.append(row)
    assert Counter(r["split"] for r in samples) == {"train": 131, "holdout": 66}
    assert {r["id"] for r in samples if r["group"] == "dispatch"} == {f"nops-{i}" for i in range(5)}
    doc = dict(schema_version=1, kind="siant-observations-v1", id="fw-layout-formula",
               source="synthetic", measured_hardware=False, samples=samples,
               provenance="Analytic test equations only. No raw benchmark readings.",
               conditions=dict(board="synthetic-H723", firmware="design-only", clock_hz=520000000,
                               compiler="not-applicable", cache="no-hardware"))
    results = fit.fit(fit.encoded(doc))
    profile = json.loads(results["profile.json"])
    report = json.loads(results["calibration.json"])
    assert report["source"] == profile["source"] == "synthetic" and report["measured_hardware"] is False
    assert len(report["groups"]) == 23 and not report["links"]
    assert profile["dispatch_cycles"] == 53
    assert (profile["axi_cycles_per_byte_ppm"], profile["dtcm_cycles_per_byte_ppm"]) == (250000, 125000)
    ops = sorted((op, fmt) for op, fmt in fit.TARGETS if 32 <= op <= 46)
    assert len(ops) == 20 and profile["ops"] == [
        dict(op=op, fmt=fmt, scale_ppm=(16 + op % 3) * 1000000, extra_cycles=7 * fmt + 5) for op, fmt in ops]
    rows = list(csv.DictReader(io.StringIO(results["samples.csv"].decode("ascii"))))
    assert len(rows) == len(samples) and all(int(r["error"]) == 0 for r in rows)
    # A single batch length cannot estimate per-record dispatch, and there
    # must be no duplicate design point on both sides of the split.
    missing = [r for r in samples if r.get("count", 1) == 1]
    rejected(fit.fit, fit.encoded(dict(doc, samples=missing)))
    trap = dict(samples[-1], id="duplicate-point", split="holdout" if samples[-1]["split"] == "train" else "train")
    rejected(fit.fit, fit.encoded(dict(doc, samples=samples + [trap])))
    rejected(fit.fit, fit.encoded(dict(doc, source="measured", measured_hardware=True)))


def exercise_export(driver, folder):
    script = HERE / "report.py"
    command = [sys.executable, str(script), str(driver), "--export", str(folder), "--summary"]
    result = json.loads(subprocess.check_output(command, timeout=90))
    metadata = json.loads((folder / "manifest.json").read_bytes())
    assert result["export"] == metadata and "cases" not in result
    assert metadata["source"] == "synthetic_counter" and metadata["raw_rows"] == 41200
    assert not any(metadata[k] for k in ("fit_eligible", "hardware_verified", "measured_hardware", "observations"))
    assert metadata["driver_sha256"] == sha256(driver.read_bytes()).hexdigest()
    for name, digest in metadata["files"].items():
        raw = (folder / name).read_bytes()
        assert sha256(raw).hexdigest() == digest
        rejected(fit.fit, raw)
    rejected(fit.fit, (folder / "manifest.json").read_bytes())
    report = json.loads((folder / "report.json").read_bytes())
    points = dict(bench_data.points(report))
    totals = Counter()
    with (folder / "raw.csv").open(encoding="ascii", newline="") as f:
        for row in csv.DictReader(f):
            name = row["id"]
            case = points[name]
            sample = case["samples"][totals[name]]
            assert row["source"] == "synthetic_counter" and row["fit_eligible"] == row["hardware_verified"] == "false"
            assert row["scope"] == case["scope"] and int(row["sample"]) == totals[name]
            assert all(int(row[k]) == sample[k] for k in ("start", "stop", "cycles", "guard_us"))
            assert all(int(row[k]) == case[k] for k in ("signature", "op", "fmt", "flags", *fit.FEATURES))
            assert [int(row[f"arg{i}"]) for i in range(7)] == case["args"]
            totals[name] += 1
    assert len(totals) == 412 and set(totals.values()) == {100}
    exercise_design((folder / "design.csv").read_bytes())
    rejected(bench_data.export, report, folder)
    assert json.loads((folder / "manifest.json").read_bytes()) == metadata
    bad = folder.parent / "bad"
    for target, field, value in ((report, "source", "measured"), (report["cases"][0], "fit_eligible", True),
                                 (report["nop_sweep"], "hardware_verified", True),
                                 (report["nop_sweep"]["cases"][-1], "records", 17),
                                 (report["cases"][2], "access", "=invalid"),
                                 (report["cases"][0]["samples"][0], "cycles", 0)):
        original = target[field]
        target[field] = value
        rejected(bench_data.export, report, bad)
        target[field] = original
        assert not bad.exists()
    print(json.dumps(metadata, sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: test_bridge.py BENCH_DRIVER")
    with TemporaryDirectory(prefix="siant-bench-bridge-") as tmp:
        exercise_export(Path(sys.argv[1]).resolve(), Path(tmp) / "raw")
