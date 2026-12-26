"""Unpack only the pinned Ubuntu Jammy amd64 QEMU package set. No network or package installation."""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools/firmware"))
from config import Invalid, publish  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("archives", type=Path, help="目录内应有 jammy.sha256 列出的六份 .deb")
parser.add_argument("destination", type=Path, help="新的本机工具目录")
args = parser.parse_args()
try:
    with publish(args.destination) as folder:
        for line in Path(__file__).with_name("jammy.sha256").read_text().splitlines():
            digest, relative = line.split()
            src = args.archives / Path(relative).name
            if not src.is_file() or src.is_symlink() or src.stat().st_size > 12000000:
                sys.exit(f"Invalid package file {src.name}")
            raw = src.read_bytes()
            if sha256(raw).hexdigest() != digest:
                sys.exit(f"Package mismatch {src.name}")
            copy = folder.parent / src.name
            copy.write_bytes(raw)
            subprocess.run(["dpkg-deb", "-x", copy, folder], check=True)
except (Invalid, OSError, subprocess.CalledProcessError) as exc:
    sys.exit(str(exc))
