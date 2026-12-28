"""Independent checks for the SiANT Linux delivery. No board tools or model libraries."""
from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import acceptance
from acceptance import digest, require
import render

DESIGN = "6e5eba744aac7623f91146b7c3c6e600829f64d1"
BASE = "0aaad35345b5d523033cce8661cc6a2b52562db2"
BOARD = {
    "SiANT-H723ZE.html": "24bd3845ae6259c241825f0b9fdf39bb434f3855d6d03d2af5062dccfc15786b",
    "SiANT-H723ZE-LQFP144.csv": "40d7b0963fc522e31dcf8741a884ef3394a6e73ee2b8147def166b4d19b8a734",
}
PROFILES = ("release", "debug", "sanitize", "offline", "cross", "lab")
BUNDLE = "SiANT-Sim.bundle"
HEX = re.compile("[0-9a-f]{64}")


def distinct(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, f"duplicate JSON key {name}")
        result[name] = value
    return result


def read(file):
    return json.loads(file.read_bytes(), object_pairs_hook=distinct,
                      parse_constant=lambda v: require(False, f"unexpected number {v}"))


def identical(a, b):
    def normalized(o):
        return json.dumps(o, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return normalized(a) == normalized(b)


def relative(name):
    """Only portable relative paths with one spelling can be listed or copied."""
    p = PurePosixPath(name)
    require(p.parts and p.as_posix() == name and not p.is_absolute() and ".." not in p.parts and
            not any(c in name for c in "\\\r\n\t:\x00"), f"invalid package name {name!r}")
    return p


def files(root):
    require(root.is_dir() and not root.is_symlink(), f"directory {root}")
    result = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), f"unexpected link {path}")
        if path.is_dir():
            continue
        require(path.is_file(), f"not a regular file {path}")
        name = path.relative_to(root).as_posix()
        relative(name)
        result[name] = path
    require(len({n.casefold() for n in result}) == len(result), f"ambiguous names under {root}")
    return result


def parse_list(data):
    out = {}
    for line in data.decode("utf-8").splitlines():
        pin, sep, name = line.partition("  ")
        require(sep and HEX.fullmatch(pin) and name not in out, f"bad checksum entry {name!r}")
        relative(name)
        out[name] = pin
    return out


def manifest(root):
    inventory = files(root)
    require("SHA256SUMS" not in inventory, "existing checksum list")
    return "".join(f"{digest(f)}  {name}\n" for name, f in inventory.items()).encode("utf-8")


def check_files(root, expected=None):
    found = files(root)
    record = found.pop("SHA256SUMS")
    if expected is not None:
        require(digest(record) == expected, "wrong checksum list")
    wanted = parse_list(record.read_bytes())
    require(wanted and wanted.keys() == found.keys(), "unlisted or missing package files")
    for name, pin in wanted.items():
        require(digest(found[name]) == pin, f"changed package file {name}")
    return len(wanted)


def board(folder):
    require(files(folder).keys() == BOARD.keys(), "board inventory")
    for name, pin in BOARD.items():
        require(digest(folder/name) == pin, f"historical board appendix {name}")
    html = (folder/"SiANT-H723ZE.html").read_text(encoding="utf-8")
    pins = (folder/"SiANT-H723ZE-LQFP144.csv").read_bytes()
    data = json.loads(html.split('<script id="evidenceData" type="application/json">', 1)[1].split("</script>", 1)[0])
    require(data["csv"].encode() == pins, "embedded pin table")
    table = list(csv.DictReader(io.StringIO(pins.decode("utf-8"), newline="")))
    require([row["position"] for row in table] == [str(i) for i in range(1, 145)], "LQFP144 pin order")
    require([{k: "" if v is None else str(v) for k, v in pin.items()} for pin in data["pins"]] == table,
            "pin fields in HTML")
    return len(table)


def git(folder, *args):
    # Do not let the calling shell's worktree or index redirect these read-only commands.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(["git", "-C", str(folder), *args], env=env, stdin=subprocess.DEVNULL)


def compare_source(root, tar):
    inventory = files(root)
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as arc:
        for item in arc:
            if item.isdir():
                continue
            name = relative(item.name).as_posix()
            require(item.isreg() and name in inventory and name not in seen, f"unexpected source {name}")
            require(arc.extractfile(item).read() == inventory[name].read_bytes(), f"source differs {name}")
            seen.add(name)
    require(seen == inventory.keys(), "source inventory")
    return len(seen)


