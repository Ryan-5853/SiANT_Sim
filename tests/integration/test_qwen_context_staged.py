#!/usr/bin/env python3
"""Linux private-directory lifecycle tests. No model, simulator or NumPy required."""
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import ctypes
import errno
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/experiments"))
import qwen_context_staged as q


def fixture(args):
    """Stand in for the full scan, including one real-length row and four hashes."""
    root = args.output
    (root/"run").mkdir(parents=True)
    row = bytes(248320*4)
    (root/"run/logits.bin").write_bytes(row)
    hashes = {}
    for name in ("run/manifest.json", "run/layout.json", "run/result.json", "reference.json"):
        data = json.dumps({"fixture": name}).encode()
        (root/name).write_bytes(data)
        hashes[name] = sha256(data).hexdigest()
    doc = dict(positions=1, numeric_valid=True, hashes=hashes, logits_sha256=sha256(row).hexdigest())
    (root/"context-report.json").write_text(json.dumps(doc))
    print(json.dumps(doc))


@unittest.skipUnless(sys.platform == "linux", "requires Linux renameat2")
class Publication(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/"case"
        self.args = Namespace(output=self.out)
        self.stdout, self.stderr = StringIO(), StringIO()

    def attempt(self, scan=fixture):
        with patch.object(q.frozen, "scan", scan), redirect_stdout(self.stdout), redirect_stderr(self.stderr):
            q.staged(self.args)

    def test_success_and_readback(self):
        self.attempt()
        self.assertEqual(list(self.root.iterdir()), [self.out])
        marker = (self.out/q.REPORT).read_bytes()
        self.assertEqual(json.loads(self.stdout.getvalue()), json.loads(marker))
        q.readback(self.out, marker)
        for file in ("run/logits.bin", "run/layout.json", "reference.json", q.REPORT):
            path = self.out/file
            old = path.read_bytes()
            path.write_bytes(bytes([old[0]^1])+old[1:])
            with self.subTest(name=file), self.assertRaises(ValueError):
                q.readback(self.out, marker)
            path.write_bytes(old)

    def test_failed_reference_then_retry(self):
        def fail(args):
            (args.output/"run").mkdir(parents=True)
            (args.output/"run/logits.bin").write_bytes(bytes(248320*4))
            (args.output/"reference.json").write_text(json.dumps(
                dict(status="MISMATCH", first_mismatch=dict(position=0, index=43), top1=[999])))
            raise ValueError("independent Qwen reference failed")

        with self.assertRaisesRegex(ValueError, "independent"):
            self.attempt(fail)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertIn('"index": 43', self.stderr.getvalue())
        self.assertNotIn("top1", self.stderr.getvalue())
        self.assertEqual(self.stdout.getvalue(), "")
        self.attempt()
        self.assertTrue((self.out/q.REPORT).is_file())

    def test_interrupted_write(self):
        for error in (subprocess.TimeoutExpired("generator", 1), SystemExit(128+signal.SIGTERM)):
            def fail(args):
                args.output.mkdir()
                (args.output/"logits.partial").write_bytes(b"partial")
                raise error

            with self.assertRaises(type(error)):
                self.attempt(fail)
            self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_objects_preserved(self):
        for name in ("empty", "file", "dangling"):
            path = self.root/name
            self.args.output = path
            if name == "empty":
                path.mkdir()
            elif name == "file":
                path.write_text("keep")
            else:
                path.symlink_to("not-present")
            inode = path.lstat().st_ino
            with self.assertRaisesRegex(ValueError, "already exists"):
                self.attempt(lambda _: self.fail("must not start"))
            self.assertEqual(path.lstat().st_ino, inode)
        self.assertEqual((self.root/"file").read_text(), "keep")

    def test_raced_empty_directory(self):
        def race(args):
            fixture(args)
            self.out.mkdir()
            self.inode = self.out.stat().st_ino

        with self.assertRaises(FileExistsError):
            self.attempt(race)
        self.assertEqual(list(self.root.iterdir()), [self.out])
        self.assertEqual(self.out.stat().st_ino, self.inode)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(self.stdout.getvalue(), "")

    def test_no_rename_fallback(self):
        with patch.object(q.ctypes, "CDLL", return_value=object()), self.assertRaises(OSError) as info:
            self.attempt(lambda _: self.fail("must not start"))
        self.assertEqual(info.exception.errno, errno.ENOSYS)

        def cross_device(*args):
            ctypes.set_errno(errno.EXDEV)
            return -1

        with patch.object(q, "rename_exclusive", return_value=cross_device), self.assertRaises(OSError) as info:
            self.attempt()
        self.assertEqual(info.exception.errno, errno.EXDEV)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.stdout.getvalue(), "")

    def test_corrupt_private_archive_never_published(self):
        def corrupt(args):
            fixture(args)
            (args.output/"run/logits.bin").write_bytes(b"truncated")

        with self.assertRaises(ValueError):
            self.attempt(corrupt)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.stdout.getvalue(), "")

    def test_published_read_error_keeps_caller_directory(self):
        with patch.object(q, "readback", side_effect=[None, OSError("disk")]), \
                self.assertRaisesRegex(ValueError, "readback failed, directory preserved"):
            self.attempt()
        self.assertTrue((self.out/q.REPORT).is_file())
        self.assertEqual(self.stdout.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
