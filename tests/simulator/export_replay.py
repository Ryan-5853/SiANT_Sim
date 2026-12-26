#!/usr/bin/env python3
"""Export a bounded four-node functional replay for the independent C interpreter."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from siant_image import load_manifest, require


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def run(args):
    out = args.output
    require(not out.exists() or (out.is_dir() and not any(out.iterdir())),
            "expected a new or empty output directory")
    parts = args.ids.split(",")
    size = 512 if args.model == "smollm2" else 16
    require(1 <= len(parts) <= size and all(re.fullmatch(r"0|[1-9][0-9]{0,4}", x) for x in parts),
            "expected comma-separated token IDs within the context")
    tokens = list(map(int, parts))
    require(max(tokens) < (49152 if args.model == "smollm2" else 64), "token ID out of range")
    image, image_sha = "-", None
    if args.model == "smollm2":
        require(args.manifest is not None, "SmolLM2 needs --manifest")
        spec = load_manifest(args.manifest, verify_image=True)
        require(spec["precision"] == args.precision, "wrong image precision")
        image = args.manifest.absolute().with_name(spec["image"]["file"])
        image_sha = spec["image"]["sha256"]
    else:
        require(args.manifest is None, "Tiny has no external image")
    engine = Path(__file__).resolve().with_name("siant-export-replay-engine")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as root:
        proc = subprocess.run([engine, args.model, args.precision, args.schedule, args.norm_policy,
                               image, *parts], cwd=root, capture_output=True, text=True)
        require(proc.returncode == 0, proc.stderr.strip() or "replay engine failed")
        meta = json.loads(proc.stdout)
        folder = Path(root)
        meta.update(schema_version="0.1", isa_version="0.1", numeric=True, timed=False,
                    precision=args.precision, schedule=args.schedule, norm_policy=args.norm_policy,
                    input_ids=tokens, image_sha256=image_sha,
                    layout_sha256=digest(folder / "layout.json"),
                    replay_sha256=digest(folder / "replay.jsonl"))
        (folder / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        for name in ("layout.json", "replay.jsonl", "metadata.json"):
            (folder / name).rename(out / name)
        print(f"{meta['workload_batches']} workload frames, "
              f"{meta['checkpoint_bytes']} checkpoint bytes, {meta['commands']} commands")


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--model", choices=("tiny-zero", "tiny-dense", "smollm2"), required=True)
    p.add_argument("--manifest", type=Path, help="locked SmolLM2 manifest.json")
    p.add_argument("--precision", choices=("f32", "w8a8", "w4a8"), required=True)
    p.add_argument("--schedule", choices=("serial", "row-sharded", "batched", "pipeline", "paired"),
                   default="pipeline")
    p.add_argument("--norm-policy", choices=("stream", "distributed", "resident"), default="stream")
    p.add_argument("--ids", required=True, help="comma-separated input token IDs")
    p.add_argument("--output", type=Path, required=True, help="empty or new output directory")
    try:
        run(p.parse_args())
    except (OSError, ValueError) as error:
        print(f"siant-export-replay: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
