"""Tiny CLI contract, numeric comparisons, replay and accounting."""
import copy
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from resource_checks import probe_checks, resource_checks

BINARY = Path(sys.argv.pop(1))
CONFIGS = Path(sys.argv.pop(1))
sys.path.insert(0, str(BINARY.parent))
from siant_reference import validate


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Language(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Tiny 模型 ", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.index = 0

    def run_model(self, workload, *, code=0, nodes=4, host_ns=0, **changes):
        self.index += 1
        source = CONFIGS / (workload + ".json")
        if changes or nodes != 4 or host_ns:
            ex = load(source)
            ex.update(changes)
            hw = load(source.parent / ex["hardware"])
            hw["node_count"] = nodes
            hw["host"]["dispatch_ns"] = host_ns
            (self.root / "test hw.json").write_text(json.dumps(hw))
            ex["hardware"] = "test hw.json"
            source = self.root / "test experiment.json"
            source.write_text(json.dumps(ex))
        self.folder = self.root / str(self.index)
        proc = subprocess.run([BINARY, "--experiment", source, "--output", self.folder],
                              cwd=self.root, text=True, capture_output=True, timeout=180)
        self.assertEqual(proc.returncode, code, proc.stderr)
        result = load(self.folder / "result.json")
        if code == 2:
            self.assertEqual(result["status"], "CONFIG")
            self.assertFalse((self.folder / "events.jsonl").exists())
            return result
        self.assertEqual(result["status"], "OK" if not code else "TIMEOUT")
        resource_checks(self, result, "tiny")
        summary = load(self.folder / "summary.json")
        self.assertNotIn("batches", summary)
        self.assertEqual(summary["sim_time_ns"], result["sim_time_ns"])
        self.assertEqual((self.folder / "trace.json").exists(), changes.get("trace", True))
        self.assertEqual(result["host_ddr_read_bytes"], result["past"] * 256)
        self.assertEqual(result["ddr_read_bytes"], result["host_ddr_read_bytes"] + result["data_read_bytes"])
        self.assertLessEqual(result["ddr_busy_ns"], result["sim_time_ns"])
        self.validation = load(self.folder / "validation.json")
        mini = load(self.folder / "validation-summary.json")
        self.assertEqual(self.validation["max_abs_error"], mini["max_abs_error"])
        self.assertTrue(all("logits" not in step for step in mini["steps"]))
        return result

    def zero(self):
        full = self.run_model("tiny-zero", nodes=1, trace=False)
        self.assertEqual(full["past"], 4)
        self.assertEqual(full["input_ids"], [2, 5, 7, 7])
        self.assertEqual(full["generated_ids"], [7, 7])
        self.assertEqual(full["ttft_ns"], full["positions"][2]["end_ns"])
        self.assertAlmostEqual(full["tokens_per_second"], 1e9 / (full["sim_time_ns"] - full["ttft_ns"]))
        self.assertAlmostEqual(self.validation["steps"][-1]["logits"][7], 1 / math.sqrt(1/32 + .00001),
                               places=5)
        timing = self.run_model("tiny-zero", nodes=1, mode="timing", trace=False)
        self.assertEqual(timing["replayed_ids"], [7, 7])
        self.assertEqual(timing["generated_ids"], [])
        self.assertEqual(timing["batches"], full["batches"])
        self.assertEqual(timing["nodes"], full["nodes"])
        self.assertEqual(timing["sim_time_ns"], full["sim_time_ns"])
        self.assertFalse(self.validation["numeric_checked"])
        self.assertIsNone(self.validation["numeric_valid"])
        for step in self.validation["steps"]:
            self.assertIsNone(step["layers"])
            self.assertIsNone(step["logits"])
        # A single node follows a single chain; every dispatch is on the
        # critical path. Reset, probe and logits reads add no dispatch fee.
        billed = self.run_model("tiny-zero", nodes=1, host_ns=1_000_000_000, trace=False)
        self.assertEqual(billed["generated_ids"], full["generated_ids"])
        self.assertEqual(billed["host_dispatches"], full["request_frames"])
        self.assertEqual(billed["host_dispatch_wait_ns"], 0)
        self.assertEqual(billed["sim_time_ns"], full["sim_time_ns"] + full["request_frames"] * 10**9)
        short = dict(prompt_ids=[7], max_new_tokens=4, eos_id=7, replay_ids=[7], trace=False)
        full = self.run_model("tiny-zero", **short)
        timing = self.run_model("tiny-zero", mode="timing", **short)
        self.assertEqual(full["stop_reason"], "eos")
        self.assertEqual(timing["replayed_ids"], [7])
        self.assertEqual(timing["batches"], full["batches"])

    def dense(self):
        run = self.run_model("tiny-dense")
        self.assertEqual(run["past"], 5)
        self.assertEqual(run["input_ids"], [2, 5, 7, 1, 9])
        self.assertIsNone(run["ttft_ns"])
        self.assertEqual(run["kv_capacity_bytes"], 4096)
        self.assertEqual(run["kv_write_bytes"], 5 * 256)
        self.assertEqual(run["kv_read_bytes"], 15 * 256)
        self.assertTrue(self.validation["numeric_valid"])
        self.assertLess(self.validation["max_abs_error"], .0001)
        records = [json.loads(line) for line in (self.folder / "events.jsonl").read_text().splitlines()]
        times = [r["time_ns"] for r in records]
        self.assertEqual(times, sorted(times))
        self.assertEqual(times[-1], run["sim_time_ns"])
        self.assertEqual(sum(r.get("origin") == "host" for r in records), 10)
        for i in range(5):
            first = next(r for r in records if r["position"] == i and r["resource"] == "data")
            self.assertEqual(first["end_ns"] - first["start_ns"], 4000 if not i else 4500)
        # Corrupt a checkpoint offline. The independent verifier must locate
        # its exact layer, head, component and actual producer batch.
        steps = copy.deepcopy(self.validation["steps"])
        steps[2]["layers"][1]["k"][10] += .5
        plan = load(self.folder / "plan.json")
        report = validate(plan["model"], steps, dict(run), plan, True)
        self.assertFalse(report["numeric_valid"])
        mismatch = report["first_mismatch"]
        self.assertEqual([mismatch[k] for k in ("position", "layer", "head", "index")], [2, 1, 1, 10])
        owner = plan["batches"][mismatch["producer_batch"] - 1]
        self.assertEqual((owner["tensor"], owner["kv_head"]), ("Kcache", 1))

    def quantized(self):
        for mode, precision in (("functional", "w8a8"), ("full", "w4a8")):
            run = self.run_model("tiny-dense", mode=mode, precision=precision, trace=False)
            self.assertTrue(run["numeric_valid"])
            self.assertEqual(run["kv_write_bytes"], 1280)
            self.assertEqual(self.validation["precision"], precision)
            ids = [max(range(64), key=s["logits"].__getitem__) for s in self.validation["steps"]]
            self.assertEqual(ids, [27, 5, 7, 1, 9])

    def schedule(self):
        opts = dict(precision="w4a8", tile_rows=5, trace=False)
        base = self.run_model("tiny-dense", **opts)
        logits = [s["logits"] for s in self.validation["steps"]]
        serial = self.run_model("tiny-dense", schedule="serial", **opts)
        self.assertLess(base["sim_time_ns"], serial["sim_time_ns"])
        self.assertEqual([tx["request_hex"] for tx in serial["batches"]],
                         [tx["request_hex"] for tx in base["batches"]])
        sync = self.run_model("tiny-dense", schedule="batched", **opts)
        piped = self.run_model("tiny-dense", schedule="pipeline", **opts)
        self.assertEqual(piped["windows_per_node"], 2)
        self.assertLess(len(piped["batches"]), len(base["batches"]))
        self.assertEqual(len(piped["batches"]), len(sync["batches"]))
        self.assertEqual(sync["overlap_ns"], 0)
        self.assertGreater(piped["overlap_ns"], 0)
        self.assertGreater(piped["wait_ns"], 0)
        for run in (sync, piped):
            for key in ("data_read_bytes", "ddr_read_bytes", "ddr_write_bytes",
                        "data_write_bytes", "kv_read_bytes", "kv_write_bytes", "macs"):
                self.assertEqual(base[key], run[key])
        self.assertEqual(logits, [s["logits"] for s in self.validation["steps"]])
        replay = self.run_model("tiny-dense", schedule="pipeline", mode="timing", **opts)
        self.assertEqual(piped["batches"], replay["batches"])
        self.assertEqual(piped["nodes"], replay["nodes"])
        self.run_model("tiny-dense", schedule="pipeline", nodes=8, code=2)
        self.run_model("tiny-dense", schedule="pipeline", nodes=8, windows_per_node=1, **opts)
        self.assertEqual(logits, [s["logits"] for s in self.validation["steps"]])

    def paired(self):
        options = dict(tile_rows=3, kv_block=2, trace=False, precision="w8a8")
        old = self.run_model("tiny-dense", schedule="pipeline", **options)
        baseline = self.validation["steps"]
        for nodes in (2, 4):
            changes = dict(schedule="paired", nodes=nodes, **options)
            full = self.run_model("tiny-dense", **changes)
            self.assertEqual(full["windows_per_node"], 2)
            self.assertEqual(full["schedule"], "paired")
            for key in ("macs", "kv_write_bytes", "kv_read_bytes", "data_write_bytes"):
                self.assertEqual(full[key], old[key])
            if nodes == 4:
                self.assertLess(full["mcu_request_frames"], old["mcu_request_frames"])
                self.assertLess(full["data_read_bytes"], old["data_read_bytes"])
            for ref, got in zip(baseline, self.validation["steps"], strict=True):
                self.assertEqual(ref["logits"], got["logits"])
                for a, b in zip(ref["layers"], got["layers"], strict=True):
                    for field in ("q", "q_rope", "k", "v", "heads", "h", "x"):
                        self.assertEqual(a[field], b[field])
            for mode in ("timing", "functional"):
                replay = self.run_model("tiny-dense", mode=mode, **changes)
                self.assertEqual(full["batches"], replay["batches"])
                self.assertEqual(full["nodes"], replay["nodes"])
                self.assertEqual(full["sim_time_ns"], replay["sim_time_ns"])
        self.run_model("tiny-dense", schedule="paired", nodes=1, code=2)
        self.run_model("tiny-dense", schedule="paired", nodes=8, code=2)
        self.run_model("tiny-dense", schedule="paired", windows_per_node=1, code=2)

    def norm(self):
        options = dict(precision="w8a8", schedule="pipeline", trace=False, tile_rows=5)
        streamed = self.run_model("tiny-dense", norm_policy="distributed", **options)
        cached = self.run_model("tiny-dense", norm_policy="resident", **options)
        self.assertEqual(streamed["norm_read_bytes"], 5 * 5 * 128)
        self.assertEqual(cached["norm_read_bytes"], 5 * 128)
        self.assertEqual(cached["norm_reused_bytes"], 4 * 5 * 128)
        self.assertEqual(cached["norm_reserved_bytes_per_node"], 2 * 128)
        self.assertEqual(streamed["ddr_read_bytes"] - cached["ddr_read_bytes"], 4 * 5 * 128)
        self.assertEqual(streamed["positions"][0]["end_ns"], cached["positions"][0]["end_ns"])
        self.assertEqual(cached["macs"], streamed["macs"])
        self.assertLess(cached["sim_time_ns"], streamed["sim_time_ns"])
        plan = load(self.folder / "plan.json")
        norms = [o for o in plan["allocations"] if o.get("role") == "norm"]
        self.assertEqual([g["owner_node"] for g in norms], [0, 1, 2, 3, 0])
        self.assertEqual(len({(g["owner_node"], g["local_slot"]) for g in norms}), 5)
        self.run_model("tiny-dense", norm_policy="unknown", code=2)

    def invalid(self):
        for changes in (dict(prompt_ids=[]), dict(prompt_ids=[False]), dict(forced_ids=[64]),
                        dict(prompt_ids=[0]*16), dict(kv_block=0), dict(tile_rows=True),
                        dict(mode="timing", max_new_tokens=2), dict(precision="int4"),
                        dict(eos_id=-1), dict(max_new_tokens=2, replay_ids=[1]),
                        dict(max_new_tokens=2, eos_id=1, replay_ids=[1, 2]),
                        dict(windows_per_node=2), dict(schedule="unsupported"),
                        dict(schedule="batched", windows_per_node=False),
                        dict(max_new_tokens=1, eos_id=2, replay_ids=[1, 2])):
            self.run_model("tiny-dense", code=2, **changes)
        failed = self.run_model("tiny-dense", code=3, timeout_ns=1, max_retries=0)
        self.assertEqual(failed["past"], 0)
        self.assertFalse(failed["numeric_checked"])
        self.assertEqual(failed["stage"], "probe")
        self.assertEqual(failed["sim_time_ns"], 1)
        probe_checks(self, self.folder, failed, 1)
        for mode in ("functional", "timing", "full"):
            for cutoff in (173334, 173400, 173434, 200000):
                with self.subTest(mode=mode, timeout_ns=cutoff):
                    failed = self.run_model("tiny-dense", mode=mode, code=3, timeout_ns=cutoff,
                                            max_retries=0)
                    probe_checks(self, self.folder, failed, cutoff)
        bare = self.run_model("tiny-dense", code=3, timeout_ns=200000, max_retries=0, trace=False)
        for key in ("primary_ns", "nodes", "batches", "sim_time_ns"):
            self.assertEqual(bare[key], failed[key])
        self.assertFalse((self.folder / "events.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