def check_git(root, revision, archive_sha):
    """No checkout, hooks, or install. Validate history, source and the original decisions."""
    with TemporaryDirectory() as tmp:
        repo = Path(tmp)
        bundle = root/BUNDLE
        git(repo, "init", "--bare", "-q")
        git(repo, "bundle", "verify", str(bundle.resolve()))
        git(repo, "fetch", "-q", "--no-tags", str(bundle.resolve()),
            "refs/heads/main:refs/heads/main", "refs/tags/design-v0.1:refs/tags/design-v0.1")
        git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
        git(repo, "fsck", "--full", "--no-reflogs")
        require(git(repo, "rev-parse", "refs/heads/main").decode().strip() == revision, "main")
        require(git(repo, "rev-parse", "refs/tags/design-v0.1^{commit}").decode().strip() == DESIGN, "tag")
        git(repo, "merge-base", "--is-ancestor", BASE, revision)
        git(repo, "merge-base", "--is-ancestor", DESIGN, BASE)
        def decisions(commit):
            text = git(repo, "show", commit+":README.md").decode("utf-8")
            return text.split("## 已确认的决策\n", 1)[1].split("\n## ", 1)[0]
        require(decisions(DESIGN) == decisions(revision), "D1-D7 changed")
        changes = git(repo, "diff", "--no-renames", "--name-status", BASE, revision)
        require(changes == (root/"changes.tsv").read_bytes(), "change list")
        tar = git(repo, "archive", "--format=tar", revision)
        require(render.sha(tar) == archive_sha, "Git export differs, check Git version and tar settings")
        return compare_source(root/"source", tar)


def test_output(cases, key):
    name = "integration."+key
    match = [item for item in cases if item.get("name") == name]
    require(len(match) == 1 and match[0].get("status") == "run" and
            all(match[0].find(k) is None for k in ("error", "skipped", "failure")), f"test result {name}")
    return match[0].findtext("system-out", "")


def receipt(folder, profile, revision, archive_sha, lab_profile_sha):
    """Reconcile inventory, tests, Node counters and exact logs for one configuration."""
    data = read(folder/"acceptance.json")
    require(profile in PROFILES and identical(data["schema_version"], 1), "receipt version")
    lab = profile == "lab"
    web = lab or profile in ("offline", "cross")
    require(data["preset"] == ("cross" if lab else profile) and data["compact"] is True and
            data["laboratory"] is lab and data["cubemx_rebuild"] is lab, f"{profile} settings")
    require(data["revision"] == revision and data["source_sha256"] == archive_sha, f"{profile} source")
    require(all(data[k] is False for k in ("flashed", "measured_hardware", "deployable")), "offline scope")
    wanted = {"ctest.xml", "ctest.log", "configure.log", "build.log", "archive.log", "export.log", "inventory.log"}
    if web:
        wanted.add("npm.log")
    if lab:
        wanted.add("rebuild.log")
        require(data["inputs_sha256"] == lab_profile_sha, "lab inputs")
    else:
        require("inputs_sha256" not in data and "rebuild_tests" not in data, "unexpected lab fields")
    require(data["sha256"].keys() == wanted and files(folder).keys() == wanted | {"acceptance.json"},
            f"{profile} receipt inventory")
    for name in sorted(wanted):
        require(digest(folder/name) == data["sha256"][name], f"{profile}/{name}")
    inv = read(folder/"inventory.log")
    xml = ET.parse(folder/"ctest.xml").getroot()
    result = acceptance.reconcile(inv, xml, web)
    require(identical(result["ctest_passed"], data["ctest_passed"]) and
            identical(result.get("node"), data.get("node")), f"{profile} counters")
    require(xml.tag == "testsuite" and int(xml.get("tests")) == result["ctest_passed"] and
            all(int(xml.get(k, "0")) == 0 for k in ("failures", "errors", "skipped", "disabled")),
            f"{profile} JUnit totals")
    interpreter = data["python"]
    py = [r["command"][0] for r in inv["tests"] if r["name"] == "p1.fill"]
    require(py == [interpreter["executable"]] and re.fullmatch(r"3\.\d+\.\d+", interpreter["version"]),
            "interpreter mismatch")
    names = {r["name"] for r in inv["tests"]}
    required = {"p1.fill", "integration.acceptance", "integration.acceptance_cancel",
                "integration.offline_review_guards", "p5.attention_all_probe", "p5.layer0_probe"}
    if lab:
        required.update({"integration.quant_layer0", "integration.quant_attention_all",
                         "integration.decoder_digest_replay", "integration.stream_archive",
                         "integration.board_suite", "integration.cubemx_bind", "integration.quality_replay"})
        rebuilt = acceptance.node_counts((folder/"rebuild.log").read_text(encoding="utf-8"))
        require(rebuilt["tests"] == 3 and identical(rebuilt, data["rebuild_tests"]), "CubeMX rebuild")
        result.update(rebuild_tests=rebuilt)
    require(required <= names, f"{profile} missing {sorted(required-names)}")
    return result


def receipts(directory, revision, archive_sha, profile_sha):
    require(not directory.is_symlink() and {p.name for p in directory.iterdir()} == set(PROFILES),
            "incomplete acceptance matrix")
    return {p: receipt(directory/p, p, revision, archive_sha, profile_sha) for p in PROFILES}
