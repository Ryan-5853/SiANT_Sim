#!/usr/bin/env python3
"""Collect the small, pinned inputs used by the offline SiANT review on Linux."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render


def write_new(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(data)


def publish(src, dest):
    # Do not repurpose even an empty directory created by another export.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    render.require(rename is not None, "Linux renameat2 is required for an exclusive export")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(src), -100, os.fsencode(dest), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), dest)


def copy_inputs(runs, generation, info, dest):
    total = 0
    pins = render.pinned_inputs(info)
    for name, pin in sorted(pins.items()):
        path = generation/Path(name).name if name.startswith("d9387a0/") else runs/name
        data = render.checked_bytes(path)
        render.require(render.sha(data) == pin, f"changed input: {name}")
        write_new(dest/"evidence/runs"/name, data)
        total += len(data)
    return len(pins), total


def assemble(args):
    dest = args.output.absolute()
    render.require(not os.path.lexists(dest), f"output already exists: {dest}")
    source = args.generation or args.runs/"d9387a0"
    index = render.read(source/"index.json", args.index_sha256)
    render.require(index["schema"] == "siant-generation-evidence-v1" and
                   all(index[key] is False for key in ("timed", "hardware_verified", "deployable",
                                                       "raw_checkpoints_included", "raw_kv_included")),
                   "generation index scope")
    info = dict(revision=args.revision, hal=index["review_sha256"], wire=index["wire_sha256"],
                timing="4bb19551c3552e601a6f1d90fb9b2e3c1e4c6b79e9ed950592a55e9b1727493a",
                preview=args.preview)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent, prefix=".siant-review-") as temp:
        stage = Path(temp)/"report"
        count, size = copy_inputs(args.runs, source, info, stage)
        metadata = (json.dumps(info, sort_keys=True, indent=2) + "\n").encode("ascii")
        write_new(stage/"review.json", metadata)
        template = (render.ROOT/"review.html.in").read_text(encoding="utf-8")
        content = render.render(stage/"evidence", info, template)
        write_new(stage/"SiANT-Review.html", content)
        render.require((stage/"SiANT-Review.html").read_bytes() == content and
                       (stage/"review.json").read_bytes() == metadata, "readback failed")
        publish(stage, dest)
    print(json.dumps(dict(html_sha256=render.sha(content), inputs=count, input_bytes=size,
                          index_sha256=args.index_sha256, **info), sort_keys=True))


def terminate(signum, frame):
    signal.signal(signum, signal.SIG_IGN)
    raise SystemExit(128+signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--generation", type=Path, help="alternate d9387a0 evidence directory")
    parser.add_argument("--index-sha256", required=True, help="trusted generation index digest")
    parser.add_argument("--revision", required=True, help="full source commit from the release checkout")
    parser.add_argument("--output", type=Path, required=True, help="new report directory")
    parser.add_argument("--preview", action="store_true", help="label a partial review for internal testing")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Use Linux for collection. Verification via render.py --check is portable.")
    signal.signal(signal.SIGTERM, terminate)
    try:
        assemble(args)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError) as error:
        parser.exit(1, f"review export: {error}\n")


if __name__ == "__main__":
    main()
