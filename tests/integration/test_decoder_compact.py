#!/usr/bin/env python3
"""Exercise short decoder suite ownership and binding with tiny in-process simulator fixtures."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/experiments"))
import decoder_suite as suite
import siant_image as image


FAKE_LAUNCHER = """#!/usr/bin/env python3
import os
from pathlib import Path
import signal
import subprocess
import sys

root = Path(__file__).parent
if sys.argv[1] == "engine":
    if (root/"stubborn").exists():
        signal.signal(signal.SIGTERM, lambda *_: (root/"received-term").touch())
    print(os.getppid(), os.getpid(), flush=True)
    sys.stdin.buffer.read(1)
else:
    run = Path(sys.argv[4])
    run.mkdir()
    (run/"partial").write_bytes(b"unfinished")
    subprocess.run([sys.executable, __file__, "engine"], check=True)
"""


def save(path, doc):
    path.write_text(json.dumps(doc, allow_nan=False), encoding="ascii")


class TestCompact(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root/"result"
        self.model = self.root/"w8a8"
        self.model.mkdir()
        self.spec = image.manifest("w8a8", image.DIGESTS["w8a8"])
        save(self.model/"manifest.json", self.spec)
        self.hardware = json.loads((ROOT/"configs/hardware/lab-4.json").read_bytes())
        self.cases = []

    def simulate(self, cmd):
        path, run = cmd[2], cmd[4]
        run.mkdir()
        ex = json.loads(path.read_bytes())
        self.cases.append(ex["id"])
        replay = ex["mode"] == "timing"
        if self.error == "middle" and len(self.cases) == 2:
            (run/"partial").write_bytes(b"interrupted")
            raise subprocess.CalledProcessError(3, cmd)
        prompt, forced = ex["prompt_ids"], ex["forced_ids"]
        ids = [] if forced else [260, 3575, 282, 260]
        inputs = prompt + (forced or ids[:-1])
        if replay and self.error == "history":
            inputs[-1] += 1
        lines, positions = [], []
        for i, token in enumerate(inputs):
            block = (json.dumps([i, token])+"\n").encode()
            lines.append(block)
            phase = "prefill" if i < len(prompt) else ("forced" if forced else "decode")
            positions.append(dict(position=i, input_id=token, phase=phase, past_after=i+1, end_ns=10*(i+1),
                                  first_batch=i+1, last_batch=i+1, batch_count=1, batches_bytes=len(block),
                                  batches_sha256=sha256(block).hexdigest()))
        raw = b"".join(lines)
        n = len(inputs)
        ledger = dict(ledger="digest", batches_file=None, frame_replayable=False, batch_count=n,
                      batches_bytes=len(raw), batches_sha256=sha256(raw).hexdigest())
        if replay and self.error == "different digest":
            ledger["batches_sha256"] = "d"*64
        fields = dict(schedule="row-sharded", norm_policy="stream", windows_per_node=1)
        summary = dict.fromkeys(suite.COUNTERS, 1)
        summary.update(status="OK", id=ex["id"], mode=ex["mode"], precision="w8a8", node_count=4, repetition=1,
                       numeric_checked=False, numeric_valid=None, executed_numeric=not replay,
                       input_ids=inputs, generated_ids=[] if replay else ids, replayed_ids=ids if replay else [],
                       stop_reason="prefix_complete" if forced else "max_new_tokens", positions=positions,
                       past=n, kv_capacity_bytes=512*46080, kv_write_bytes=n*46080, host_ddr_read_bytes=n*196608,
                       token_times_ns=[p["end_ns"] for p in positions[len(prompt)-1:]], ttft_ns=50, sim_time_ns=n*10,
                       **ledger, **fields)
        if replay and self.error == "replay position":
            positions[-1]["batches_sha256"] = "d"*64
        if replay and self.error == "late target":
            self.output.mkdir()
            (self.output/"user-data").write_bytes(b"keep")
        save(run/"summary.json", summary)
        model = self.spec
        plan = dict(model=model, hardware_id=self.hardware["id"], workload=ex["workload"],
                    positions=positions, **ledger, **fields)
        if self.error == "wrong position":
            plan["positions"][1]["batches_sha256"] = "1"*64
        if self.error == "wrong workload":
            ex["tile_rows"] += 1
        save(run/"plan.json", plan)
        save(run/"manifest.json", dict(experiment=ex, hardware=self.hardware, build="test", model=model,
                                       mode=ex["mode"]))
        if "ledger" not in ex or self.error == "full log":
            (run/"batches.jsonl").write_bytes(raw)
        save(run/"validation-summary.json", {})
        save(run/"validation.json", {})

    def compare(self, cmd):
        run = cmd[-1]
        ex = json.loads((run/"manifest.json").read_bytes())["experiment"]
        summary = json.loads((run/"summary.json").read_bytes())
        ids = summary["generated_ids"]
        positions = []
        for i, token in enumerate(summary["input_ids"]):
            best = dict(id=ids[i-4] if ids and i >= 4 else 0, margin=1.)
            positions.append(dict(input_id=token, position=i, greedy=best, reference_greedy=best,
                                  numeric_valid=True, first_mismatch=None, differing_binary32=0, elements=147072,
                                  max_abs_by_field={"q": 0.}))
        check = dict(ex, repetition=1, input_ids=summary["input_ids"], generated_ids=ids, positions=positions,
                     elements=147072*len(positions), numeric_checked=True, numeric_valid=True, first_mismatch=None,
                     differing_binary32=0, max_abs_error=0., implementation_version="fixture",
                     reference="siant-numpy-ordered-binary32-v1", revision=image.REVISION, measured_hardware=False,
                     atol=1e-5, rtol=1e-4, image_sha256=self.spec["image"]["sha256"])
        for name in ("manifest", "summary", "validation-summary", "validation"):
            check[name.replace("-", "_")+"_sha256"] = sha256((run/(name+".json")).read_bytes()).hexdigest()
        if self.error == "unbound":
            check["validation_sha256"] = "f"*64
        if self.error in ("ulp", "hidden ulp"):
            positions[0]["differing_binary32"] = 1
            positions[0]["max_abs_by_field"]["q"] = 2.**-23
            if self.error == "ulp":
                check.update(differing_binary32=1, max_abs_error=2.**-23)
        save(run/"reference-check.json", check)

    def fixture(self, cmd, **options):
        if "--experiment" in cmd:
            self.simulate(cmd)
        else:
            self.compare(cmd)

    def invoke(self, error=None, compact=True):
        self.error = error
        self.cases.clear()
        args = ["decoder_suite.py", "--simulator", "fixture", "--images", str(self.root),
                "--precisions", "w8a8", "--output", str(self.output)]
        if compact:
            args.append("--compact")
        with patch.object(sys, "argv", args), patch.object(suite.subprocess, "run", self.fixture), \
                patch.object(suite.CompactCommands, "run", self.fixture), redirect_stdout(StringIO()):
            suite.main()
        return json.loads((self.output/"suite.json").read_bytes())

    def test_digest_output(self):
        doc = self.invoke()
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["metrics.csv", "suite.json"])
        forced, greedy, replay = doc["results"]
        self.assertFalse(doc["native_f32_checked"])
        self.assertIsNone(doc["native_f32_valid"])
        self.assertTrue(forced["ordered_bitwise_equal"] and greedy["ordered_bitwise_equal"])
        self.assertEqual(doc["independently_checked"], 2206080)
        self.assertEqual(greedy["ledger_sha256"], replay["ledger_sha256"])
        self.assertEqual(greedy["positions"], replay["positions"])
        self.assertIsNone(replay["ordered_bitwise_equal"])
        self.assertIsNone(replay["numeric_valid"])
        self.assertFalse(replay["numeric_checked"])
        self.assertFalse(doc["frame_replayable"])

    def test_legacy_retains_tolerance_and_ledger(self):
        doc = self.invoke("ulp", compact=False)
        self.assertTrue((self.output/"w8a8-forced/run/batches.jsonl").is_file())
        self.assertEqual(doc["results"][0]["differing_binary32"], 1)
        self.assertNotIn("ordered_bitwise_equal", doc)

    def test_no_publication_on_failure(self):
        cases = {"middle": "exit status 3", "ulp": "not bitwise equal", "hidden ulp": "position-level",
                 "wrong workload": "workload identity", "different digest": "frame mismatch",
                 "wrong position": "position or batch", "history": "autoregressive feedback",
                 "replay position": "compact replay mismatch",
                 "full log": "plan or ledger", "unbound": "unbound reference"}
        for scenario, why in cases.items():
            with self.subTest(scenario=scenario):
                with self.assertRaisesRegex((ValueError, subprocess.CalledProcessError), why):
                    self.invoke(scenario)
                self.assertEqual(list(self.root.iterdir()), [self.model])

    def test_target_created_during_the_run(self):
        with self.assertRaisesRegex(ValueError, "output already exists"):
            self.invoke("late target")
        self.assertEqual(list(self.output.iterdir()), [self.output/"user-data"])
        self.assertEqual((self.output/"user-data").read_bytes(), b"keep")

    def test_existing_output_and_missing_input(self):
        (self.model/"manifest.json").unlink()
        with self.assertRaises(FileNotFoundError):
            self.invoke()
        self.assertEqual(list(self.root.iterdir()), [self.model])
        self.output.mkdir()
        (self.output/"suite.json").write_bytes(b"existing")
        with self.assertRaisesRegex(ValueError, "new directory"):
            self.invoke()
        self.assertEqual((self.output/"suite.json").read_bytes(), b"existing")
        self.assertEqual(self.cases, [])

    def test_publish_does_not_replace_an_empty_directory_or_file(self):
        publish = suite.publish
        for kind in ("empty", "file"):
            self.output = self.root/kind

            def race(source, target):
                # The target appears after the last existence check.
                if kind == "empty":
                    target.mkdir()
                else:
                    target.write_bytes(b"keep")
                self.inode = target.stat().st_ino
                publish(source, target)

            with self.subTest(kind=kind), patch.object(suite, "publish", race), self.assertRaises(FileExistsError):
                self.invoke()
            self.assertEqual(self.output.stat().st_ino, self.inode)
            if kind == "empty":
                self.assertEqual(list(self.output.iterdir()), [])
            else:
                self.assertEqual(self.output.read_bytes(), b"keep")
            self.assertEqual(list(self.root.glob(".siant-suite-*")), [])

    def test_no_group_signal_after_success_or_lost_ownership(self):
        with suite.compact_session() as commands, patch.object(suite.os, "killpg") as kill:
            commands.run([sys.executable, "-IBS", "-c", "pass"], timeout=5)
            errors = StringIO()
            with patch.object(suite.os, "waitpid", side_effect=ChildProcessError), redirect_stderr(errors):
                commands.stop(type("Gone", (), dict(pid=42, returncode=None))())
            kill.assert_not_called()
            self.assertIn("cleanup unconfirmed", errors.getvalue())

    def test_timeout_reaps_only_the_private_session(self):
        before = [signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)]
        created, start = [], subprocess.Popen

        def remember(*args, **kwargs):
            created.append(start(*args, **kwargs))
            return created[-1]

        with start([sys.executable, "-IBS", "-c", "input()"], stdin=subprocess.PIPE) as sibling:
            try:
                with suite.compact_session() as commands, patch.object(suite.subprocess, "Popen", remember), \
                        self.assertRaises(subprocess.TimeoutExpired):
                    commands.run([sys.executable, "-IBS", "-c", "import time; time.sleep(30)"], timeout=.05)
                self.assertIsNone(sibling.poll())
                self.assertEqual([signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)], before)
                self.assertEqual(len(created), 1)
                with self.assertRaises(ChildProcessError):
                    os.waitpid(created[0].pid, os.WNOHANG)
            finally:
                sibling.stdin.write(b"\n")
                sibling.stdin.close()

    def test_signal_cleanup_and_retry(self):
        launcher = self.root/"launcher"
        launcher.write_text(FAKE_LAUNCHER)
        launcher.chmod(0o700)
        args = [sys.executable, "-IBS", suite.__file__, "--compact", "--simulator", launcher,
                "--images", self.root, "--precisions", "w8a8", "--output", self.output]
        for sig, stubborn in ((signal.SIGTERM, False), (signal.SIGINT, False), (signal.SIGTERM, True)):
            with self.subTest(signal=sig, stubborn=stubborn):
                if stubborn:
                    (self.root/"stubborn").touch()
                with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, start_new_session=True) as entry:
                    try:
                        self.assertTrue(select.select([entry.stdout], [], [], 8)[0])
                        launcher_pid, engine_pid = map(int, entry.stdout.readline().split())
                        self.assertEqual(os.getsid(launcher_pid), launcher_pid)
                        self.assertEqual(os.getpgid(engine_pid), launcher_pid)
                        # The driver targets its own entry only, never a process group.
                        entry.send_signal(sig)
                        self.assertEqual(entry.wait(timeout=6), 128+sig)
                        for pid in (launcher_pid, engine_pid):
                            with self.assertRaises(ProcessLookupError):
                                os.getpgid(pid)  # also rejects a zombie awaiting reaping
                        self.assertEqual(entry.stderr.read(), b"")
                    finally:
                        entry.stdin.close()  # release a surviving fixture on a regression
                if stubborn:
                    self.assertTrue((self.root/"received-term").is_file())
                self.assertFalse(self.output.exists())
                self.assertEqual(list(self.root.glob(".siant-suite-*")), [])
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke("middle")
        self.assertTrue(self.invoke()["ordered_bitwise_equal"])


if __name__ == "__main__":
    unittest.main()
