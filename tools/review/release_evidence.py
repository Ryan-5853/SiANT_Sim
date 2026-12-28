"""Reconcile the compact Linux evidence, including the original HAL JSON transcripts.

The report collector and the manager consume different subsets of the same data.
Read individual inputs by their pinned names. Never copy a runtime tree, a model,
a generated firmware image or the SDK.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1]
sys.path.insert(0, str(HERE))
import collect
import release_checks as qa
from release_checks import digest, identical, require
import render

GENERATION = "d9387a0"
INDEX = "dc076eb/long/full512.json"
ORACLES = ("b049142/inputs.sha256", "799a44a/inputs.sha256")
SESSIONS = {
    "steady4x": ("canonical-w4a8", 2, "steady4c"),
    "steady8x": ("canonical-w8a8", 0, "steady8p"),
}
HOSTS = {
    "steady4c": ("w4a8", "paired"), "steady4l": ("w4a8", "pipeline"),
    "steady8p": ("w8a8", "paired"), "steady8l": ("w8a8", "pipeline"),
    "steadyfp": ("f32", "paired"), "steadyfl": ("f32", "pipeline"),
}


def load_pins(path):
    return qa.parse_list(path.read_bytes())


def trusted():
    data = qa.read(HERE/"official.json")
    require(data.keys() == {"generation", "host"} and
            all(qa.HEX.fullmatch(v) for v in data.values()), "release pins")
    return data


def checked(path, pin):
    require(qa.HEX.fullmatch(pin) and path.is_file() and not path.is_symlink()
            and digest(path) == pin, f"missing or changed input {path}")
    return path


def add(target, name, pin):
    qa.relative(name)
    require(qa.HEX.fullmatch(pin) and target.get(name, pin) == pin, f"conflicting pin for {name}")
    target[name] = pin


def copy_pinned(folder, target, entries):
    """Copy missing inputs. A shared file must agree with both original references."""
    require(folder.is_dir() and not folder.is_symlink(), f"invalid input directory {folder}")
    for name, pin in entries.items():
        member = qa.relative(name)
        path = folder/member
        require(path.resolve(strict=True) == folder.resolve()/member, f"linked input {name}")
        data = render.checked_bytes(path)
        require(render.sha(data) == pin, f"wrong input {name}")
        dest = target/member
        require(dest.resolve() == target.resolve()/member, f"linked destination {name}")
        if os.path.lexists(dest):
            checked(dest, pin)
        else:
            collect.write_new(dest, data)


def exact(folder, pins):
    inventory = qa.files(folder)
    require(inventory.keys() == pins.keys(), f"unexpected or missing files in {folder}")
    for name, path in inventory.items():
        checked(path, pins[name])
    return {"files": len(pins), "bytes": sum(p.stat().st_size for p in inventory.values())}


def generation_files(folder, pin):
    """The index binds the transcripts, review and wire via three distinct fields."""
    data = qa.read(checked(folder/"index.json", pin))
    require(data["schema"] == "siant-generation-evidence-v1" and
            all(data[k] is False for k in ("timed", "hardware_verified", "deployable",
                                          "raw_checkpoints_included", "raw_kv_included")),
            "HAL archive scope")
    out = {"index.json": pin}
    for name in ("review", "wire"):
        add(out, name+".json", data[name+"_sha256"])
    for name, value in data["files"].items():
        require(name.startswith(("cases/", "sessions/")) and
                Path(name).name in ("origin.json", "report.json"), f"unrelated transcript {name}")
        add(out, name, value)
    return out


def board_pins():
    return load_pins(HERE/"suite.sha256")


def inputs(runs, info, pin):
    expected = render.pinned_inputs(info)
    for label in ("lab", "legacy"):
        for name, value in load_pins(HERE/f"feedback-{label}.sha256").items():
            add(expected, name, value)
    for ledger in ORACLES:
        for name, value in load_pins(checked(runs/ledger, expected[ledger])).items():
            add(expected, name, value)
    for name, value in generation_files(runs/GENERATION, pin).items():
        add(expected, f"{GENERATION}/{name}", value)
    return expected


def supplement(evidence, runs, legacy, generation, suite, pin):
    target = evidence/"runs"
    copy_pinned(runs, target, load_pins(HERE/"feedback-lab.sha256"))
    copy_pinned(legacy, target, load_pins(HERE/"feedback-legacy.sha256"))
    primary = load_pins(HERE/"inputs.sha256")
    for ledger in ORACLES:
        copy_pinned(runs, target, load_pins(checked(target/ledger, primary[ledger])))
    copy_pinned(generation, target/GENERATION, generation_files(generation, pin))
    copy_pinned(suite, evidence/"suite", board_pins())


def replay_pinout(evidence):
    """Derive both pin reports again from the four original CubeMX tables."""
    records = evidence/"runs/lab-h723-v3/pins"
    with TemporaryDirectory(prefix="siant-pins-") as work:
        out = Path(work)/"derived"
        run = subprocess.run(
            [sys.executable, "-E", "-B", "-S", SOURCE/"tools/boards/pin_review.py",
             "--suite", evidence/"suite", "--output", out],
            stdin=subprocess.DEVNULL, check=True, capture_output=True, text=True, timeout=30)
        for name in ("pin-review.json", "pin-review.csv"):
            require((out/name).read_bytes() == (records/name).read_bytes(), f"board pin derivation: {name}")
        result = json.loads(run.stdout)
        require(result["pinouts"] == 4 and result["positions"] == 144 and
                result["hardware_verified"] is False and
                result["acceptance_sha256"] == board_pins()["acceptance.json"], "board pin profile")
        return result


def replay(evidence, pin):
    """Rebuild the generation ledger using the six attested CubeMX files only."""
    runs = evidence/"runs"
    process = subprocess.run(
        [sys.executable, "-IBS", SOURCE/"tests/integration/generation_evidence.py",
         "--runs", runs, "--suite", evidence/"suite", "--verify", runs/GENERATION, "--index-sha256", pin],
        stdin=subprocess.DEVNULL, check=True, capture_output=True, text=True, timeout=300)
    return process.stdout.strip()


def validate_review(home, revision, pin):
    info = qa.read(home/"review.json")
    require(info["revision"] == revision and info["preview"] is False, "unreleased review")
    folder = home/"evidence"
    runs = folder/"runs"
    reports = exact(runs, inputs(runs, info, pin))
    board = exact(folder/"suite", board_pins())
    board["pinout"] = replay_pinout(folder)
    html = render.render(folder, info, (HERE/"review.html.in").read_text(encoding="utf-8"))
    require((home/"SiANT-Review.html").read_bytes() == html, "review HTML content")
    summary = replay(folder, pin)
    idx = qa.read(runs/GENERATION/"index.json")
    require(summary == f"{pin}  {len(idx['files'])} transcripts, 218 reviewed runs, JSON evidence only",
            "incomplete generation replay")
    return {"html_sha256": render.sha(html), "files": reports, "board": board,
            "generation_sha256": pin, "review_sha256": info["hal"], "wire_sha256": info["wire"],
            "full_sha256": idx["full_sha256"], "transcripts": len(idx["files"])}


def host_names():
    names = set()
    for tag in [*HOSTS, *SESSIONS]:
        parent = "cases/"+tag+"/"
        names.update(f"logs/{tag}.{kind}" for kind in ("log", "begin", "end", "exit"))
        names.update((parent+"origin.json", parent+"report.json", tag+"-complete.json"))
        names.update(parent+f"through-{n:03d}/report.json" for n in range(15, 512, 16))
    return names


def host_files(directory, pin):
    doc = qa.read(checked(directory/"manifest.json", pin))
    require(doc["schema"] == "siant-host-archive-v1" and doc["simulated"] is True and
            all(doc[k] is False for k in ("timed", "deployable", "hardware_verified")),
            "Host archive scope")
    require(doc["files"].keys() == host_names() and
            doc["sessions"].keys() == HOSTS.keys() | SESSIONS.keys(), "Host archive inventory")
    pins = {"manifest.json": pin}
    for name, obj in doc["files"].items():
        add(pins, name, obj["sha256"])
        require(type(obj["bytes"]) is int and obj["bytes"] == (directory/name).stat().st_size, name)
    exact(directory, pins)
    return doc, pins


def snapshots(parent, tag, receipt):
    """Require the same ordered 32 reports in the final and independent records."""
    rows = []
    for start in range(0, 512, 16):
        name = f"through-{start+15:03d}"
        rows.append(dict(folder=name, past=start, count=16, report_sha256=digest(parent/name/"report.json")))
    require(identical(receipt["snapshots"], rows) and
            identical(qa.read(parent/"report.json")["snapshots"], rows), f"Host snapshots {tag}")


def check_session(host, tag, data, full):
    """Validate the declared Host session against its independent post-run check."""
    if tag in SESSIONS:
        name, rx, peer = SESSIONS[tag]
        mode, precision, schedule = "hal", name.removeprefix("canonical-"), "paired"
        backend = f"rx{rx}"
    else:
        precision, schedule = HOSTS[tag]
        name, mode, rx, peer, backend = "canonical-"+precision, "c", None, None, "c"
    receipt = host/(tag+"-complete.json")
    raw = qa.read(checked(receipt, data["review_sha256"]))
    parent = host/"cases"/tag
    snapshots(parent, tag, raw)
    report = digest(parent/"report.json")
    origin = digest(parent/"origin.json")
    common = dict(positions=512, generated=508, verified_binary32=75300864,
                  report_sha256=report, origin_sha256=origin, schedule=schedule)
    fields = dict(**common, mode=mode, precision=precision, rx=rx, peer=peer, snapshots=32, exit_code=0)
    require(identical({k: data[k] for k in fields}, fields), f"Host session {tag}")
    expected = dict(**common, schema="siant-steady-review-v1", backend=backend, name=name, full_context=True,
                    hardware_verified=False, timed=False, deployable=False, full_index_sha256=full,
                    session_complete=True, restores=0, interval=16, image_sha256=data["image_sha256"],
                    mmio="pages" if mode == "hal" else "hooks")
    if peer:
        peer_dir = host/"cases"/peer
        expected.update(peer_origin_sha256=digest(peer_dir/"origin.json"),
                        peer_report_sha256=digest(peer_dir/"report.json"))
    require(identical({k: raw[k] for k in expected}, expected) and len(raw["snapshots"]) == 32,
            f"Host receipt {tag}")


def validate_host(evidence, review, pin):
    host = evidence/"host"
    folder = evidence/"runs"/GENERATION
    manifest, pins = host_files(host, pin)
    full = review["full_sha256"]
    require(manifest["full_index_sha256"] == full == digest(evidence/"runs"/INDEX), "Host Full identity")
    for tag, row in manifest["sessions"].items():
        check_session(host, tag, row, full)
    # Both archives must retain the exact same 32 snapshots, origin and
    # final report for the two continuous HAL runs and both C peers.
    shared = {f"sessions/{p.removeprefix('cases/')}": v for p, v in pins.items()
              if p.startswith("cases/") and p.split("/")[1] in
              SESSIONS.keys() | {s[2] for s in SESSIONS.values()}}
    index = qa.read(checked(folder/"index.json", review["generation_sha256"]))
    other = {k: v for k, v in index["files"].items() if k.startswith("sessions/")}
    require(len(shared) == 136 and shared == other, "Host and HAL transcripts")
    return {"manifest_sha256": pin, "files": len(pins), "shared_transcripts": len(shared),
            "sessions": len(manifest["sessions"])}


def check_manager(evidence, review, pin):
    command = ["node", SOURCE/"apps/manager/verify-evidence.mjs", "--feedback", evidence/"runs",
               "--host-archive", evidence/"host", "--host-archive-sha256", pin,
               "--hal-review-sha256", review["review_sha256"]]
    check = subprocess.run(command, check=True, capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL)
    data = json.loads(check.stdout, object_pairs_hook=qa.distinct)
    expected = dict(schema="siant-evidence-check-v1", ok=True, simulated=True, hardware_verified=False,
                    deployable=False, timed=False, manifest_sha256=pin, review_sha256=review["review_sha256"],
                    full_sha256=review["full_sha256"], records=218, routes=24, segments=216,
                    sessions=8, attention_format="shared")
    require(identical({k: data[k] for k in expected}, expected) and
            [r["tag"] for r in data["continuous"]] == list(SESSIONS), "manager verification")
    return data
