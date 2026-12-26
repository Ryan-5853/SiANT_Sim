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

from resource_checks import interval_cases, resource_checks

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
        if code != 2:
            resource_checks(self, result, 'gemv')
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
        interval_cases(self, SIM.parent)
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
        lanes = {}
        processes = set()
        for event in chrome:
            pid, tid = event["pid"], event["tid"]
            self.assertIs(type(pid), int)
            self.assertIs(type(tid), int)
            if event["ph"] == "M":
                if event["name"] == "process_name":
                    processes.add(pid)
                else:
                    self.assertEqual(event["name"], "thread_name")
                    lanes[pid, tid] = event["args"]["name"]
                continue
            self.assertEqual(event["ph"], "X")
            self.assertIn(pid, processes)
            self.assertEqual(event["args"]["resource"], lanes[pid, tid])
            self.assertEqual(round(1000 * event["ts"]), event["args"]["start_ns"])
            self.assertEqual(round(1000 * event["dur"]),
                             event["args"]["end_ns"] - event["args"]["start_ns"])
        self.assertIn("ddr", lanes.values())
        self.assertEqual(len(processes), 5)
        plan = load(self.output / "plan.json")
        self.assertEqual(len(plan["batches"]), 548)
        self.assertEqual(plan["partitions"], [{"node": i, "first_row": i * 1024, "rows": 1024}
                                                for i in range(4)])
        allocations = {obj["key"]: obj for obj in plan["allocations"]}
        self.assertEqual(len(allocations), len(plan["allocations"]))
        windows = defaultdict(lambda: ("free", 0))
        sizes = defaultdict(int)
        for meta, actual in zip(plan["batches"], run["batches"], strict=True):
            ready = max((run["batches"][i - 1]["end_ns"] for i in meta["predecessors"]), default=0)
            self.assertEqual(actual["ready_ns"], ready)
            self.assertGreaterEqual(actual["start_ns"], ready)
            self.assertEqual(meta["endpoint_order"], actual["seq"])
            self.assertEqual(meta["node"], actual["node"])
            if meta["block"] is not None:
                self.assertEqual(meta["first_row"], 1024 * actual["node"] + 16 * meta["block"])
                self.assertEqual(meta["rows"], 16)
            for span in meta["ranges"]:
                obj = allocations[span["key"]]
                self.assertIn(span["key"], meta[span["access"]])
                self.assertIn(obj["node"], (None, meta["node"]))
                self.assertGreaterEqual(span["offset"], 0)
                self.assertLessEqual(span["offset"] + span["bytes"], obj["valid_bytes"])
                sizes[span["key"]] += span["bytes"]
            for step in meta["windows"]:
                w = step["window"]
                state, gen = windows[w]
                self.assertEqual(step["before"], state)
                self.assertEqual(w // 2, meta["node"])
                self.assertEqual(step["generation"], gen + (state == "free"))
                windows[w] = step["after"], step["generation"]
                if step["local_release_event"]:
                    self.assertEqual(meta["records"][-1]["op"], 4)
                    self.assertEqual(meta["records"][-1]["args"][0], step["local_release_event"])
        self.assertEqual(sizes["DDR.W"], 16_777_216)
        self.assertEqual(sizes["DDR.Y"], 16_384)
        for w in range(8):
            self.assertEqual(windows[w], ("free", 35 if w % 2 == 0 else 33))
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
        for invalid in (-1, 1_000_000_001, 1.5, True, "40", None):
            self.hw["host"]["dispatch_ns"] = invalid
            self.assertIn("host.dispatch_ns", self.run_model(code=2)["error"])
        self.hw["host"]["dispatch_ns"] = 0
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

    def stress(self):
        self.host_dispatch()
        # Every group of four weights nearly saturates the shared service.
        # A 1 s deadline applies to each batch, not the whole 16+ s run.
        self.hw["ddr"]["bandwidth_Bps"] = 1_000_000
        full = self.run_model(trace=False)
        self.numbers(full)
        self.assertGreater(full["ddr_utilization"], .99)
        self.assertGreater(full["sim_time_ns"], 16_000_000_000)
        timing = self.run_model(mode="timing", repetitions=2)
        for run in timing["repetitions"]:
            self.assertEqual(run["batches"], full["batches"])
            self.assertEqual(run["nodes"], full["nodes"])
            self.assertEqual(run["sim_time_ns"], full["sim_time_ns"])
            self.assertEqual(max(b["end_ns"] for b in run["batches"]), run["sim_time_ns"])
            self.assertFalse(run["numeric_checked"])
        processes, threads = defaultdict(set), defaultdict(set)
        for event in load(self.output / "trace.json")["traceEvents"]:
            if event["ph"] != "X":
                continue
            rep = event["args"]["repetition"]
            processes[rep].add(event["pid"])
            threads[rep].add(event["tid"])
        for identities in (processes, threads):
            self.assertEqual(set(identities), {1, 2})
            self.assertEqual(len(identities[1]), len(identities[2]))
            self.assertTrue(identities[1].isdisjoint(identities[2]))

    def host_dispatch(self):
        fee = 400
        self.hw["host"]["dispatch_ns"] = fee
        full = self.run_model()
        self.numbers(full)
        events = [json.loads(line) for line in (self.output / "events.jsonl").read_text().splitlines()]
        starts = [e for e in events if e["type"] == "host_dispatch_start"]
        ports = {e["batch"]: e for e in events if e["type"] == "request_start"}
        self.assertEqual(len(starts), len(full["batches"]))
        self.assertEqual(full["host_dispatches"], 548)
        self.assertEqual(full["host_dispatch_busy_ns"], len(starts) * fee)
        self.assertEqual(full["host_dispatch_wait_ns"], sum(e["start_ns"] - e["ready_ns"] for e in starts))
        batches = {b["batch"]: b for b in full["batches"]}
        free = 0
        for slot in starts:
            b = batches[slot["batch"]]
            self.assertEqual(slot["attempt"], 0)
            self.assertEqual(b["ready_ns"], slot["ready_ns"])
            self.assertEqual(slot["start_ns"], max(free, slot["ready_ns"]))
            free = slot["end_ns"]
            self.assertEqual(free, slot["start_ns"] + fee)
            self.assertEqual(ports[b["batch"]]["ready_ns"], free)
            self.assertGreaterEqual(b["start_ns"], free)
        self.assertGreater(full["control_wait_ns"], 0)
        self.assertGreater(full["host_dispatch_wait_ns"], 0)
        for mode in ("timing", "functional"):
            replay = self.run_model(mode=mode, trace=False)
            for key in ("nodes", "batches", "sim_time_ns", "host_dispatch_busy_ns",
                        "host_dispatch_wait_ns", "host_dispatches"):
                self.assertEqual(replay[key], full[key])
        self.hw["host"]["dispatch_ns"] = 0

    def interruption(self):
        failed = self.run_model(code=3, timeout_ns=500_000, max_retries=0)
        self.assertEqual(failed["status"], "TIMEOUT")
        self.assertFalse(failed["numeric_checked"])
        self.assertIsNone(failed["output_hex"])
        self.assertTrue(any(b["status"] == "CANCELLED" for b in failed["batches"]))
        for b in failed["batches"]:
            self.assertLessEqual(b["ready_ns"], b["start_ns"])
            self.assertLessEqual(b["start_ns"], b["end_ns"])
            self.assertLessEqual(b["end_ns"], failed["sim_time_ns"])
            if b["status"] != "OK":
                self.assertEqual(b["end_ns"], failed["sim_time_ns"])
                self.assertIsNone(b["response_hex"])
                self.assertEqual(b["status"], "TIMEOUT" if b["batch"] == failed["failed_batch"]
                                 else "CANCELLED")
        log = [json.loads(line) for line in (self.output / "events.jsonl").read_text().splitlines()]
        self.assertTrue(all(e["end_ns"] <= failed["sim_time_ns"] for e in log))
        self.assertTrue(any(e.get("incomplete") and e["scheduled_end_ns"] > failed["sim_time_ns"]
                            for e in log))
        retried = self.run_model(mode="timing", timeout_ns=1_000_000, max_retries=4, trace=False)
        self.assertGreater(retried["request_frames"], 548)
        self.assertEqual(retried["instructions"], 1060)
        self.assertEqual(retried["macs"], 16_777_216)
        self.assertEqual(retried["ddr_read_bytes"], 16_810_000)
        self.assertEqual(retried["ddr_write_bytes"], 16_384)
        self.assertEqual(retried["sim_time_ns"], max(b["end_ns"] for b in retried["batches"]))
        self.hw["host"]["dispatch_ns"] = 2_000_000
        failed = self.run_model(code=3, timeout_ns=500_000, max_retries=0)
        events = [json.loads(line) for line in (self.output / "events.jsonl").read_text().splitlines()]
        ready = {e["batch"]: e["time_ns"] for e in events if e["type"] == "host_dispatch_ready"}
        owned = [e for e in events if e["type"] == "host_dispatch_start"]
        self.assertGreater(len(ready), len(owned))
        self.assertEqual(len(owned), failed["host_dispatches"])
        self.assertEqual(failed["request_frames"], len(owned) - 1)
        self.assertTrue(owned[-1]["incomplete"])
        self.assertEqual(owned[-1]["end_ns"] - owned[-1]["start_ns"], 500_000)
        self.assertEqual(failed["host_dispatch_busy_ns"], failed["sim_time_ns"])
        granted = sum(e["start_ns"] - ready.pop(e["batch"]) for e in owned)
        pending = sum(failed["sim_time_ns"] - t for t in ready.values())
        self.assertEqual(failed["host_dispatch_wait_ns"], granted + pending)


if __name__ == "__main__":
    unittest.main()
