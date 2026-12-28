#!/usr/bin/env python3
"""Publish a new self-contained Linux review, after the complete acceptance matrix."""
import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import collect
import release_checks as qa
from release_checks import digest, require
import release_evidence as ev
import verify_release as verify

LABEL = "SiANT-Linux-"


def copy_plain(src, dest):
    require(not src.is_symlink() and src.is_file(), f"invalid input {src}")
    collect.write_new(dest, src.read_bytes())


def snapshot(checkout, home):
    """Use the same Git archive as acceptance.py, excluding all untracked work."""
    revision = qa.git(checkout, "rev-parse", "refs/heads/main").decode().strip()
    require(qa.git(checkout, "rev-parse", "HEAD").decode().strip() == revision and
            qa.git(checkout, "rev-parse", "--show-toplevel").decode().strip() == str(checkout),
            "run from the main checkout's tools/review")
    require(not qa.git(checkout, "status", "--porcelain", "--untracked-files=no"), "tracked changes")
    archive = qa.git(checkout, "archive", "--format=tar", revision)
    archive_sha = qa.render.sha(archive)
    src = home/"source"
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        for item in tar:
            if item.isdir():
                continue
            path = src/qa.relative(item.name)
            require(item.isreg(), f"nonregular archive entry {item.name}")
            collect.write_new(path, tar.extractfile(item).read())
            path.chmod(0o755 if item.mode & 0o111 else 0o644)
    qa.compare_source(src, archive)
    changes = qa.git(checkout, "diff", "--no-renames", "--name-status", qa.BASE, revision)
    collect.write_new(home/"changes.tsv", changes)
    qa.git(checkout, "bundle", "create", str((home/qa.BUNDLE).absolute()),
           "HEAD", "refs/heads/main", "refs/tags/design-v0.1")
    return revision, archive_sha


def receipts(home, matrix, revision, archive_sha):
    qa.receipts(matrix, revision, archive_sha, digest(home/"source"/verify.LAB))
    for name, path in qa.files(matrix).items():
        copy_plain(path, home/"acceptance"/name)


def stage_inputs(home, runs, suite, host, revision, pins):
    """Assemble the same complete, compact evidence for CTest and publication."""
    legacy = runs/qa.BASE[:7]/"deliverables"/(LABEL+qa.BASE[:7])
    generation = runs/ev.GENERATION
    _, manifest = ev.host_files(host, pins["host"])
    for name, pin in qa.BOARD.items():
        copy_plain(ev.checked(legacy/name, pin), home/"board"/name)
    # Assemble only under the private release work tree. The destination becomes
    # visible after the ZIP has been unpacked and checked from scratch.
    with redirect_stdout(io.StringIO()):
        collect.assemble(argparse.Namespace(output=home/"offline", runs=runs, generation=generation,
                                          index_sha256=pins["generation"], revision=revision, preview=False))
    for name in ("SiANT-Review.html", "review.json", "evidence"):
        collect.publish(home/"offline"/name, home/name)
    (home/"offline").rmdir()
    ev.supplement(home/"evidence", runs, legacy/"evidence/runs", generation, suite, pins["generation"])
    ev.copy_pinned(host, home/"evidence/host", manifest)


def assemble(home, assets, matrix, host):
    pins = ev.trusted()
    runs = assets/"runs"
    suite = assets/"out/st/h723ze-suite-v3"
    revision, archive_sha = snapshot(ev.SOURCE, home)
    receipts(home, matrix, revision, archive_sha)
    stage_inputs(home, runs, suite, host, revision, pins)
    info = verify.describe(home, revision, archive_sha, git=False, manager=False)
    collect.write_new(home/"metadata.json", (json.dumps(info, sort_keys=True, indent=2)+"\n").encode())
    collect.write_new(home/"README.md", verify.readme(info))
    collect.write_new(home/"SHA256SUMS", qa.manifest(home))
    verify.inventory(home)
    return revision


