#!/usr/bin/env python3
"""Rebuild both offline IRQ captures, retaining only the verified test result."""
from argparse import ArgumentParser
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check_service_archive import digest, expect, need, read


def main():
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--bundle", type=Path, required=True)
    cli.add_argument("--sha256", required=True)
    inputs = ("st-root", "suite", "wheel", "qemu-root")
    for name in inputs:
        cli.add_argument("--"+name, type=Path, required=True)
    args = cli.parse_args()
    folder = args.bundle
    names = {"summary.json", "evidence.json"}
    need(folder.is_dir() and not folder.is_symlink() and
         {f.name for f in folder.iterdir()} == names | {"index.json"}, "unexpected archive contents")
    index = json.loads(read(folder/"index.json", args.sha256))
    expect(index, schema="siant.irq.review.v1", deployable=False, hardware_verified=False,
           source_revision="d9c51460426b5e5e9f6645685a0e9327980cd6a7")
    need(set(index["files"]) == names, "missing archive entry")
    files = {k: read(folder/k, v, 4 << 20) for k, v in index["files"].items()}
    data = json.loads(files["summary.json"])
    expect(data, ok=True, deployable=False, hardware_verified=False,
           evidence_sha256=digest(files["evidence.json"]))
    need([row["rx"] for row in data["results"]] == [0, 2] and
         all(len(row["cases"]) == 20 and row["denied"] == 23 for row in data["results"]),
         "unexpected route or case inventory")
    program = HERE.parent/"firmware/port/test_irq19.py"
    command = [sys.executable, "-B", program]
    for name in inputs:
        command.extend(["--"+name, getattr(args, name.replace("-", "_"))])
    with TemporaryDirectory(prefix="irq-receipt-") as stage:
        for name, raw in files.items():
            (Path(stage)/name).write_bytes(raw)
        report = subprocess.run([*command, "--verify", stage], check=True, stdout=subprocess.PIPE)
        need(report.stdout == files["summary.json"], "printed summary differs")
    print(json.dumps(dict(archive_valid=True, cases=40, rejected=46,
                          hardware_verified=False, deployable=False)))


if __name__ == "__main__":
    main()
