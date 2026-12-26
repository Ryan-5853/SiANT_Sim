"""Cross-check the paired sweep matrix and optionally run an actual W8A8 pair."""
import csv
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HERE = ROOT / "tools/experiments"
sys.path.insert(0, str(HERE))
import paired_sweep as sweep
from design_sweep import inputs

SIMULATOR = Path(sys.argv.pop(1)).resolve()
IMAGES = Path(sys.argv.pop(1)).resolve()


def expected():
    with (Path(__file__).with_name("paired_w8_reference.csv")).open(
            encoding="utf-8", newline="") as fd:
        return list(csv.DictReader(fd))


class Sweep(unittest.TestCase):
    def matrix(self):
        self.assertEqual(len(sweep.ORIGINAL), 43)
        for scope, counts in (("smoke", (1, 0, 2)), ("core", (9, 2, 20)), ("extended", (24, 5, 53))):
            pairs, anchors, points = sweep.plan(scope)
            self.assertEqual((len(pairs), len(anchors), len(points)), counts)
            self.assertEqual(len({p.key for p in points}), counts[2])
            for a, b in pairs:
                ca, cb = asdict(a), asdict(b)
                self.assertNotEqual(ca.pop("key"), cb.pop("key"))
                self.assertEqual(ca.pop("schedule"), "pipeline")
                self.assertEqual(cb.pop("schedule"), "paired")
                self.assertEqual(ca, cb)
                self.assertIn(a.nodes, (2, 4))
                self.assertEqual(a.per_node, 2)
                self.assertGreaterEqual(a.windows, 2 * a.nodes)
            for item in anchors:
                self.assertEqual(item.nodes, 8)
                self.assertEqual(item.schedule, "pipeline")
                self.assertEqual(item, sweep.ORIGINAL[item.key])
        paired = [b for a, b in pairs]
        self.assertEqual({p.windows for p in paired}, {4, 8, 16})
        self.assertEqual({p.window_bytes for p in paired}, {32768, 49152, 65536})
        self.assertEqual({p.ddr for p in paired}, {i * 1000000 for i in (80, 160, 320, 640, 1280)})
        self.assertEqual({p.data for p in paired}, {i * 1000000 for i in (32, 64, 128, 256)})
        for n in (2, 4):
            self.assertEqual({p.norm for p in paired if p.nodes == n},
                             {"stream", "distributed", "resident"})
            self.assertEqual({p.baud for p in paired if p.nodes == n}, {3000000, 6000000})
        self.assertTrue(all(p.window_bytes == 32768 for p in paired
                            if p.nodes == 2 and p.norm == "resident"))
        self.assertEqual(len([p for p in points if p.key in sweep.ORIGINAL]), 20)
        fixed = expected()
        self.assertEqual([row["key"] for row in fixed], [p.key for p in points])
        for point, row in zip(points, fixed, strict=True):
            self.assertEqual((point.schedule, point.norm), (row["schedule"], row["norm"]))
            self.assertEqual((point.nodes, point.windows, point.window_bytes, point.baud,
                              point.data, point.ddr),
                             tuple(int(row[k]) for k in ("nodes", "windows", "window_bytes",
                                                         "baud", "data_Bps", "ddr_peak_Bps")))
            self.assertRegex(row["ledger_sha256"], r"^[0-9a-f]{64}$")
            self.assertLess(int(row["ttft_ns"]), int(row["sim_time_ns"]))
            self.assertLessEqual(int(row["peak_axi_bytes"]), 256 * 1024)
        with self.assertRaises(ValueError):
            sweep.plan("unknown")

    def command(self, folder, *args, code=0):
        p = subprocess.run([sys.executable, "-B", HERE / "paired_sweep.py",
                            "--output", folder, *args], cwd=folder.parent, capture_output=True,
                           text=True, timeout=1800)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)

    def invalid(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            target = Path(tmp) / "not created"
            self.command(target, "--jobs", "5", code=2)
            self.command(target, "--audit", code=2)
            self.command(target, "--scope", "extended", code=2)
            self.assertFalse(target.exists())

    def evidence(self):
        # This test takes the 53- and 43-design directories instead of
        # simulator and model arguments. Both sources stay read-only.
        directory, old = SIMULATOR, IMAGES
        self.command(directory, "--audit", "--baseline", old)
        data = json.loads((directory / "paired.json").read_text(encoding="utf-8"))
        self.assertEqual((data["designs"], data["pairs"], data["legacy_verified"]), (53, 24, 43))
        self.assertEqual(data["numeric_elements"], 53 * 8 * 147072)
        self.assertEqual(len(data["legacy_matched"]), 20)
        self.assertFalse(data["measured_hardware"])
        with (directory / "metrics.csv").open(encoding="utf-8", newline="") as src:
            rows = list(csv.DictReader(src))
        for fixed, row, index in zip(expected(), rows, data["results"], strict=True):
            self.assertEqual(index["key"], row["key"])
            row["ledger_sha256"] = index["ledger_sha256"]
            self.assertEqual({key: row[key] for key in fixed}, fixed)

    def assets(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="paired scan ") as tmp:
            folder = Path(tmp) / "two designs"
            command = ["--scope", "smoke", "--simulator", SIMULATOR, "--images", IMAGES]
            self.command(folder, *command)
            self.command(folder, "--audit")
            self.command(folder, *command, code=2)
            # A spare-window count does not add a third owner. Also test
            # the actual AXI rejection behind the two-node 32 KiB controls.
            invalid = (
                sweep.Case("bad-owner", "scale", nodes=8, windows=16, schedule="paired"),
                sweep.Case("bad-count", "window", nodes=4, windows=4, schedule="paired"),
                sweep.Case("bad-pool", "residency", nodes=2, norm="resident", schedule="paired"),
            )
            for case in invalid:
                target = Path(tmp) / case.key
                target.mkdir()
                hw, ex = inputs(case, IMAGES / "w8a8/manifest.json", target)
                (target / "hardware.json").write_text(json.dumps(hw), encoding="utf-8")
                (target / "experiment.json").write_text(json.dumps(ex), encoding="utf-8")
                outcome = subprocess.run([SIMULATOR, "--experiment", "experiment.json",
                                          "--output", "run"], cwd=target, timeout=180,
                                         text=True, capture_output=True)
                self.assertEqual(outcome.returncode, 2, outcome.stdout + outcome.stderr)
                result = json.loads((target / "run/result.json").read_text(encoding="utf-8"))
                self.assertEqual(result["status"], "CONFIG")
                if case.key == "bad-pool":
                    self.assertIn("pool", result["error"])
            report = json.loads((folder / "paired.json").read_text(encoding="utf-8"))
            self.assertFalse(report["measured_hardware"])
            self.assertEqual(report["precision"], "w8a8")
            self.assertEqual(report["generated_ids"], [260, 3575, 282, 260])
            self.assertEqual(report["numeric_elements"], 2 * 8 * 147072)
            self.assertEqual(report["legacy_verified"], 0)
            self.assertEqual(report["pairs"], 1)
            comparison = report["comparisons"][0]
            with (folder / "metrics.csv").open(encoding="utf-8", newline="") as src:
                original, paired = list(csv.DictReader(src))
            self.assertEqual(comparison["pipeline"], original["key"])
            self.assertEqual(comparison["paired"], paired["key"])
            for key in ("weight_read_bytes", "macs", "norm_read_bytes", "numeric_elements"):
                self.assertEqual(original[key], paired[key], key)
            for counter, delta in (("sim_time_ns", "elapsed_reduction_ns"),
                                   ("mcu_request_frames", "mcu_requests_saved"),
                                   ("batch_count", "batches_saved")):
                saved = int(original[counter]) - int(paired[counter])
                self.assertGreater(saved, 0)
                self.assertEqual(comparison[delta], saved)
            self.assertEqual(int(original["sim_time_ns"]), 14844456270)
            self.assertEqual(int(paired["sim_time_ns"]), 12053209182)
            for target in (folder / "metrics.csv", folder / "comparisons.csv",
                           folder / paired["key"] / "run" / "summary.json",
                           folder / original["key"] / "run" / "reference-check.json"):
                old = target.read_bytes()
                target.write_bytes(old + b" ")
                self.command(folder, "--audit", code=2)
                target.write_bytes(old)
            self.command(folder, "--audit")


if __name__ == "__main__":
    unittest.main()
