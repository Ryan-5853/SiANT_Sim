#!/usr/bin/env python3
"""Model-free tests by default. Supply --models and --report for a real restoration drill."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_quality_restore as restore


def run_cli(*args):
    return subprocess.run([sys.executable, "-IBS", HERE / "check_quality_restore.py", *args],
                          text=True, capture_output=True, check=False)


class TestRestore(unittest.TestCase):
    def test_listing_needs_no_external_assets(self):
        proc = run_cli("--list", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertIsNone(result["verified"])
        self.assertEqual(result["expected_bytes"], 1342175549)
        self.assertEqual(Counter(e["scope"] for e in result["files"]), Counter(models=33, repository=2, report=1))
        files = {(e["scope"], e["path"]): e for e in result["files"]}
        self.assertEqual(len(files), len(result["files"]))
        for item in files.values():
            self.assertNotIn("verified", item)
            self.assertGreater(item["size"], 0)
            self.assertTrue(item["purpose"])
            self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
            self.assertFalse(Path(item["path"]).is_absolute())
            self.assertNotIn("..", Path(item["path"]).parts)
        self.assertEqual(files["models", "93efa2f097d5/f32/weights.bin"]["size"], 538060032)
        self.assertEqual(files["models", "smollm2-w4-row-v1/search/steps.f32"]["size"], 622080)
        self.assertEqual(files["models", "quality-01.json"]["size"], 13627)
        self.assertEqual(files["report", "quality.json"]["size"], 514988)

    def test_missing_root_does_not_skip_repository_or_report(self):
        with TemporaryDirectory(dir=Path.cwd()) as temp:
            root = Path(temp) / "not-created"
            proc = run_cli("--models", root, "--report", root / "absent.json", "--json")
            self.assertEqual(proc.returncode, 1, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertFalse(result["verified"])
            self.assertEqual(result["problems"], 34)
            for item in result["files"]:
                if item["scope"] == "repository":
                    self.assertTrue(item["verified"])
                else:
                    self.assertEqual(item["error"], "missing")
            self.assertFalse(root.exists())

    def test_no_report_and_read_only_diagnostics(self):
        with TemporaryDirectory(dir=Path.cwd()) as temp:
            root = Path(temp)
            old = root / "quality-01.json"
            old.write_bytes(b"{}")
            proc = run_cli("--models", root)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(len(proc.stderr.splitlines()), 33)
            self.assertIn("quality-01.json: size mismatch", proc.stderr)
            self.assertIn("93efa2f097d5/w8a8/weights.bin: missing", proc.stderr)
            self.assertIn("35 files", proc.stdout)
            self.assertIn("report omitted", proc.stdout)
            self.assertEqual(list(root.iterdir()), [old])
            self.assertEqual(old.read_bytes(), b"{}")

    def test_chunk_boundary_renamed_report_and_failures(self):
        payload = b"A" * (1 << 20) + b"x"
        digest = sha256(payload).hexdigest()
        assets = [restore.Asset("models", "mapped/" + name, len(payload), digest, name)
                  for name in ("first", "second", "third", "fourth")]
        report = restore.Asset("report", "quality.json", 2, sha256(b"ok").hexdigest(), "external")
        with TemporaryDirectory(dir=Path.cwd()) as temp, patch.object(restore, "inventory", return_value=assets), \
                patch.object(restore, "REPORT", report):
            root = Path(temp)
            data = root / "canonical"
            data.mkdir()
            (root / "mapped").symlink_to(data, target_is_directory=True)
            for asset in assets:
                (root / asset.path).write_bytes(payload)
            record = root / "renamed.json"
            record.write_bytes(b"ok")
            self.assertTrue(restore.collect(root, record)["verified"])
            (data / "first").unlink()
            (data / "second").write_bytes(payload[:-1])
            (data / "third").write_bytes(payload[:-1] + b"y")
            (data / "fourth").unlink()
            (data / "fourth").symlink_to(data / "third")
            record.write_bytes(b"no")
            result = restore.collect(root, record)
            self.assertEqual(result["problems"], 5)
            expected = ["missing", "size mismatch", "SHA-256 mismatch", "not a regular file", "SHA-256 mismatch"]
            for item, message in zip(result["files"], expected, strict=True):
                self.assertTrue(item["error"].startswith(message))

    def test_explicit_root_or_listing(self):
        for args in ([], ["--list", "--models", "."], ["--list", "--report", "ignored"]):
            self.assertEqual(run_cli(*args).returncode, 2)


def restored_layout():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    models = args.models.absolute()
    check = unittest.TestCase()
    with TemporaryDirectory(dir=Path.cwd()) as temp:
        old, new = Path(temp) / "manual", Path(temp) / "restored"
        old.mkdir()
        (new / "sources").mkdir(parents=True)
        for manual, frozen in (("canonical", "93efa2f097d5"), ("balanced", "smollm2-channel-v1"),
                               ("fitted", "smollm2-w4-row-v1")):
            (old / manual).symlink_to(models / frozen, target_is_directory=True)
            (new / frozen).symlink_to(old / manual, target_is_directory=True)
        (new / restore.lock.SOURCE).symlink_to(models / restore.lock.SOURCE, target_is_directory=True)
        raw = restore.lock.locked(models / "quality-01.json", restore.lock.REPORTS["canonical"], 13627)
        legacy = old / "quality.json"
        legacy.write_bytes(raw)
        (new / "quality-01.json").hardlink_to(legacy)
        proc = run_cli("--models", new, "--report", args.report, "--json")
        check.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        check.assertTrue(json.loads(proc.stdout)["verified"])
        # This is the 13 KiB temporary copy, never a link to the input report.
        legacy.write_bytes(raw[:-1] + b" ")
        proc = run_cli("--models", new, "--report", args.report, "--json")
        check.assertEqual(proc.returncode, 1, proc.stderr)
        failed = [e for e in json.loads(proc.stdout)["files"] if not e["verified"]]
        check.assertEqual([e["path"] for e in failed], ["quality-01.json"])
        check.assertIn("SHA-256 mismatch", failed[0]["error"])
    print("36 restored files verified, same-size change to legacy report correctly isolated")


if __name__ == "__main__":
    if "--models" in sys.argv or "--report" in sys.argv:
        restored_layout()
    else:
        unittest.main()
