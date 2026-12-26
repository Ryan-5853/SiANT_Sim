"""Offline P3 validation against row-wise arithmetic and independent interval checks."""

import itertools
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

SIM = Path(sys.argv.pop(1))
EXPERIMENT = Path(sys.argv.pop(1))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Cluster(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="四节点 W8A8 ", dir=Path.cwd())
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.ex = load(EXPERIMENT)
        self.hw = load(EXPERIMENT.parent / self.ex["hardware"])
        self.index = 0

    def run_model(self, *, standard=False, code=0, **overrides):
        self.index += 1
        self.output = self.root / str(self.index)
        source = EXPERIMENT
        if not standard:
            source = self.root / "experiment.json"
            source.write_text(json.dumps(dict(self.ex, hardware="hw.json", **overrides)))
            (self.root / "hw.json").write_text(json.dumps(self.hw))
        proc = subprocess.run([SIM, "--experiment", source, "--output", self.output],
                              cwd=self.root, timeout=100, text=True, capture_output=True)
        self.assertEqual(proc.returncode, code, proc.stderr)
        result = load(self.output / "result.json")
        if code == 0:
            self.assertEqual(result["status"], "OK")
            traced = overrides.get("trace", self.ex["trace"])
            self.assertEqual((self.output / "events.jsonl").exists(), traced)
            self.assertEqual((self.output / "trace.json").exists(), traced)
            self.assertTrue((self.output / "plan.json").exists())
        else:
            self.assertTrue(proc.stderr.strip())
        return result

    def numbers(self, run):
        m, p = run["rows"], run["node_count"]
        self.assertTrue(run["numeric_valid"] and run["numeric_checked"])
        self.assertEqual(run["partial_i32"], [2048 * (3 * (i % 5 - 2) + 2) for i in range(m)])
        values = [128 * (3 * (i % 5 - 2) + 2) * (1 + i % 7) for i in range(m)]
        self.assertEqual(run["output_f32"], values)
        self.assertEqual(bytes.fromhex(run["output_hex"]), struct.pack(f"<{m}f", *values))
        self.assertEqual(run["macs"], m * 4096)
        for lane in ("ddr", "data"):
            self.assertEqual(run[lane + "_read_bytes"], m * 4100 + p * 4100)
            self.assertEqual(run[lane + "_write_bytes"], m * 4)
        self.assertLessEqual(run["ddr_busy_ns"], run["sim_time_ns"])
        self.assertLessEqual(run["control_busy_ns"], run["sim_time_ns"])
        for i, node in enumerate(run["nodes"]):
            first, last = i * m // p, (i + 1) * m // p
            self.assertEqual((node["first_row"], node["rows"]), (first, last - first))
            self.assertEqual(node["macs"], (last - first) * 4096)
            self.assertLessEqual(node["overlap_ns"], node["dma_busy_ns"])
            self.assertLessEqual(node["overlap_ns"], node["compute_busy_ns"])
            self.assertLessEqual(node["axi_high_water_bytes"], self.hw["mcu"]["axi_pool_bytes"])

    def timeline(self):
        run = self.run_model(standard=True)
        self.numbers(run)
        self.assertEqual(run["output_f32"][:5], [-512, -256, 768, 2560, 5120])
        self.assertEqual(run["output_f32"][-1], -512)
        for key, value in {"mcu_request_frames": 272, "mcu_response_frames": 272,
                           "control_request_frames": 276, "control_response_frames": 276,
                           "mcu_instructions": 784, "command_bytes": 44672,
                           "control_bytes": 28704, "gemv_calls": 256}.items():
            self.assertEqual(run[key], value, key)
        self.assertGreater(run["overlap_ns"], 0)
        self.assertGreater(run["wait_ns"], 0)
        self.assertGreater(run["ddr_wait_ns"], 0)
        for node in run["nodes"]:
            self.assertEqual(node["peak_axi_bytes"], 143392)
            self.assertEqual(node["peak_dtcm_bytes"], 4096)
        events = [json.loads(line) for line in (self.output / "events.jsonl").read_text().splitlines()]
        self.assertEqual([e["time_ns"] for e in events], sorted(e["time_ns"] for e in events))
        self.assertEqual(events[-1]["time_ns"], run["sim_time_ns"])
        slots = defaultdict(list)
        for event in events:
            if event["type"] in ("transfer_start", "request_start", "response_start",
                                 "instruction_start"):
                name = event["resource"]
                lane = (name, None if name in ("control", "ddr") else event["node"])
                slots[lane].append((event["start_ns"], event["end_ns"], event["ready_ns"]))
                if event.get("op") == "GEMV.I8":
                    self.assertEqual(event["end_ns"] - event["start_ns"], 252162)
        for timeline in slots.values():
            for (_, end, _), (start, _, _) in itertools.pairwise(timeline):
                self.assertLessEqual(end, start)
        for key in ("ddr", "control"):
            lane = slots[key, None]
            self.assertEqual(run[key + "_busy_ns"], sum(e - s for s, e, _ in lane))
            self.assertEqual(run[key + "_wait_ns"], sum(s - r for s, _, r in lane))
        chrome = load(self.output / "trace.json")["traceEvents"]
        self.assertTrue(any(e["tid"] == "ddr" for e in chrome))
        for event in chrome:
            self.assertEqual(event["ph"], "X")
            self.assertEqual(round(1000 * event["ts"]), event["args"]["start_ns"])
            self.assertEqual(round(1000 * event["dur"]),
                             event["args"]["end_ns"] - event["args"]["start_ns"])
        plan = load(self.output / "plan.json")
        self.assertEqual(len(plan["batches"]), 548)
        for meta, actual in zip(plan["batches"], run["batches"], strict=True):
            ready = max((run["batches"][i - 1]["end_ns"] for i in meta["predecessors"]), default=0)
            self.assertEqual(actual["ready_ns"], ready)
            self.assertGreaterEqual(actual["start_ns"], ready)
        replay = self.run_model(mode="timing")
        self.assertEqual(replay["batches"], run["batches"])
        self.assertEqual(replay["sim_time_ns"], run["sim_time_ns"])
        self.assertEqual(replay["nodes"], run["nodes"])
        self.assertIsNone(replay["partial_i32"])
        self.assertIsNone(replay["output_f32"])
        self.assertIsNone(replay["output_hex"])
        self.assertFalse(replay["numeric_checked"])
        functional = self.run_model(mode="functional", trace=False)
        self.numbers(functional)
        self.assertEqual(functional["batches"], run["batches"])
        self.assertEqual(functional["output_hex"], run["output_hex"])

    def variants(self):
        serial = self.run_model(schedule="serial", trace=False)
        self.numbers(serial)
        self.assertEqual(serial["overlap_ns"], 0)
        self.assertEqual(serial["windows_per_node"], 1)
        tail = self.run_model(rows=4099, trace=False)
        self.numbers(tail)
        self.assertEqual(tail["gemv_calls"], 259)
        self.assertEqual(tail["nodes"][-1]["rows"], 1025)
        self.hw["fabric"]["window_bytes"] = 32768
        self.run_model(code=2)
        fitted = self.run_model(replan=True, trace=False)
        self.numbers(fitted)
        self.assertEqual(fitted["tile_rows"], 8)
        self.hw["mcu"].update(tcm_axi_shared="11", axi_pool_bytes=65536)
        self.run_model(code=2)
        fitted = self.run_model(replan=True, trace=False)
        self.numbers(fitted)
        self.assertLess(fitted["tile_rows"], 8)
        self.hw["ddr"]["servers"] = 2
        self.run_model(code=2, replan=True)

    def scaling(self):
        for n in (1, 2, 4, 8):
            self.hw["node_count"] = n
            result = self.run_model(schedule="serial", trace=False)
            self.numbers(result)
            self.assertEqual(result["window_count"], 8)
            self.assertEqual(result["node_count"], n)
            self.assertEqual(result["windows_per_node"], 1)
        self.run_model(code=2)
        self.hw["fabric"]["window_count"] = 16
        self.numbers(self.run_model(trace=False))


if __name__ == "__main__":
    unittest.main()
