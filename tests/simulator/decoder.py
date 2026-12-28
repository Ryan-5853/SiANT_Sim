"""Asset-free configuration checks and opt-in tests using locked SmolLM2 inputs."""
import filecmp
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from resource_checks import probe_checks, resource_checks

BINARY = Path(sys.argv.pop(1)).resolve()
CONFIGS = Path(sys.argv.pop(1)).resolve()
ASSETS = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(BINARY.parent))
import siant_image


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Decoder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="真实 decoder ", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.count = 0
        self.ex = read(CONFIGS / "p5-smollm2-w8a8.json")
        self.hw = read(CONFIGS / self.ex["hardware"])
        self.ex.update(hardware="lab 4.json", model=str(ASSETS / "w8a8" / "manifest.json"))

    def invoke(self, code, **options):
        self.count += 1
        self.folder = self.root / f"run {self.count}"
        (self.root / "lab 4.json").write_text(json.dumps(self.hw))
        (self.root / "experiment.json").write_text(json.dumps(dict(self.ex, **options)))
        proc = subprocess.run([BINARY, "--experiment", "experiment.json", "--output", self.folder],
                              cwd=self.root, text=True, capture_output=True, timeout=1500)
        self.assertEqual(proc.returncode, code, proc.stderr)
        run = read(self.folder / "result.json")
        self.assertNotIn("Traceback", proc.stderr)
        if code == 2:
            self.assertEqual(run["status"], "CONFIG")
            self.assertFalse((self.folder / "batches.jsonl").exists())
            self.assertFalse((self.folder / "validation.json").exists())
        else:
            self.assertEqual(run["status"], "OK" if code == 0 else "TIMEOUT")
            resource_checks(self, run, "smol")
            self.assertFalse(run["numeric_checked"])
            self.assertIsNone(run["numeric_valid"])
            self.assertNotIn("batches", run)
            self.assertEqual(run["sim_time_ns"], read(self.folder / "summary.json")["sim_time_ns"])
            self.assertNotIn(str(ASSETS), (self.folder / "manifest.json").read_text())
        return run

    def config(self):
        self.partial_outputs()
        self.cancellation()
        self.ex["model"] = "missing/manifest.json"
        self.assertIn("model:", self.invoke(2)["error"])
        # The final position can produce one ID but cannot consume it.
        self.assertIn("model:", self.invoke(2, prompt_ids=[0] * 512, forced_ids=[],
                                           max_new_tokens=1)["error"])
        self.assertIn("context", self.invoke(2, prompt_ids=[0] * 512, forced_ids=[],
                                             max_new_tokens=2)["error"])
        self.assertIn("model:", self.invoke(2, mode="timing", max_new_tokens=4,
                                           replay_ids=[20, 0])["error"])
        self.assertIn("replay_ids", self.invoke(2, mode="timing", max_new_tokens=4,
                                                replay_ids=[0, 23])["error"])
        for key, value in (("model", False), ("prompt_ids", [49152]), ("forced_ids", [False]),
                           ("context", 513), ("sampling", "beam"), ("tile_rows", 0),
                           ("precision", "bf16"), ("eos_id", True), ("kv_block", -1),
                           ("ledger", "skip"), ("max_retries", False), ("timeout_ns", 0)):
            self.assertIn(key, self.invoke(2, **{key: value})["error"])
        del self.ex["model"]
        self.assertIn("missing model", self.invoke(2)["error"])
        file = self.root / "bad manifest.json"
        self.ex["model"] = file.name
        spec = siant_image.manifest("w8a8", siant_image.DIGESTS["w8a8"])
        file.write_text(json.dumps(spec))
        self.assertIn("model:", self.invoke(2)["error"])
        spec["tensors"][20]["offset"] += 32
        file.write_text(json.dumps(spec))
        self.assertIn("manifest.tensors", self.invoke(2)["error"])
        file.write_text('{"schema_version":"0.1","schema_version":"0.1"}')
        self.assertIn("duplicate", self.invoke(2)["error"])

    def paired(self):
        self.ex.update(prompt_ids=[504], forced_ids=[], max_new_tokens=0, ledger="digest")
        original = self.invoke(0, schedule="pipeline")
        baseline = read(self.folder / "validation.json")["steps"][0]
        for nodes in (2, 4):
            self.hw["node_count"] = nodes
            paired = self.invoke(0, schedule="paired")
            actual = read(self.folder / "validation.json")["steps"][0]
            self.assertEqual(actual["logits"], baseline["logits"])
            for x, y in zip(actual["layers"], baseline["layers"], strict=True):
                for key in ("q", "q_rope", "k", "v", "heads", "h", "x"):
                    self.assertEqual(x[key], y[key])
            for key in ("macs", "weight_read_bytes", "kv_read_bytes", "kv_write_bytes",
                        "data_write_bytes", "host_ddr_read_bytes", "ddr_allocated_bytes"):
                self.assertEqual(paired[key], original[key])
            if nodes == 4:
                self.assertLess(paired["sim_time_ns"], original["sim_time_ns"])
                self.assertLess(paired["command_bytes"], original["command_bytes"])
                self.assertLess(paired["mcu_request_frames"], original["mcu_request_frames"])
                self.assertLess(paired["data_read_bytes"], original["data_read_bytes"])
                self.assertEqual(paired["mcu_request_frames"], 3057)
                self.assertEqual(paired["submitted_batches"], 9586)
            timing = self.invoke(0, schedule="paired", mode="timing")
            for key in ("sim_time_ns", "batches_sha256", "nodes", "submitted_batches",
                        "kv_read_bytes", "kv_write_bytes", "weight_read_bytes"):
                self.assertEqual(timing[key], paired[key])
        self.hw["host"]["dispatch_ns"] = 25_000
        billed = self.invoke(0, schedule="paired")
        self.assertEqual(read(self.folder / "validation.json")["steps"][0]["logits"], baseline["logits"])
        self.assertEqual(billed["host_dispatches"], paired["submitted_batches"])
        self.assertEqual(billed["host_dispatch_busy_ns"], billed["host_dispatches"] * 25_000)
        self.assertGreater(billed["host_dispatch_wait_ns"], 0)
        self.assertGreater(billed["sim_time_ns"], paired["sim_time_ns"])
        replay = self.invoke(0, schedule="paired", mode="timing")
        for key in ("sim_time_ns", "batches_sha256", "nodes", "host_dispatches",
                    "host_dispatch_busy_ns", "host_dispatch_wait_ns"):
            self.assertEqual(replay[key], billed[key])
        self.hw["host"]["dispatch_ns"] = 2_000_000
        stop = self.invoke(3, schedule="paired", mode="timing", timeout_ns=550_000,
                           max_retries=0, ledger="full")
        waiting = busy = starts = submitted = pending = 0
        with (self.folder / "batches.jsonl").open() as lines:
            for line in lines:
                row = json.loads(line)
                if not row["services"]:
                    self.assertIsNone(row["tx"])
                    continue
                lane, ready, start, end, _ = row["services"][0]
                if lane == "host_dispatch_wait":
                    self.assertIsNone(row["tx"])
                    waiting += end - ready
                    pending += 1
                    continue
                self.assertEqual(lane, "host_dispatch")
                starts += 1
                waiting += start - ready
                busy += min(end, stop["sim_time_ns"]) - start
                if row["tx"]:
                    self.assertGreaterEqual(row["tx"]["start_ns"], end)
                    submitted += 1
                else:
                    self.assertGreater(end, stop["sim_time_ns"])
        self.assertEqual((pending, starts, submitted), (2, 22, 21))
        self.assertEqual(stop["request_frames"], submitted)
        self.assertEqual(stop["submitted_batches"], submitted)
        self.assertEqual(stop["host_dispatches"], starts)
        self.assertEqual(stop["host_dispatch_wait_ns"], waiting)
        self.assertEqual(stop["host_dispatch_busy_ns"], busy)
        self.assertEqual(stop["past"], 0)
        self.hw["command"]["max_records"] = 7
        self.assertIn("max_records", self.invoke(2, schedule="paired")["error"])

    def cancellation(self):
        import signal

        if sys.platform != "linux":
            return
        script = Path(__file__).resolve().with_name("decoder_term.py")
        for mode in ("before", "spawn", "read", "after", "success", "custom", "ignore"):
            with self.subTest(mode=mode):
                root = self.root / mode
                output = root / "output"
                output.mkdir(parents=True)
                sentinel = output / "existing"
                sentinel.write_bytes(b"do not touch")
                p = subprocess.run([sys.executable, "-B", script, BINARY.parent, mode],
                                   cwd=root, capture_output=True, timeout=10)
                cancelled = mode in ("before", "spawn", "read", "after")
                self.assertEqual(p.returncode, -signal.SIGTERM if cancelled else 0, p.stderr)
                child = root / "child.status"
                if mode == "before":
                    self.assertFalse(child.exists())
                else:
                    expected = -signal.SIGTERM if mode in ("spawn", "read") else 0
                    self.assertEqual(int(child.read_text()), expected)
                self.assertEqual(sentinel.read_bytes(), b"do not touch")
                files = {p.name for p in output.iterdir()}
                if cancelled:
                    self.assertEqual(files, {"existing"})
                else:
                    self.assertEqual(files, {"existing", "validation.json", "result.json"})
                    self.assertEqual(read(output / "validation.json"), {"steps": []})
                    self.assertEqual(read(output / "result.json"), {"status": "OK"})

    def partial_outputs(self):
        from siant_decoder import pending_outputs

        output = self.root / "stream"
        output.mkdir()
        with self.assertRaisesRegex(RuntimeError, "truncated native output"):
            with pending_outputs(output) as stage:
                (stage / "batches.jsonl").write_bytes(b"{}\n")
                (stage / "validation.json").write_bytes(b'{"steps":[')
                self.assertFalse((output / "validation.json").exists())
                raise RuntimeError("truncated native output")
        self.assertEqual(list(output.iterdir()), [])

        # Simulate another writer reaching the output directory while
        # the native process is still running. Never remove its file.
        sentinel = output / "validation.json"
        with self.assertRaises(FileExistsError):
            with pending_outputs(output) as stage:
                for name in ("plan.json", "result.json", "validation.json"):
                    (stage / name).write_bytes(b"{}")
                sentinel.write_bytes(b"keep me")
        self.assertEqual(list(output.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"keep me")

    def truncated_native(self):
        from runpy import run_path
        from siant_decoder import run_decoder

        # Use the normal image verifier. Only the native child is replaced
        # with a process returning EOF or a torn JSON record, both exit 0.
        save = run_path(str(BINARY))["save"]
        for i, source in enumerate(("pass", "print('{')")):
            folder = self.root / f"truncated {i}"
            folder.mkdir()
            manifest = dict(experiment=dict(self.ex, trace=True), hardware=self.hw)
            with self.assertRaises(RuntimeError):
                run_decoder(folder, Path(self.ex["model"]), manifest,
                            lambda *_: [sys.executable, "-c", source], save)
            self.assertEqual({p.name for p in folder.iterdir()}, {"manifest.json", "result.json"})
            self.assertEqual(read(folder / "result.json")["status"], "INTERNAL")

    def timeout_boundary(self):
        # Derive the exact accepted budget from the real final first-bit
        # timestamp. This is a single fixed position, with no model sampling.
        options = dict(prompt_ids=[504], forced_ids=[], max_new_tokens=0, mode="timing",
                       schedule="paired", max_retries=0)
        baseline = self.invoke(0, timeout_ns=1 << 60, ledger="full", **options)
        with (self.folder / "batches.jsonl").open() as f:
            last = max(json.loads(line)["tx"]["start_ns"] for line in f)
        limit = (1 << 64) - 1 - last
        boundary = self.invoke(0, timeout_ns=limit, ledger="digest", **options)
        for key in ("sim_time_ns", "batch_count", "batches_sha256", "batches_bytes",
                    "nodes", "positions", "primary_ns"):
            self.assertEqual(boundary[key], baseline[key])
        self.assertFalse(any(p.name.startswith(".decoder-") for p in self.folder.iterdir()))

        # A second invocation cannot replace any existing artifact.
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        p = subprocess.run([BINARY, "--experiment", "experiment.json", "--output", self.folder],
                           cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.folder.iterdir()})

        for n, prompt in ((0, [504]), (1 << 64, [504]), ((1 << 64)-1, [504]), (limit+1, [504]),
                          (limit, [504, 3575])):
            with self.subTest(timeout=n, prompt=prompt):
                # At the limit position zero completes. The next position
                # overflows later, after a full ledger segment was written.
                failed = self.invoke(2, timeout_ns=n, ledger="full", trace=len(prompt) == 1,
                                     **dict(options, prompt_ids=prompt))
                self.assertIn("overflow" if 0 < n < 1 << 64 else "timeout_ns", failed["error"])
                self.assertEqual({p.name for p in self.folder.iterdir()},
                                 {"manifest.json", "result.json"})
                self.assertEqual(read(self.folder / "manifest.json").get("mode"), "timing"
                                 if 0 < n < 1 << 64 else None)

    def handshake(self):
        options = dict(prompt_ids=[504], forced_ids=[], max_new_tokens=0, mode="timing",
                       ledger="digest", trace=True, max_retries=0)
        for cutoff in (1, 173334, 173400, 173434, 200000, 400000):
            control = cutoff == 400000
            original = self.hw["control"]["setup_ns"]
            if control:
                self.hw["control"]["setup_ns"] = 450000
            failed = self.invoke(3, timeout_ns=cutoff, **options)
            self.hw["control"]["setup_ns"] = original
            probe_checks(self, self.folder, failed, cutoff, control)
            self.assertEqual(failed["submitted_batches"], 1)
            self.assertEqual((failed["batch_count"], failed["batches_bytes"]), (0, 0))
            self.assertEqual(read(self.folder / "validation.json")["steps"], [])

    def assets(self):
        self.truncated_native()
        self.timeout_boundary()
        self.handshake()
        self.ex.update(prompt_ids=[504], forced_ids=[], max_new_tokens=1)
        self.assertIn("precision", self.invoke(2, precision="w4a8")["error"])
        available = self.hw["ddr"]["capacity_bytes"]
        self.hw["ddr"]["capacity_bytes"] = 159781375
        self.assertIn("short by 1 bytes", self.invoke(2)["error"])
        self.hw["ddr"]["capacity_bytes"] = available
        aborted = self.invoke(3, timeout_ns=1, max_retries=0)
        self.assertEqual(aborted["stage"], "probe")
        self.assertEqual(aborted["past"], 0)
        self.assertEqual(read(self.folder / "validation.json")["steps"], [])
        full = self.invoke(0, workload="smollm2-135m", ledger="full")
        folder = self.folder
        self.assertEqual(full["past"], 1)
        self.assertEqual(full["batch_count"], full["submitted_batches"])
        self.assertEqual(full["kv_read_bytes"], 46080)
        self.assertEqual(full["kv_write_bytes"], 46080)
        self.assertEqual(full["host_ddr_read_bytes"], 196608)
        self.assertEqual(full["distinct_weight_bytes"], 135439104)
        self.assertEqual(full["weight_read_bytes"], 135439104 + 576 + 4)
        self.assertEqual(full["kv_valid_range"], [0, 1])
        self.assertTrue(full["executed_numeric"])
        report = read(folder / "validation.json")
        step, = report["steps"]
        self.assertEqual(len(step["layers"]), 30)
        self.assertEqual(len(step["logits"]), 49152)
        self.assertEqual(full["generated_ids"], [max(range(49152), key=step["logits"].__getitem__)])
        self.assertTrue(full["frame_replayable"])
        raw = (folder / "batches.jsonl").read_bytes()
        digest = self.invoke(0, ledger="digest")
        self.assertFalse(digest["frame_replayable"])
        self.assertIsNone(digest["batches_file"])
        self.assertFalse((self.folder / "batches.jsonl").exists())
        self.assertTrue(filecmp.cmp(self.folder / "validation.json", folder / "validation.json", shallow=False))
        for record in (full, digest, digest["positions"][0], read(self.folder / "plan.json")):
            self.assertEqual(record["batches_bytes"], len(raw))
            self.assertEqual(record["batches_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(record["batch_count"], raw.count(b"\n"))
        timing = self.invoke(0, mode="timing", replay_ids=full["generated_ids"], trace=True)
        self.assertNotIn("ledger", read(self.folder / "manifest.json")["experiment"])
        self.assertFalse(timing["executed_numeric"])
        self.assertEqual(timing["generated_ids"], [])
        self.assertEqual(timing["replayed_ids"], full["generated_ids"])
        for key in ("nodes", "sim_time_ns", "token_times_ns", "ddr_read_bytes",
                    "ddr_write_bytes", "command_bytes", "control_bytes", "window_occupancy_fraction"):
            self.assertEqual(full[key], timing[key])
        for p in timing["positions"]:
            for key, value in p.items():
                self.assertEqual(full["positions"][p["position"]][key], value)
        self.assertTrue(filecmp.cmp(folder / "batches.jsonl", self.folder / "batches.jsonl",
                                     shallow=False))
        last = 0
        with (self.folder / "events.jsonl").open() as stream:
            for line in stream:
                event = json.loads(line)
                self.assertGreaterEqual(event["time_ns"], last)
                last = event["time_ns"]
        self.assertEqual(last, full["sim_time_ns"])
        total = dict(data=0, cpu=0, ddr=0, control=0)
        for e in read(self.folder / "trace.json")["traceEvents"]:
            self.assertIs(type(e["pid"]), int)
            self.assertIs(type(e["tid"]), int)
            if e["ph"] == "X" and e["args"]["resource"] in total:
                total[e["args"]["resource"]] += e["args"]["end_ns"] - e["args"]["start_ns"]
        for resource in total:
            self.assertEqual(total[resource], full[("dma" if resource == "data" else resource) + "_busy_ns"])


if __name__ == "__main__":
    unittest.main()
