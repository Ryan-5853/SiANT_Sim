#!/usr/bin/env python3
"""Verify the original Linux generation files in place, using the published small archives.

The optional inventory lists only files needed by this check. It never classifies
anything else in the lab as unused or safe to delete.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release_checks as qa
import release_evidence as ev
from release_checks import require

POINT = 4 * (30 * (5*576 + 2*192) + 49152)  # 147072 binary32 values per position
MATRIX = 4 * 30 * 192


def add(files, name, pin, size=None):
    qa.relative(name)
    require(name not in files and isinstance(pin, str) and qa.HEX.fullmatch(pin), f"invalid or repeated input {name}")
    require(size is None or type(size) is int and size > 0, f"invalid byte count {name}")
    files[name] = (pin, size)


def matrices(files, directory, report, length):
    pair = report["final_kv_sha256"]
    require(set(pair) == {"keys.bin", "values.bin"}, f"cache pair {directory}")
    for key, digest in pair.items():
        add(files, f"{directory}/{key}", digest, length*MATRIX)


def segment_files(directory, pins):
    files = {}
    for name, digest in pins.items():
        if not name.startswith("cases/"):
            continue
        rel = qa.relative(name)
        require(len(rel.parts) == 4 and rel.name == "report.json", f"segment path {name}")
        report = qa.read(ev.checked(directory/rel, digest))
        past, count = report["past"], report["count"]
        require(type(past) is int and type(count) is int and past >= 0 and count >= 1
                and past+count <= 512 and rel.parent.name == f"{past:03d}-{count:02d}", name)
        parent = rel.parent.as_posix()
        add(files, name, digest)
        add(files, parent+"/checkpoints.bin", report["checkpoints_sha256"], count*POINT)
        # A segment that fills the context does not publish a next prefix.
        meta = report["next_metadata_sha256"]
        if past+count < 512:
            add(files, parent+"/next/metadata.json", meta)
            matrices(files, parent+"/next", report, past+count)
        else:
            require(meta is None, "unexpected terminal metadata")
    return files


def session_files(directory, manifest):
    files = {}
    for name, item in manifest["files"].items():
        # The portable log omits the timing trailer. Validate its original
        # bytes on the lab machine, including that trailer.
        if name.startswith("logs/") and name.endswith(".log"):
            item = manifest["sessions"][qa.relative(name).stem]["original_log"]
        add(files, name, item["sha256"], item["bytes"])
    for tag in manifest["sessions"]:
        parent = f"cases/{tag}"

        def report(rel):
            return qa.read(ev.checked(directory/rel, files[rel][0]))

        for start in range(0, 512, 16):
            prefix = f"{parent}/through-{start+15:03d}"
            page = report(prefix+"/report.json")
            require(qa.identical([page["past"], page["count"]], [start, 16]), prefix)
            add(files, prefix+"/checkpoints.bin", page["checkpoints_sha256"], 16*POINT)
        matrices(files, parent+"/terminal", report(parent+"/report.json"), 512)
    return files


def inventory(runs, host, pins):
    segments = runs/ev.GENERATION
    record = ev.generation_files(segments, pins["generation"])
    ev.exact(segments, record)
    manifest, _ = ev.host_files(host, pins["host"])
    parts = segment_files(segments, record)
    sessions = session_files(host, manifest)
    require(len(parts) == 372*2 + 330*3 and len(sessions) == 8*(39+32+2), "incomplete archives")
    return {"resume": parts, "steady": sessions}


def totals(files):
    raw = json.dumps(files, separators=(",", ":"), sort_keys=True).encode("utf-8")
    binary = [size for name, (_, size) in files.items() if name.endswith(".bin")]
    return dict(files=len(files), binary_files=len(binary), binary_bytes=sum(binary),
                inventory_sha256=hashlib.sha256(raw).hexdigest())


def summary(table):
    return dict(schema="siant-generation-storage-1", hardware_verified=False, inference_repeated=False,
                **{key: totals(group) for key, group in table.items()})


def verify(folder, files):
    """Hash only the listed regular files. Stream large files in 1 MiB blocks."""
    base = folder.resolve(strict=True)
    require(base.is_dir(), f"missing directory {folder}")
    for name, (pin, size) in sorted(files.items()):
        path = base/qa.relative(name)
        require(path.resolve(strict=True) == path and path.is_file(), f"indirect input {name}")
        require(size is None or path.stat().st_size == size, f"length differs: {path}")
        ev.checked(path, pin)


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--assets", required=True, type=Path, help="Linux lab asset root")
    p.add_argument("--inputs", type=Path, default=ev.SOURCE/"configs/acceptance/linux-lab.json")
    p.add_argument("--list", action="store_true", help="list expected SHA-256 and paths only, without reading raw data")
    args = p.parse_args()
    try:
        pins = ev.trusted()
        paths = qa.acceptance.assets(args.assets.absolute(), args.inputs)
        table = inventory(Path(paths["SIANT_FEEDBACK_RUNS"]), Path(paths["SIANT_HOST_ARCHIVE_DIR"]), pins)
        for key, rows in table.items():
            directory = Path(paths["SIANT_"+key.upper()+"_RUNTIME"])
            if args.list:
                for name, (digest, _) in sorted(rows.items()):
                    print(digest, directory/name, sep="  ")
            else:
                verify(directory, rows)
        if not args.list:
            print(json.dumps(summary(table), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError) as error:
        p.exit(1, f"input audit: {error}\n")


if __name__ == "__main__":
    main()
