"""Compare a seven-position prefix from both live firmware controllers on Linux."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    build = args.build.resolve(strict=True)
    manifest = args.manifest.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="siant-compare-512-", dir=build) as scratch:
        reference = Path(scratch)/"short.json"
        # The standard run includes a static re-export and an independent CPU reference.
        subprocess.run([
            sys.executable, "-B", here/"check_feedback.py", "--engine", build/"bin/siant-feedback-engine",
            "--driver", build/"tests/firmware/libsiant-fw-replay.so", "--exporter", build/"bin/siant-export-replay",
            "--model", "smollm2", "--precision", "w4a8", "--schedule", "paired",
            "--manifest", manifest, "--scratch", scratch, "--output", reference,
        ], check=True, cwd=scratch)
        # Only the test wrapper accepts a reference, and it reads it after engine exit.
        subprocess.run([
            sys.executable, "-B", here/"test_firmware_512.py", "--smoke",
            "--source", here.parents[1], "--build", build, "--manifest", manifest,
            "--reference", reference, "--output", Path(scratch)/"checked.json",
        ], check=True, cwd=scratch)


if __name__ == "__main__":
    main()