def label_for(revision):
    require(re.fullmatch("[0-9a-f]{40}", revision), "revision")
    return LABEL+revision[:7]


def write_zip(package, path, revision, timestamp):
    prefix = label_for(revision)
    when = datetime.fromtimestamp(timestamp, timezone.utc).timetuple()[:6]
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as output:
        for name, file in qa.files(package).items():
            entry = zipfile.ZipInfo(prefix+"/"+name, when)
            entry.create_system = 3
            mode = 0o755 if file.stat().st_mode & 0o111 else 0o644
            entry.external_attr = (stat.S_IFREG | mode) << 16
            output.writestr(entry, file.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)


def roundtrip(package, path, fresh, revision):
    """Only expand the archive we just wrote, against a fixed inventory and sizes."""
    prefix = label_for(revision)
    original = qa.files(package)
    with zipfile.ZipFile(path) as archive:
        require(archive.namelist() == [prefix+"/"+n for n in original], "ZIP names or order")
        for (name, file), entry in zip(original.items(), archive.infolist()):
            mode = entry.external_attr >> 16
            require(stat.S_ISREG(mode) and entry.file_size == file.stat().st_size and
                    bool(mode & 0o111) == bool(file.stat().st_mode & 0o111), f"ZIP entry {name}")
            data = archive.read(entry)
            require(data == file.read_bytes(), f"ZIP readback {name}")
            dest = fresh/name
            collect.write_new(dest, data)
            dest.chmod(0o755 if mode & 0o111 else 0o644)
    return qa.check_files(fresh, digest(package/"SHA256SUMS"))


def publish(output, assets, matrix, host):
    require(not os.path.lexists(output), f"output exists {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".siant-release-", dir=output.parent) as tmp:
        work = Path(tmp)
        package, stage, fresh = work/"package", work/"delivery", work/"unpacked"
        stage.mkdir()
        revision = assemble(package, assets, matrix, host)
        when = int(qa.git(ev.SOURCE, "log", "-1", "--format=%ct", revision))
        archive = stage/(label_for(revision)+".zip")
        write_zip(package, archive, revision, when)
        count = roundtrip(package, archive, fresh, revision)
        proof = verify.verify(fresh, digest(package/"SHA256SUMS"), git=True, manager=True)
        require(proof["files"] == count and proof["revision"] == revision, "restored identity")
        for name in ("SiANT-Review.html", "README.md"):
            copy_plain(fresh/name, stage/name)
        proof.update(zip_sha256=digest(archive), zip_bytes=archive.stat().st_size, archive=archive.name,
                     html_sha256=digest(stage/"SiANT-Review.html"))
        collect.write_new(stage/"verification.json", (json.dumps(proof, indent=2, sort_keys=True)+"\n").encode())
        collect.write_new(stage/"SHA256SUMS", qa.manifest(stage))
        require(qa.check_files(stage) == 4, "outer inventory")
        collect.publish(stage, output)
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--assets", required=True, type=Path, help="Linux lab root")
    parser.add_argument("--host", required=True, type=Path, help="frozen eight-session Host archive")
    parser.add_argument("--acceptance", required=True, type=Path, help="six compact receipt directories")
    parser.add_argument("--output", required=True, type=Path, help="new delivery directory")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("use Linux to publish")
    signal.signal(signal.SIGTERM, collect.terminate)
    try:
        proof = publish(args.output.absolute(), args.assets.absolute(), args.acceptance.absolute(),
                        args.host.absolute())
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError, ParseError, tarfile.TarError,
            zipfile.BadZipFile, subprocess.SubprocessError) as error:
        if getattr(error, "stderr", None):
            print(error.stderr[-1024:], file=sys.stderr)
        parser.exit(1, f"delivery failed: {error}\n")
    print(json.dumps(proof, sort_keys=True))


if __name__ == "__main__":
    main()
