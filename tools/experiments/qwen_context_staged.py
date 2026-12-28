#!/usr/bin/env python3
"""Run the frozen Qwen context audit privately and publish a new replay directory on Linux."""
import argparse
from contextlib import redirect_stdout
import ctypes
import errno
from io import StringIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qwen_context as frozen
from siant_image import checked_open, file_digest, read_json, require

REPORT = "context-report.json"
HASHED = ("run/manifest.json", "run/result.json", "run/layout.json", "reference.json")
ERRORS = (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError)


def rename_exclusive():
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as exc:
        raise OSError(errno.ENOSYS, "renameat2 required for exclusive publication") from exc
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    return rename


def publish(rename, source, target):
    # Linux AT_FDCWD and RENAME_NOREPLACE. Never fall back to copy or replace.
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        code = ctypes.get_errno()
        raise OSError(code, "exclusive renameat2: "+os.strerror(code), target)


def small(path):
    with checked_open(path, limit=1 << 20) as stream:
        return stream.read()


def readback(target, marker):
    raw = small(target/REPORT)
    require(raw == marker, "changed context report")
    doc = read_json(raw)
    require(set(doc["hashes"]) == set(HASHED), "wrong report file list")
    for name in HASHED:
        path = target/name
        require(file_digest(path, path.stat().st_size) == doc["hashes"][name], "changed "+name)
    digest = file_digest(target/"run/logits.bin", doc["positions"]*248320*4)
    require(digest == doc["logits_sha256"], "changed logits")


def diagnostic(folder):
    # A genuine numeric mismatch has a useful first coordinate even though the
    # reference process returned nonzero. Keep only that small diagnostic.
    try:
        report = read_json(small(folder/"reference.json"))
    except (ValueError, OSError):
        return
    keys = ("status", "positions", "logits_sha256", "mismatches", "first_mismatch")
    print("reference", json.dumps({k: report.get(k) for k in keys})[:1024], file=sys.stderr)


def staged(args):
    target = args.output.absolute()
    require(not os.path.lexists(target), f"output already exists: {target}")
    rename = rename_exclusive()
    target.parent.mkdir(exist_ok=True, parents=True)
    messages = StringIO()
    with TemporaryDirectory(dir=target.parent, prefix=".qwen-context-") as root:
        work = Path(root)/"archive"
        options = argparse.Namespace(**vars(args))
        options.output = work
        try:
            with redirect_stdout(messages):
                frozen.scan(options)
        except ERRORS:
            diagnostic(work)
            raise
        marker = small(work/REPORT)
        readback(work, marker)
        publish(rename, work, target)
    # Once published the directory belongs to the caller, including on an I/O error.
    try:
        readback(target, marker)
    except ERRORS as exc:
        raise ValueError(f"published {target}, readback failed, directory preserved: {exc}") from exc
    sys.stdout.write(messages.getvalue())


def terminate(signum, frame):
    signal.signal(signum, signal.SIG_IGN)
    raise SystemExit(128+signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for arg in ("generator", "stack", "decoder", "output"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--precision", choices=("w8a8", "w4a8"), required=True)
    parser.add_argument("--positions", type=int, default=512)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Linux renameat2 is required")
    signal.signal(signal.SIGTERM, terminate)
    try:
        staged(args)
    except ERRORS as exc:
        parser.exit(1, f"Qwen context: {str(exc)[:1200]}\n")


if __name__ == "__main__":
    main()
