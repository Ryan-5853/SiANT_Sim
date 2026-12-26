"""Independent integer timing checks for external CPU cost tables."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BINARY = Path(sys.argv.pop(1)).resolve()
ROOT = Path(sys.argv.pop(1)).resolve()


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def ceildiv(value, denominator=1_000_000):
    return (value + denominator - 1) // denominator


class Costs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="CPU 系数 ", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.hardware = self.root / "lab"
        self.hardware.mkdir()
        self.cost = self.hardware / "cost table.json"
        self.count = 0
        self.ex = load(ROOT / "experiments/p1-fill.json")
        self.ex["hardware"] = "lab/hw.json"
        self.hw = load(ROOT / "hardware/lab-1.json")
        self.hw["cost"] = dict(profile="external-v0.1", file=self.cost.name)
        self.entry = dict(op=19, fmt=0, scale_ppm=2_000_001, extra_cycles=13)
        self.profile = dict(schema_version="0.1", id="calculation", source="synthetic",
                            provenance="test only", dispatch_cycles=81,
                            axi_cycles_per_byte_ppm=1_500_001, dtcm_cycles_per_byte_ppm=500_001,
                            ops=[self.entry])

    def invoke(self, expected=0, profile=None):
        self.count += 1
        self.out = self.root / f"run {self.count}"
        (self.hardware / "hw.json").write_text(json.dumps(self.hw))
        (self.root / "experiment.json").write_text(json.dumps(self.ex))
        if profile is not False:
            self.cost.write_text(json.dumps(self.profile if profile is None else profile))
        proc = subprocess.run([BINARY, "--experiment", "experiment.json", "--output", self.out],
                              cwd=self.root, text=True, capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        report = load(self.out / "result.json")
        self.assertNotIn("Traceback", proc.stderr)
        if expected:
            self.assertEqual(report["status"], "CONFIG")
            self.assertFalse((self.out / "events.jsonl").exists())
            self.assertNotIn("response_hex", report)
        else:
            self.assertEqual(report["status"], "OK")
        return report

    def test_integer_cycle_charges(self):
        run = self.invoke()
        self.assertEqual(run["sim_time_ns"], 2*173334 + ceildiv(159*10**9, 520000000))
        info = load(self.out / "manifest.json")
        self.assertEqual(info["cost_profile"], self.profile)
        self.assertNotIn(dict(op=19, fmt=0), info["cost_defaults"]["ops"])
        self.assertIn(dict(op=33, fmt=2), info["cost_defaults"]["ops"])
        self.assertFalse(info["source"]["measured_hardware"])
        cpu, = (e["cost"] for e in map(json.loads, (self.out / "events.jsonl").read_text().splitlines())
                if e["type"] == "instruction_start")
        self.assertEqual(cpu, dict(**self.entry, dispatch_cycles=81, arithmetic_base_cycles=32,
                                   axi_bytes=32, dtcm_bytes=0, arithmetic_cycles=65,
                                   traffic_cycles=49, total_cycles=159))
        fitted = dict(self.profile, source="fitted", dispatch_cycles=52,
                      axi_cycles_per_byte_ppm=1000000, dtcm_cycles_per_byte_ppm=250000, ops=[])
        self.assertEqual(self.invoke(profile=fitted)["sim_time_ns"], 346830)
        self.assertEqual(load(self.out / "manifest.json")["source"]["cpu"], "fitted")

    def test_reject(self):
        self.invoke(2, profile=False)
        for key, value in (("ops", {}), ("schema_version", 0.1), ("provenance", ""),
                           ("dispatch_cycles", False), ("source", "board"), ("dispatch_cycles", 0),
                           ("dtcm_cycles_per_byte_ppm", 0), ("axi_cycles_per_byte_ppm", 100_000_001),
                           ("ops", [self.entry, self.entry]), ("unrecognized", 0)):
            self.invoke(2, dict(self.profile, **{key: value}))
        for key, value in (("op", 4), ("op", True), ("op", 127), ("fmt", 1), ("fmt", False),
                           ("extra_cycles", -1), ("extra_cycles", 2**32), ("scale_ppm", 0),
                           ("scale_ppm", 1.5), ("scale_ppm", 100_000_001)):
            self.invoke(2, dict(self.profile, ops=[dict(self.entry, **{key: value})]))
        self.cost.write_text('{"id":"one","id":"two"}')
        self.assertIn("duplicate", self.invoke(2, profile=False)["error"])
        self.hw["cost"]["dispatch_cycles"] = 80
        self.invoke(2)

    def test_attention_end(self):
        self.ex = load(ROOT / "experiments/p7-cost-example.json")
        self.ex.update(hardware="lab/hw.json", prompt_ids=[2], forced_ids=[])
        self.hw = load(ROOT / "hardware/lab-4-external.json")
        self.hw["cost"]["file"] = self.cost.name
        baseline = dict(self.profile, dispatch_cycles=52, axi_cycles_per_byte_ppm=1_000_000,
                        dtcm_cycles_per_byte_ppm=250_000, ops=[])
        for scale, arithmetic, total in [(1_000_000, 16, 94), (6_000_000, 96, 148)]:
            ops = [] if scale == 1_000_000 else [dict(op=45, fmt=1, scale_ppm=scale, extra_cycles=0)]
            self.invoke(profile=dict(baseline, ops=ops))
            with (self.out / "events.jsonl").open() as stream:
                ends = [e["cost"] for e in map(json.loads, stream)
                        if e["type"] == "instruction_start" and e["cost"]["op"] == 45]
            self.assertEqual(len(ends), 8)  # two layers, four query heads each
            for cost in ends:
                self.assertEqual((cost["fmt"], cost["arithmetic_base_cycles"]), (1, 16))
                self.assertEqual((cost["axi_bytes"], cost["dtcm_bytes"]), (32, 40))
                self.assertEqual(cost["arithmetic_cycles"], arithmetic)
                self.assertEqual(cost["traffic_cycles"], 42)
                self.assertEqual(cost["total_cycles"], total)

    def test_decoder(self):
        self.ex = load(ROOT / "experiments/p7-cost-example.json")
        self.ex.update(hardware="lab/hw.json", prompt_ids=[2], forced_ids=[])
        self.hw = load(ROOT / "hardware/lab-4-external.json")
        self.hw["cost"]["file"] = str(self.cost)
        self.profile = load(ROOT / "hardware/cost/synthetic-example.json")
        run = self.invoke()
        self.assertTrue(run["numeric_valid"])
        self.assertNotIn(str(self.root), (self.out / "manifest.json").read_text())
        seen = set()
        factors = {(r["op"], r["fmt"]): r for r in self.profile["ops"]}
        with (self.out / "events.jsonl").open() as src:
            for event in map(json.loads, src):
                if event["type"] != "instruction_start":
                    continue
                cost = event["cost"]
                pair = cost["op"], cost["fmt"]
                seen.add(pair)
                factor = factors.get(pair, {})
                arithmetic = ceildiv(cost["arithmetic_base_cycles"] * factor.get("scale_ppm", 1_000_000))
                traffic = (ceildiv(cost["axi_bytes"] * self.profile["axi_cycles_per_byte_ppm"])
                           + ceildiv(cost["dtcm_bytes"] * self.profile["dtcm_cycles_per_byte_ppm"]))
                total = 57 + max(arithmetic, traffic) + factor.get("extra_cycles", 0)
                self.assertEqual(event["cycles"], total)
                self.assertEqual(event["end_ns"] - event["start_ns"], ceildiv(total*10**9, 520000000))
        self.assertTrue({(33, 2), (38, 1), (20, 0), (4, 0)}.issubset(seen))
        self.hw["cost"] = dict(profile="synthetic-v0.1", dispatch_cycles=52)
        baseline = self.invoke()
        self.assertNotEqual(baseline["sim_time_ns"], run["sim_time_ns"])
        for direction in ("request_hex", "response_hex"):
            self.assertEqual([b[direction] for b in baseline["batches"]], [b[direction] for b in run["batches"]])


if __name__ == "__main__":
    unittest.main()
