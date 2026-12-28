#!/usr/bin/env python3
"""Cross-check six compact decoder suites against the d4273f8 ledger archive."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[2]
# Image directory, historical precision order, original suite and CSV pins, then
# the compact data pin. Only compiler/build metadata is excluded from the latter.
CASES = {
    "canonical": ("93efa2f097d5", ("f32", "w8a8", "w4a8"),
                  "698769de93c1815617893b4f7f3d6d0505423a19ae73b23e103ce17be65619ac",
                  "324f80c09993b9ec9f2c0350736898de461b378f4d0b620d5f69bbbbe446741c",
                  "0058caf48998fb546273cf96a0e19589c2f40986c9f8b0e04f5b44a8b3645bb6"),
    "balanced": ("smollm2-channel-v1", ("w8a8", "w4a8"),
                 "ccd4f1474ac34ac2f88b21c0edc43a8eb9cd20c2e827593c7dd594b521a84a88",
                 "b04a39c3175da8736a8872298f773f9927c0cb4131f531370c720d5e6565e545",
                 "a761b725ff70f0e0a45097389a0caf8f32b1bd00e223984103faa606e15b901e"),
    "fitted": ("smollm2-w4-row-v1", ("w4a8",),
               "98d37bf66b52e12c9d4ce1ddfbef40c4be690495f5243876beea3c02f025ab2e",
               "6b2c3f83c3e8ba5788212048de72489fe11a72fc71fe23f226f6b26fdd793df4",
               "8b82153a8afc426ff0fcf80ab8700016718a31a475f867b62c52a7fb7d1b6d29"),
}
CHUNK = 1 << 20


def require(condition, label):
    if not condition:
        raise ValueError(label)


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def unique(pairs):
    data = dict(pairs)
    require(len(pairs) == len(data), "duplicate key in JSON")
    return data


def small(path, pin=None):
    with path.open("rb") as source:
        raw = source.read(CHUNK + 1)
    require(len(raw) <= CHUNK, f"oversize report: {path}")
    if pin:
        require(hashlib.sha256(raw).hexdigest() == pin, f"changed report: {path}")
    return raw


def digest(path):
    state = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(CHUNK):
            state.update(block)
    return state.hexdigest()


def check_ledger(stream, row):
    """Stream the actual bytes once, checking both segment boundaries and the full pin."""
    whole = hashlib.sha256()
    total = count = 0
    for index, pos in enumerate(row["positions"]):
        label = f"{row['key']} position {index}"
        require(pos["position"] == index and pos["first_batch"] == count + 1,
                label + ": first batch")
        size = pos["batches_bytes"]
        require(type(size) is int and size > 0, label + ": bytes")
        part = hashlib.sha256()
        lines = 0
        while size:
            block = stream.read(min(CHUNK, size))
            require(block, label + ": truncated ledger")
            size -= len(block)
            total += len(block)
            lines += block.count(b"\n")
            part.update(block)
            whole.update(block)
        count += lines
        require(block.endswith(b"\n") and lines == pos["batch_count"] and count == pos["last_batch"],
                label + ": batch boundary")
        require(part.hexdigest() == pos["batches_sha256"], label + ": changed batches")
    require(not stream.read(1) and total == row["batches_bytes"] and count == row["batch_count"],
            row["key"] + ": ledger length")
    require(whole.hexdigest() == row["ledger_sha256"], row["key"] + ": ledger digest")


def compare(old, new, description):
    # Compare JSON types as well as values (True is not a substitute for 1).
    for key, value in old.items():
        if key not in ("build", "results"):
            require(key in new and encode(new[key]) == encode(value), f"{description}: {key}")


def stable_pin(suite):
    data = dict(suite, results=[{k: v for k, v in row.items() if k != "build"}
                                for row in suite["results"]])
    return hashlib.sha256(encode(data)).hexdigest()


def check_case(name, previous, reports, ledgers, revision):
    _, precisions, suite_pin, csv_pin, compact_pin = CASES[name]
    require({p.name for p in reports.iterdir()} == {"suite.json", "metrics.csv"},
            f"{name}: unexpected compact output")
    old = json.loads(small(previous/"suite.json", suite_pin), object_pairs_hook=unique)
    require(small(previous/"metrics.csv", csv_pin) == small(reports/"metrics.csv"),
            f"{name}: changed CSV")
    data = json.loads(small(reports/"suite.json"), object_pairs_hook=unique)
    compare(old, data, name)
    rows = data["results"]
    require(len(old["results"]) == len(rows) == 3 * len(precisions), f"{name}: row count")
    for before, row in zip(old["results"], rows, strict=True):
        compare(before, row, name + "/" + before["key"])
        build = row["build"]
        require(isinstance(build, dict) and set(build) == set(before["build"])
                and all(isinstance(value, str) for value in build.values())
                and build["revision"] and build == rows[0]["build"], f"{name}: build metadata")
        if revision:
            require(build["revision"] == revision, f"{name}: revision")
    require(stable_pin(data) == compact_pin, f"{name}: compact evidence changed")
    if ledgers:
        for row in rows:
            run = previous/row["key"]/"run"
            with (run/"batches.jsonl").open("rb") as stream:
                check_ledger(stream, row)
            steps = json.loads(small(run/"summary.json"), object_pairs_hook=unique)["positions"]
            for before, pos in zip(steps, row["positions"], strict=True):
                compare(before, pos, name + "/" + row["key"])
            if row["numeric_checked"]:
                require(digest(run/"validation.json") == row["validation_sha256"],
                        row["key"] + ": validation vectors")
    return rows


def archived(folder, pin):
    index = json.loads(small(folder/"index.json", pin), object_pairs_hook=unique)
    expected = {f"{case}/{file}" for case in CASES for file in ("suite.json", "metrics.csv")}
    require(index["schema"] == "siant-decoder-digest-history-1"
            and index["measured_hardware"] is False and index["frame_replayable"] is False
            and set(index["files"]) == expected, "compact index")
    for name in sorted(expected):
        raw = small(folder/name)
        require(hashlib.sha256(raw).hexdigest() == index["files"][name], f"archive mismatch: {name}")
    return index["receipt"]


def verify(args, folder):
    reference = archived(folder, args.archive_sha256) if args.archive_sha256 else None
    rows = []
    for name, (images, precisions, *_) in CASES.items():
        output = folder/name
        if args.simulator:
            subprocess.run([sys.executable, "-IB", ROOT/"tools/experiments/decoder_suite.py",
                            "--compact", "--simulator", args.simulator, "--images", args.models/images,
                            "--precisions", *precisions, "--output", output],
                           check=True, stdout=sys.stderr)
        rows.extend(check_case(name, args.history/name, output, args.ledgers, args.revision))
    require(all(row["build"] == rows[0]["build"] for row in rows), "mixed builds")
    receipt = dict(build=rows[0]["build"], cases=len(rows), archived_ledgers_scanned=args.ledgers,
                   replay_positions=sum(r["past"] for r in rows if not r["numeric_checked"]),
                   numeric_positions=sum(r["past"] for r in rows if r["numeric_checked"]),
                   ordered_elements=sum(r.get("elements", 0) for r in rows),
                   batches=sum(r["batch_count"] for r in rows), bytes=sum(r["batches_bytes"] for r in rows),
                   measured_hardware=False, native_f32_checked=False)
    if reference is not None:
        # The archived receipt describes the original full scan, even in reports-only mode.
        require(encode(reference) == encode(dict(receipt, archived_ledgers_scanned=True)),
                "archive receipt mismatch")
    print(json.dumps(receipt, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--history", required=True, type=Path, help="d4273f8 archive root")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--reports", type=Path, help="existing compact reports")
    mode.add_argument("--simulator", type=Path, help="rebuild all six variants in a temporary directory")
    parser.add_argument("--models", type=Path)
    parser.add_argument("--ledgers", action="store_true", help="also stream historical batches and validations")
    parser.add_argument("--revision", help="require the exact build revision")
    parser.add_argument("--archive-sha256", help="also check a published index, file list and build receipt")
    args = parser.parse_args()
    if args.archive_sha256 is not None and (not args.reports or len(args.archive_sha256) != 64):
        parser.error("--archive-sha256 needs a SHA-256 pin and --reports")
    if bool(args.simulator) != bool(args.models):
        parser.error("supply --models together with --simulator")
    try:
        if args.reports:
            verify(args, args.reports)
        else:
            with TemporaryDirectory(prefix="decoder-audit-") as scratch:
                verify(args, Path(scratch))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"decoder history: {error}\n")


if __name__ == "__main__":
    main()
