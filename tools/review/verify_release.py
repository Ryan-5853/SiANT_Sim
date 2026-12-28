#!/usr/bin/env python3
"""Recheck an extracted SiANT Linux package from its own compact inputs."""
import argparse
from pathlib import Path
import re
import subprocess
import sys
from xml.etree.ElementTree import ParseError

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release_checks as qa
from release_checks import digest, identical, require
import release_evidence as ev
import numeric_results
import delivery_results

LAB = "configs/acceptance/linux-lab.json"
PACK = "siant-linux-review-v1"
TOP = {"README.md", "source", "changes.tsv", qa.BUNDLE, "acceptance", "evidence", "board",
       "metadata.json", "review.json", "SiANT-Review.html", "SHA256SUMS"}


def children(folder):
    require(folder.is_dir() and not folder.is_symlink(), f"invalid directory {folder}")
    return {p.name for p in folder.iterdir()}


def inventory(home):
    require(children(home) == TOP, "delivery layout")
    require(children(home/"evidence") == {"runs", "host", "suite"}, "evidence layout")
    for name in ("source", "acceptance", "evidence", "board"):
        require((home/name).is_dir(), f"missing {name}")
    require(all((home/p).is_file() for p in TOP-{"source", "acceptance", "evidence", "board"}),
            "expected delivery files")


def readme(data):
    results = data["profiles"]
    rows = []
    for name in qa.PROFILES:
        value = results[name]
        nodes = value.get("node", {}).get("pass", "—")
        rebuild = value.get("rebuild_tests", {}).get("pass", "—")
        rows.append(f"| {name} | {value['ctest_passed']} | {nodes} | {rebuild} |")
    text = (HERE/"LINUX.md.in").read_text(encoding="utf-8")
    for key, value in (("REV", data["revision"]), ("TESTS", "\n".join(rows)),
                       ("HOST", data["host"]["manifest_sha256"]), ("HAL", data["review"]["review_sha256"]),
                       ("INDEX", data["review"]["generation_sha256"])):
        token = "@@"+key+"@@"
        require(token in text, f"missing template value {key}")
        text = text.replace(token, value)
    require("@@" not in text, "unresolved README")
    return text.encode("utf-8")


def source_summary(home, revision, archive_sha, git):
    require(re.fullmatch("[0-9a-f]{40}", revision) and qa.HEX.fullmatch(archive_sha), "source identity")
    if git:
        count = qa.check_git(home, revision, archive_sha)
    else:
        count = len(qa.files(home/"source"))
    rows = (home/"changes.tsv").read_bytes().splitlines()
    require(rows and count > 0, "empty source or change list")
    return {"source_files": count, "changed_paths": len(rows),
            "changes_sha256": digest(home/"changes.tsv"), "bundle_sha256": digest(home/qa.BUNDLE)}


def describe(home, revision, archive_sha, *, git, manager):
    records = source_summary(home, revision, archive_sha, git)
    profiles = qa.receipts(home/"acceptance", revision, archive_sha, digest(home/"source"/LAB))
    board = qa.board(home/"board")
    pins = ev.trusted()
    review = ev.validate_review(home, revision, pins["generation"])
    host = ev.validate_host(home/"evidence", review, pins["host"])
    numerical = numeric_results.check(home, revision)
    delivery = delivery_results.check(home, revision, review, host)
    if manager:
        ev.check_manager(home/"evidence", review, pins["host"])
    return dict(schema=PACK, revision=revision, source_sha256=archive_sha, base=qa.BASE, design=qa.DESIGN,
                **records, profiles=profiles, board=dict(pins=board, appendix_revision=qa.BASE),
                review=review, host=host, numerical=numerical, delivery=delivery,
                simulation=True, hardware_verified=False, flashed=False,
                deployable=False, native_f32_within_tolerance=False, raw_model_weights_included=False)


def verify(home, manifest_pin=None, *, git=False, manager=False):
    inventory(home)
    count = qa.check_files(home, manifest_pin)
    data = qa.read(home/"metadata.json")
    expected = describe(home, data["revision"], data["source_sha256"], git=git, manager=manager)
    require(identical(data, expected), "metadata mismatch")
    require((home/"README.md").read_bytes() == readme(expected), "instructions differ")
    return {"revision": data["revision"], "files": count, "sha256": digest(home/"SHA256SUMS"),
            "git": git, "manager": manager}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("package", type=Path, help="root of the extracted delivery")
    parser.add_argument("--manifest-sha256", help="trusted digest of the inner SHA256SUMS file")
    parser.add_argument("--git", action="store_true", help="restore the bundle to a temporary bare Git repo")
    parser.add_argument("--manager", action="store_true", help="also check the manager using Node.js")
    args = parser.parse_args()
    try:
        out = verify(args.package.absolute(), args.manifest_sha256, git=args.git, manager=args.manager)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError, ParseError,
            subprocess.SubprocessError) as error:
        if getattr(error, "stderr", None):
            print(error.stderr[-1024:], file=sys.stderr)
        parser.exit(1, f"verification failed: {error}\n")
    print(f"OK {out['revision']}  {out['files']} files  SHA256SUMS {out['sha256']}")
    print(f"Git history checked: {out['git']}. Node manager checked: {out['manager']}.")


if __name__ == "__main__":
    main()
