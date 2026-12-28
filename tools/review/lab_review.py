#!/usr/bin/env python3
"""Exercise a fresh Linux delivery from the original lab inputs without publishing it."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import collect
import release
import release_evidence as ev
import release_checks as qa
from release_checks import identical, require

MANAGER = ev.SOURCE/"apps/manager"
VIEWS = (1440, 390, 320, 768)
EXPECTED = dict(engine="chromium", widths=[1440, 320], sessions=8, round_trips=2,
                models=6, records=218, routes=24, full_segment_routes=3,
                unique_segment_positions=1725, overlap_positions=27)


def node(tool, *argv, timeout=180):
    env = dict(os.environ)
    env.pop("SIANT_REVIEW_MANAGER", None)
    proc = subprocess.run(["node", tool, *argv], env=env, text=True, capture_output=True,
                          check=True, stdin=subprocess.DEVNULL, timeout=timeout)
    return proc.stdout


def reconcile(host, standalone, inputs, original, compact, proof):
    require(host["schema"] == "siant-host-archive-v1" and host["sessions"] == 8 and
            host["files"] == inputs["files"]-1 == 312 and
            host["manifest_sha256"] == inputs["manifest_sha256"] and
            host["compared_to_original"] is True and
            identical(standalone, dict(host, compared_to_original=False)), "Host copy and original")
    require(compact["attention_format"] == "shared" and
            identical(original, dict(compact, attention_format="original")), "original and compact feedback")
    require(identical(proof, dict(compact, browser=EXPECTED)), "browser and command line")
    return dict(archive_bytes=host["bytes"], session_files=host["files"], manager=proof["browser"])


def screens(lines):
    matches = [line for line in lines.splitlines() if "HAL sessions and segments" in line]
    require(matches == [f"{w} OK 218 HAL sessions and segments" for w in VIEWS], "offline browser coverage")
    return list(VIEWS)


def exercise(home, runs, suite, host, steady, revision):
    pins = ev.trusted()
    release.stage_inputs(home, runs, suite, host, revision, pins)
    folder = home/"evidence"
    review = ev.validate_review(home, revision, pins["generation"])
    inputs = ev.validate_host(folder, review, pins["host"])
    qa.board(home/"board")
    compact = ev.check_manager(folder, review, pins["host"])

    def check(tool, *args):
        return json.loads(node(tool, *args), object_pairs_hook=qa.distinct)

    archive = MANAGER/"host-archive.mjs"
    full = check(archive, "verify", host, steady)
    standalone = check(archive, "verify", folder/"host")
    flags = ["--host-archive-sha256", pins["host"], "--hal-review-sha256", review["review_sha256"]]
    original = check(MANAGER/"verify-evidence.mjs", "--feedback", runs, "--host-archive", host, *flags)
    visible = check(ev.SOURCE/"tests/webui/verify-delivery.mjs", "--feedback", folder/"runs",
                    "--host-archive", folder/"host", *flags)
    result = reconcile(full, standalone, inputs, original, compact, visible)
    widths = screens(node(HERE/"verify_ui.mjs", home/"SiANT-Review.html", timeout=360))
    return dict(schema="siant-lab-review-1", revision=revision, review=review, host=inputs,
                offline_widths=widths, hardware_verified=False, deployable=False, **result)


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("runs", "suite", "host", "steady"):
        p.add_argument("--"+name, type=Path, required=True)
    p.add_argument("--revision", required=True)
    args = p.parse_args()
    if sys.platform != "linux":
        p.error("use the Linux lab")
    signal.signal(signal.SIGTERM, collect.terminate)
    try:
        with TemporaryDirectory(prefix="siant-lab-review-") as tmp:
            proof = exercise(Path(tmp), args.runs.absolute(), args.suite.absolute(), args.host.absolute(),
                             args.steady.absolute(), args.revision)
        print(json.dumps(proof, sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError, subprocess.SubprocessError) as exc:
        if getattr(exc, "stderr", None):
            print(exc.stderr[-1600:], file=sys.stderr)
        p.exit(1, f"lab review failed: {exc}\n")


if __name__ == "__main__":
    main()
