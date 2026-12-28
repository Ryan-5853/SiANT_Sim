#!/usr/bin/env python3
"""List or verify the frozen D5 replay inputs without importing an ML framework."""
from argparse import ArgumentParser
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
from pathlib import Path
import stat
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import quality_audit_assets as lock

sys.path.insert(0, str(lock.ROOT / "tools/models"))
import siant_image as image


@dataclass(frozen=True)
class Asset:
    scope: str
    path: str
    size: int
    sha256: str
    purpose: str


# Only sizes and descriptions missing from the frozen input registries.
OLD_SIZES = {"canonical": 13627, "channel8": 18669, "channel4": 18629, "row4": 18541}
SEARCH = {
    lock.CHANNEL + "/search/search.json": (28889, "channel selection record"),
    lock.CHANNEL + "/search/w8a8.json": (190835, "W8A8 channel powers"),
    lock.CHANNEL + "/search/w4a8.json": (176501, "W4A8 channel powers"),
    lock.ROW + "/search/search.json": (5641, "row selection record"),
    lock.ROW + "/search/steps.f32": (622080, "W4A8 fitted row scales"),
}
CORPORA = {
    "smollm2-corpus.json": (708, "eight fixed samples"),
    "channel-balance.json": (4263, "calibration, selection and 24 holdout samples"),
}
# The independent output recorded in docs/progress/quality-audit.md.
REPORT = Asset("report", "quality.json", 514988,
               "f6233e7d1a0d7f2c6a354c0919161bc3de49932633a7c634706c4add1ce23d5b",
               "optional replay report supplied separately via --report")


def inventory():
    lock.need(lock.REVISION == image.REVISION, "source revision mismatch")
    for filename, (size, digest) in image.SOURCES.items():
        yield Asset("models", f"{lock.SOURCE}/{filename}", size, digest, "original HF checkpoint")
    for name, directory in lock.IMAGES.items():
        precision = Path(directory).name
        build = {"channel8": image.balanced_manifest, "channel4": image.balanced_manifest,
                 "row4": image.row_manifest}.get(name, image.manifest)
        manifest = build(precision, lock.WEIGHTS[name])
        raw = (image.canonical(manifest) + "\n").encode()
        lock.need(sha256(raw).hexdigest() == lock.MANIFESTS[name], f"inconsistent {name} manifest")
        yield Asset("models", f"{directory}/manifest.json", len(raw), lock.MANIFESTS[name], f"{name} layout")
        yield Asset("models", f"{directory}/weights.bin", image.WEIGHTS[precision], lock.WEIGHTS[name],
                    f"{name} weights")
        yield Asset("models", f"{directory}/tokenizer.json", *image.SOURCES["tokenizer.json"],
                    f"{name} tokenizer")
    for key, path in lock.LEGACY.items():
        yield Asset("models", path, OLD_SIZES[key], lock.REPORTS[key], f"{key} legacy quality report")
    for path, digest in lock.TABLES.items():
        size, purpose = SEARCH[path]
        yield Asset("models", path, size, digest, purpose)
    for name, digest in lock.CORPORA.items():
        size, purpose = CORPORA[name]
        yield Asset("repository", f"configs/models/{name}", size, digest, purpose)


def inspect_file(path, asset):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return "not a regular file"
        if info.st_size != asset.size:
            return f"size mismatch (got {info.st_size}, expected {asset.size})"
        digest = image.file_digest(path, asset.size)
        if digest != asset.sha256:
            return f"SHA-256 mismatch (got {digest}, expected {asset.sha256})"
    except FileNotFoundError:
        return "missing"
    except (ValueError, OSError) as error:
        return str(error)
    return None


def collect(models, report):
    listing = models is None
    assets = list(inventory())
    if listing or report is not None:
        assets.append(REPORT)
    files = []
    problems = 0
    for asset in assets:
        entry = asdict(asset)
        if not listing:
            if asset.scope == "report":
                path = report
            else:
                root = lock.ROOT if asset.scope == "repository" else models
                path = root / asset.path
            error = inspect_file(path, asset)
            entry["verified"] = error is None
            if error:
                entry["error"] = error
                problems += 1
        files.append(entry)
    return dict(schema="siant-quality-restore-v1", revision=lock.REVISION,
                operation="list" if listing else "check", files=files,
                expected_bytes=sum(item.size for item in assets),
                problems=None if listing else problems,
                verified=None if listing else problems == 0)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="list required assets and the optional output")
    mode.add_argument("--models", type=Path, help="SIANT_QUALITY_MODELS root for all six images and inputs")
    parser.add_argument("--report", type=Path, help="also verify SIANT_QUALITY_REPORT at this file path")
    parser.add_argument("--json", action="store_true", help="emit a machine-readable inventory with results")
    args = parser.parse_args()
    if args.list and args.report is not None:
        parser.error("--report requires --models")
    result = collect(args.models, args.report)
    if args.json:
        print(json.dumps(result, indent=2))
    elif args.list:
        print("scope\tpath\tbytes\tsha256\tpurpose")
        for item in result["files"]:
            print("{scope}\t{path}\t{size}\t{sha256}\t{purpose}".format(**item))
    else:
        for item in result["files"]:
            if not item["verified"]:
                print("{scope}/{path}: {error}".format(**item), file=sys.stderr)
        print(f"{len(result['files'])} files, {result['expected_bytes']} expected bytes, "
              f"{result['problems']} problems (replay report {'included' if args.report else 'omitted'})")
    return int(result["verified"] is False)


if __name__ == "__main__":
    sys.exit(main())
