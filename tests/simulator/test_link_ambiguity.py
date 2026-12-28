"""P7 integer link identifiability with synthetic observations only."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/calibration"))
import fit
import link_ambiguity as ambiguity
import trace_audit as trace

SAMPLE = ROOT/"configs/calibration/synthetic.json"


def rows(sizes, rate=64000000, fixed=2000, turn=500, split="train"):
    return [dict(id=f"rounded-{split}-{c}-{x}", group="data", split=split, unit="ns",
                 bytes=x, change=c, observed=fixed+c*turn+(x*10**9+rate-1)//rate)
            for c in (0, 1) for x in sizes]


def observations(data):
    doc = json.loads(SAMPLE.read_bytes())
    doc["samples"] = [r for r in doc["samples"] if r["group"] != "data"] + data
    return fit.encoded(doc)


def check(data):
    raw = observations(data)
    return ambiguity.diagnose(raw, fit.fit(raw)["calibration.json"])["links"]["data"]


class Ambiguity(unittest.TestCase):
    def test_standard_report_and_cli(self):
        raw = SAMPLE.read_bytes()
        report = fit.fit(raw)["calibration.json"]
        result = ambiguity.diagnose(raw, report)
        self.assertEqual(result["calibration_sha256"],
                         "14ff2312d02427124c4617d40119acf6d543169d252b3c9b0dfe6178f2009afe")
        self.assertEqual(result["observations_sha256"], fit.digest(raw))
        self.assertFalse(result["measured_hardware"])
        self.assertEqual(result["source"], "synthetic")
        self.assertEqual(set(result["links"]), {"control", "data", "ddr"})
        for name, count in (("control", 39063), ("data", 9766), ("ddr", 244140)):
            link = result["links"][name]
            self.assertEqual((link["count"], link["status"], link["worst_abs_error_ns"]), (count, "exact", 6))
            self.assertEqual(len(link["holdout"]), 4)
            for r in link["holdout"]:
                self.assertEqual(r["min_ns"], r["max_ns"])
                self.assertEqual(r["min_ns"], r["predicted_ns"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"original report.json"
            command = [sys.executable, "-B", ambiguity.__file__, "--observations", SAMPLE, "--report", path]
            for payload in (report, report+b" ", report.replace(b"100000000", b"99999999")):
                path.write_bytes(payload)
                run = subprocess.run(command, cwd=tmp, capture_output=True, timeout=15)
                self.assertEqual(run.returncode, 0 if payload == report else 2)
                self.assertEqual(run.stdout, fit.encoded(result) if payload == report else b"")
                self.assertEqual(path.read_bytes(), payload)
                self.assertEqual(list(Path(tmp).iterdir()), [path])
        with self.assertRaisesRegex(ValueError, "current fit"):
            ambiguity.diagnose(raw+b"\n", report)

    def test_exhaustive_holdout(self):
        for sizes, rate, count, low, high in (
                ((32, 64, 2048, 4095), 64000000, 1376, 1025995, 1026026),
                ((32, 64, 4095, 8192), 52000000, 153, 1262305, 1262308),
                ((32, 64, 4095, 4097), 16250000, 5, 4034984, 4034985),
                ((1, 65536, 1 << 28), 320000000, 1, 12797, 12797)):
            with self.subTest(rate=rate):
                train = rows(sizes, rate)
                length = 3455 if count == 1 else 65536
                held = rows((length,), rate, split="holdout")
                result = check(train+held)
                self.assertEqual(result["status"], "exact")
                # Independent exhaustive sweep over plausible integer rates.
                swept = trace.compatible_rates(train)
                self.assertEqual(swept["count"], count)
                self.assertEqual((result["count"], result["ranges"]), (count, swept["ranges"]))
                for r in result["holdout"]:
                    possible = set()
                    for interval in swept["ranges"]:
                        for speed in range(interval["min_Bps"], interval["max_Bps"]+1):
                            delay = interval["setup_ns"] + r["change"]*interval["turnaround_ns"]
                            possible.add(delay+(length*10**9+speed-1)//speed)
                    shift = 500*r["change"]
                    self.assertEqual((min(possible), max(possible)), (low+shift, high+shift))
                    self.assertEqual((r["min_ns"], r["max_ns"]), (min(possible), max(possible)))
                    self.assertIn(r["predicted_ns"], possible)
                    self.assertEqual(r["worst_abs_error_ns"], max(abs(t-r["observed_ns"]) for t in possible))
                    if count == 1376:
                        self.assertNotIn(1026005+shift, possible)  # bounds do not imply a filled interval

    def test_blind_split(self):
        train = rows((32, 64, 2048, 4095))
        held = rows((65536,), split="holdout")
        with self.assertRaisesRegex(ValueError, "training rows only"):
            ambiguity.training_ranges(train+held)
        initial = check(train+held)
        self.assertEqual(initial["worst_abs_error_ns"], 26)
        changed = check((train+[dict(r, observed=r["observed"]+10) for r in held])[::-1])
        self.assertEqual(changed["ranges"], initial["ranges"])
        self.assertEqual(changed["count"], initial["count"])
        self.assertEqual(changed["worst_abs_error_ns"], 16)
        for a, b in zip(initial["holdout"], changed["holdout"]):
            for key in ("id", "predicted_ns", "min_ns", "max_ns"):
                self.assertEqual(a[key], b[key])
        with self.assertRaisesRegex(ValueError, "holdout overlap"):
            check(train+rows((32,), split="holdout"))

    def test_noise_and_insufficient_span(self):
        train = rows((32, 64, 2048, 4095))
        conflicting = train + [dict(train[0], id="repeat", observed=train[0]["observed"]+1)]
        narrow = train[:4] + rows((128, 129, 136, 137))[4:]
        for data, status, count in ((conflicting, "no_exact", 0), (narrow, "incomplete", None)):
            link = check(data+rows((65536,), split="holdout"))
            self.assertEqual((link["status"], link["count"], link["ranges"]), (status, count, []))
            self.assertIsNone(link["worst_abs_error_ns"])
            for held in link["holdout"]:
                self.assertGreater(held["predicted_ns"], 0)
                for key in ("min_ns", "max_ns", "worst_abs_error_ns"):
                    self.assertIsNone(held[key])

    def test_omitted_links_and_long_duration(self):
        doc = json.loads(SAMPLE.read_bytes())
        doc["samples"] = [r for r in doc["samples"] if r["group"] not in fit.LINKS]
        raw = fit.encoded(doc)
        self.assertEqual(ambiguity.diagnose(raw, fit.fit(raw)["calibration.json"])["links"], {})
        # Large predicted times still have exact integer units when the
        # observation at the unseen length differs drastically from the model.
        slow = rows((1, 4096), 1, 3, 2)
        held = rows((1 << 28,), split="holdout")
        link = check(slow+held)
        self.assertEqual(link["count"], 1)
        for row in link["holdout"]:
            prediction = (1 << 28)*10**9+3+2*row["change"]
            self.assertEqual(row["min_ns"], prediction)
            self.assertEqual(row["max_ns"], prediction)
            self.assertEqual(row["worst_abs_error_ns"], prediction-row["observed_ns"])

    def test_inclusive_boundaries(self):
        # Exactly a 2:1 span. Both fixed terms may reach U32 independently.
        equal = rows((4, 5, 8), fixed=fit.U32, turn=fit.U32)
        link = check(equal+rows((10,), fixed=fit.U32, turn=fit.U32, split="holdout"))
        self.assertEqual(link["ranges"], [dict(min_Bps=64000000, max_Bps=64102564,
                                                setup_ns=fit.U32, turnaround_ns=fit.U32)])
        # A single tick on a short transfer has no rate ceiling below U32.
        fast = rows((1, 4, 5, 1 << 28), fit.U32, 0, 0)
        self.assertEqual(ambiguity.training_ranges(fast),
                         [dict(min_Bps=4294967228, max_Bps=fit.U32, setup_ns=0, turnaround_ns=0)])


if __name__ == "__main__":
    unittest.main()
