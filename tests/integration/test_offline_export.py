#!/usr/bin/env python3
"""Use private subprocesses and tiny payloads to test the Linux exporter's ownership boundaries."""
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
LAUNCH = ROOT / "tools/models/offline_export.py"
EXPORTERS = {
    "smollm2": ["--source", "missing", "--precision", "f32"],
    "qwen": ["--decoder", "--source", "missing"],
}

# Exercise both real CLI parsers, staging contexts and final renames. Only the
# numerical writer is replaced in the child. No source models are accessed.
CHILD = r"""
import argparse, signal, runpy, sys
from pathlib import Path

launcher, mode, *args = sys.argv[1:]
parse = argparse.ArgumentParser.parse_args
rename = Path.rename


def stop():
    signal.raise_signal(signal.SIGTERM)


def write(source, destination, precision):
    assert source == Path("missing") and precision in ("f32", True)
    assert not Path("target").exists()
    destination.mkdir(exist_ok=True)
    with (destination/"example.bin").open("xb") as out:
        out.write(b"partial")
        if mode == "write":
            stop()
        if mode == "repeat":
            try:
                stop()
            finally:
                stop()
        if mode == "error":
            raise OSError(28, "fixture full")
        if mode == "interrupt":
            raise KeyboardInterrupt
        out.write(b"-finished")
    return {"image": {}, "precision": "f32"}


def inject(self, *args, **kwargs):
    result = parse(self, *args, **kwargs)
    module = sys.modules["__main__"]
    name = Path(module.__file__).name
    if name == "offline_export.py" and mode == "startup":
        stop()
    if name == "smollm2.py":
        module.build_image = write
    if name == "qwen_attention.py":
        module.run = write
    return result


def publish(source, target):
    assert Path(target).absolute() == Path("target").absolute()
    if mode == "before":
        stop()
    result = rename(source, target)
    if mode == "after":
        stop()
    return result


argparse.ArgumentParser.parse_args = inject
Path.rename = publish
sys.argv = [launcher, *args]
runpy.run_path(launcher, run_name="__main__")
"""


@unittest.skipUnless(sys.platform == "linux", "Linux signals")
class ExportTermination(unittest.TestCase):
    def child(self, folder, kind, mode):
        args = [sys.executable, "-IBS", "-c", CHILD, LAUNCH, mode, kind, *EXPORTERS[kind], "--output", "target"]
        return subprocess.run(args, cwd=folder, text=True, capture_output=True, timeout=10)

    def test_partial_outputs_never_published(self):
        for kind in EXPORTERS:
            for mode in ("startup", "write", "repeat", "before", "error", "interrupt"):
                with self.subTest(kind=kind, mode=mode), TemporaryDirectory(dir=Path.cwd()) as tmp:
                    root = Path(tmp)
                    keep = root / ".siant-existing"
                    keep.mkdir()
                    (keep / "example.bin").write_bytes(b"user data")
                    proc = self.child(root, kind, mode)
                    if mode == "error":
                        self.assertIn("fixture full", proc.stderr)
                        self.assertNotEqual(proc.returncode, 0)
                    elif mode == "interrupt":
                        self.assertIn("KeyboardInterrupt", proc.stderr)
                        self.assertNotEqual(proc.returncode, 0)
                    else:
                        self.assertEqual(proc.returncode, 128 + signal.SIGTERM, proc.stderr)
                    self.assertEqual(list(root.iterdir()), [keep])
                    self.assertEqual((keep / "example.bin").read_bytes(), b"user data")

    def test_published_directory_survives_and_retries_refuse(self):
        for kind in EXPORTERS:
            for mode, expected in (("after", 143), ("complete", 0)):
                with self.subTest(kind=kind, mode=mode), TemporaryDirectory(dir=Path.cwd()) as tmp:
                    root = Path(tmp)
                    proc = self.child(root, kind, mode)
                    self.assertEqual(proc.returncode, expected, proc.stderr)
                    target = root / "target"
                    self.assertEqual(list(root.iterdir()), [target])
                    self.assertEqual((target / "example.bin").read_bytes(), b"partial-finished")
                    retry = self.child(root, kind, "complete")
                    self.assertNotEqual(retry.returncode, 0)
                    self.assertIn("new", retry.stderr)
                    self.assertEqual(list(root.iterdir()), [target])
                    self.assertEqual((target / "example.bin").read_bytes(), b"partial-finished")

    def test_only_fixed_script_paths_and_operations(self):
        # This dispatch-only check needs no NumPy or frameworks.
        with patch.object(sys, "path", [str(LAUNCH.parent), *sys.path]):
            import offline_export as runner
        expected = {
            "smollm2": ("models/smollm2.py", "convert"),
            "channel": ("models/channel_convert.py",),
            "row": ("models/row_convert.py",),
            "qwen": ("reference/qwen_attention.py", "export"),
            "qwen-quant": ("reference/qwen_quant.py",),
        }
        self.assertEqual(set(runner.EXPORTS), set(expected))
        for name, (path, *operation) in expected.items():
            argv = [str(LAUNCH), name, "--output", "relative path"]
            script = ROOT / "tools" / path
            with self.subTest(name=name), patch.object(sys, "argv", argv), patch.object(sys, "path", sys.path[:]), \
                    patch.object(signal, "signal"), patch.object(runner.runpy, "run_path") as run:
                runner.main()
                run.assert_called_once_with(str(script), run_name="__main__")
                self.assertEqual(sys.argv, [str(script), *operation, "--output", "relative path"])
                self.assertEqual(sys.path[0], str(script.parent))

    def test_not_a_general_launcher(self):
        for unknown in ("fetch", "export", "../reference/qwen_attention.py", "python3", "combined_w4"):
            with self.subTest(unknown=unknown), TemporaryDirectory(dir=Path.cwd()) as tmp:
                proc = subprocess.run([sys.executable, "-IBS", LAUNCH, unknown], cwd=tmp, timeout=10,
                                      capture_output=True, text=True)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn("invalid choice", proc.stderr)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_operation_is_fixed(self):
        for kind, operation in (("smollm2", "convert"), ("qwen", "export")):
            proc = subprocess.run([sys.executable, "-IBS", LAUNCH, kind, "--help"], timeout=10,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(".py " + operation, proc.stdout)
            self.assertNotIn("fetch", proc.stdout)


if __name__ == "__main__":
    unittest.main()
