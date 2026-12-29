"""Lightweight cross-build checks. Python standard library, no Qwen weights."""
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import replay_qwen_greedy_512 as r


def fixture(revision):
    build = dict(revision=revision, type="Release", compiler="GNU 11.4.0")
    manifest = dict(precision="w8a8", build=build, projection="group")
    files = {"result.json": b'{"status":"OK"}\n', "layout.json": b'{"alignment":32}\n',
             "manifest.json": r.encode_manifest(manifest)}
    report = dict(build=build, run_sha256={k: r.gate.sha(v) for k, v in files.items()},
                  steps=[dict(position=4, top1=22, top2=9)], numeric_valid=True, fed_back_tokens=507,
                  cpu_only_state=[{"k": "b"*64}], scripts_sha256={"oracle": "c"*64})
    return report, files, manifest


class CrossBuild(unittest.TestCase):
    def test_only_build_and_manifest_binding(self):
        first, last = fixture("first"), fixture("last")
        before = deepcopy(first)
        r.compare(first, last)
        r.compare(last, first)
        r.compare(first, first)
        self.assertEqual(first, before)
        last[0]["run_sha256"]["manifest.json"] = first[0]["run_sha256"]["manifest.json"]
        with self.assertRaisesRegex(ValueError, "reference.json"):
            r.compare(first, last)

    def test_raw_files_even_if_rehashed(self):
        for name in ("result.json", "layout.json", "manifest.json"):
            with self.subTest(name=name):
                record = fixture("new")
                record[1][name] += b" "
                record[0]["run_sha256"][name] = r.gate.sha(record[1][name])
                with self.assertRaises(ValueError):
                    r.compare(fixture("old"), record)
        changed = fixture("new")
        changed[2]["projection"] = "tile"
        changed[1]["manifest.json"] = r.encode_manifest(changed[2])
        changed[0]["run_sha256"]["manifest.json"] = r.gate.sha(changed[1]["manifest.json"])
        with self.assertRaisesRegex(ValueError, "outside manifest.build"):
            r.compare(fixture("old"), changed)

    def test_numerics_and_future_fields_must_remain_equal(self):
        for name, value in (("steps", [{"position": 4, "top1": 22, "top2": 8}]),
                            ("fed_back_tokens", 508), ("numeric_valid", 1),
                            ("cpu_only_state", [{"k": "a"*64}]), ("scripts_sha256", {}),
                            ("new_field", "extra")):
            with self.subTest(name=name):
                record = fixture("new")
                record[0][name] = value
                with self.assertRaisesRegex(ValueError, "reference.json"):
                    r.compare(fixture("old"), record)

    def test_bad_pin_stops_before_generator(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path/"reference.json").write_bytes(b"{}\n")
            fake = path/"must-not-run"
            fake.write_text("#!/bin/sh\nexit 98\n")
            fake.chmod(0o700)
            task = subprocess.run([sys.executable, "-IBSO", r.__file__, "--precision", "w4a8",
                                   "--archive", path, "--sha256", "0"*64, "--source", path,
                                   "--stack", path, "--generator", fake], capture_output=True, timeout=10)
            self.assertNotEqual(task.returncode, 0)
            self.assertEqual(task.stdout, b"")
            self.assertIn(b"untrusted reference.json", task.stderr)

    def test_build_identity_is_read_without_execution(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            gen = folder/"siant-qwen-generate"
            module = folder/"siant_qwen.py"
            engine = folder/"siant-qwen-prefix-engine"
            for f in (gen, engine, folder/"siant_qwen_layer.py", folder/"siant_image.py"):
                f.write_bytes(b"fixture")
            build = fixture("live")[0]["build"]
            module.write_text(f"raise AssertionError('do not import')\nBUILD = {build!r}\n")
            observed, hashes = r.runtime(gen)
            self.assertEqual(observed, build)
            engine.write_bytes(b"other")
            self.assertNotEqual(r.runtime(gen)[1], hashes)
            for bad in ("BUILD = {}", "BUILD = foo()", "BUILD = 1\nBUILD = 2"):
                module.write_text(bad)
                with self.assertRaises(ValueError):
                    r.runtime(gen)

    def test_no_published_success_after_failed_generation(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            args = SimpleNamespace(generator=path, archive=path, source=path, precision="w4a8",
                                   short=False, sha256="x")
            seen = []

            def fail(args, commands, folder):
                seen.append(folder)
                (folder/"logits.partial").write_bytes(b"partial")
                raise ValueError("forced rejection")

            driver = SimpleNamespace(compact_session=lambda: nullcontext(), run_experiment=fail)
            with patch.dict(sys.modules, {"qwen_greedy_512": driver}), patch.object(r, "archive"), \
                    patch.dict(r.gate.budget.PINS, {}, clear=True), \
                    patch.object(r, "runtime", return_value=({}, {})), self.assertRaisesRegex(ValueError, "forced"):
                r.replay(args)
            self.assertEqual(len(seen), 1)
            self.assertFalse(seen[0].exists())

    def test_child_stdout_suppressed_and_fd_restored(self):
        cmd = ("import os, sys\nsys.path.insert(0, sys.argv[1])\n"
               "import replay_qwen_greedy_512 as r\n"
               "with r.quiet_stdout():\n    os.write(1,b'child detail')\n"
               "os.write(1,b'one line\\n')\n")
        task = subprocess.run([sys.executable, "-IBSO", "-c", cmd, HERE],
                              capture_output=True, check=True, timeout=10)
        self.assertEqual(task.stdout, b"one line\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
