#!/usr/bin/env python3
"""Trusted offline SmolLM2 execution, one uninterrupted cluster, no external prefix. Linux only."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory, NamedTemporaryFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import resume_hal19 as segment
from resume_wire import ROUTES, require

ROOT, h = segment.ROOT, segment.h
assets, locked = segment.assets, segment.locked
encoded, digest = segment.encoded, segment.digest
PLANNER = "siant-fw-steady-plan"


def settings(spec, schedule, mode, rx, positions, interval, profile=False, mmio="hooks"):
    p, image = spec["precision"], spec["image"]["sha256"]
    require(locked.PINS.get((spec["converter"], p)) == image, "unlocked image")
    require(mode == "c" and rx is None or mode == "hal" and type(rx) is int and rx in (0, 2),
            "expected C or RX0/RX2 HAL")
    require(schedule in ("paired", "pipeline") and type(positions) is int and 1 <= positions <= 512 and
            type(interval) is int and interval in (8, 16) and type(profile) is bool, "invalid execution bounds")
    require(mmio in (("hooks", "audit", "pages") if mode == "hal" else ("hooks",)), "MMIO requires HAL")
    return dict(mmio=mmio, model="smollm2", name=segment.CONVERTERS[spec["converter"]]+"-"+p, mode=mode, rx=rx,
                norm_policy="stream", precision=p, image_sha256=image, schedule=schedule, past=0,
                sha256={k: digest(b"") for k in segment.PREFIX}, positions=positions, interval=interval,
                profile=profile)


def planner_binary(source, folder):
    require(source.name == PLANNER, "wrong planner")
    with assets.checked_open(source, limit=128 << 20) as f:
        info = os.fstat(f.fileno())
        require(info.st_mode & 0o111 and not info.st_mode & (stat.S_ISUID | stat.S_ISGID),
                "expected ordinary executable")
        header = f.read(64)
        require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01", "expected ELF64 little-endian")
        kind, cpu, version, entry, table = struct.unpack_from("<HHIQQ", header, 16)
        block, count = struct.unpack_from("<HH", header, 54)
        require(kind in (2, 3) and cpu == 62 and version == 1 and entry and table >= 64 and block == 56 and
                count > 0 and table+count*block <= info.st_size, "expected Linux x86-64 planner")
        f.seek(0)
        h.fb._copy(f, folder/PLANNER, info.st_size)
    (folder/PLANNER).chmod(0o500)


def stage(work, cfg, planner, manifest, driver, st_root, suite, wheel):
    frozen = work/"runtime"
    folder = frozen/"fixtures"
    folder.mkdir(parents=True)
    planner_binary(planner, folder)
    h.fb._stage_image(manifest, cfg, folder)
    if cfg["mode"] == "hal":
        require(driver is None and None not in (st_root, suite, wheel), "expected HAL dependencies")
        h.fb.extract(wheel, frozen/"package")
        suite = h.direct_folder(suite)
        archive = h.compare_boards(st_root.resolve(strict=True), suite, work, h.hal.PARAMETERS)
        sdk = h.port.library(work)
        header = h._fixture(work, suite, archive, sdk, cfg["rx"], folder)
        shutil.copyfile(HERE.parent/"m7/boot_model.py", frozen/"boot_model.py")
        shutil.copyfile(HERE/"feedback_hal19_entry.py", frozen/"entry.py")
        if cfg["mmio"] != "hooks":
            shutil.copyfile(HERE/"steady_mmio.py", folder/"steady_mmio.py")
    else:
        require(driver is not None and (st_root, suite, wheel) == (None, None, None), "expected C driver only")
        segment.binary(driver, folder/"peer.so", False)
        shutil.copyfile(HERE.parent/"replay.py", folder/"fw_replay.py")
        header = dict(peer_sha256=locked.file_hash(folder/"peer.so"), firmware="host_c", deployable=False,
                      hardware_verified=False, physical_protocol=None, external_access=False)
    for origin, target in ((HERE/"resume_wire.py", "resume_wire.py"), (HERE/"resume_entry.py", "resume_entry.py"),
                           (HERE/"steady_entry.py", "firmware_feedback.py"), (h.fb.CONTROLLER, "legacy_feedback.py"),
                           (ROOT/"tests/integration/firmware_512.py", "firmware_512.py"),
                           (ROOT/"tools/models/siant_image.py", "siant_image.py")):
        shutil.copyfile(origin, folder/target)
    # The shared seed verifier checks both lengths and SHA-256. Neither path
    # can ever refer to a user file or a previous snapshot in this namespace.
    for key in segment.PREFIX:
        (folder/key).write_bytes(b"")
    (folder/"config.json").write_bytes(encoded(cfg))
    hashes = segment.frozen(frozen)
    require(hashes["fixtures/weights.bin"] == cfg["image_sha256"], "wrong staged weights")
    return frozen, dict(header=header, runtime_sha256=digest(encoded(hashes)),
                        planner_sha256=hashes["fixtures/"+PLANNER], runtime_files=hashes)


@contextmanager
def isolated(frozen, mode):
    python = Path("/usr/bin/python3").resolve(strict=True)
    stdlib = Path("/usr/lib")/python.name
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--ro-bind", python, "/usr/bin/python3", "--ro-bind", stdlib, stdlib,
            "--ro-bind", "/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu",
            "--ro-bind", "/lib64/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2",
            "--ro-bind", frozen/"fixtures", "/fixtures"]
    entry = "/fixtures/firmware_feedback.py"
    if mode == "hal":
        entry = "/entry.py"
        args += ["--ro-bind", frozen/"package", "/package", "--ro-bind", frozen/"boot_model.py", "/boot_model.py",
                 "--ro-bind", frozen/"entry.py", entry]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--remount-ro", "/", "--chdir", "/tmp",
             "/usr/bin/python3", "-I", "-B", "-S", entry]
    proc = subprocess.Popen(args, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            start_new_session=True)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        proc.stdout.close()


def record(stream, count):
    limit = 2*count*locked.READ_BYTES+(2 << 20)
    line = stream.readline(limit+1)
    require(len(line) <= limit and line.endswith(b"\n"), "missing, partial or oversized observation")
    return assets.read_json(line)


def write_new(path, data):
    with NamedTemporaryFile(dir=path.parent, prefix=".writing-") as temporary:
        temporary.write(data)
        temporary.flush()
        os.fsync(temporary.fileno())
        os.link(temporary.name, path)


def validate_snapshot(part, cfg, origin, first, count, token, chunks, state):
    end = first+count
    require(part["stream"] == "snapshot" and (part["past"], part["count"], part["input_id"]) ==
            (first, count, token), "unexpected segment or token")
    require(part["traffic"].keys() == ({"startup", "decode"} if not first else {"decode"}),
            "unexpected startup or recovery frames")
    if not first:
        require(part["traffic"]["startup"]["frames"] == 16, "invalid bootstrap")
    batch = part["traffic"]["decode"]
    running = part["cumulative"]
    stats = running["observations"]
    state["batches"] += batch["frames"]
    require(running["steps"] == end and running["batches"] == state["batches"], "batch count restarted")
    for ep, counters in batch["by_endpoint"].items():
        state["seq"][ep] += counters["frames"]
    require(running["sequences"] == state["seq"] and sum(state["seq"].values()) == state["batches"],
            "sequence mismatch")
    for key in ("load_bytes", "store_bytes", "dma_segments", "dma_commits"):
        state[key] += batch[key]
        require(state[key] == stats[key], "movement mismatch " + key)
    require(stats["store_bytes"] == stats["flush_bytes"] == end*1468416, "wrong committed byte count")
    current = dict(cfg, past=first, count=count, input_id=token, sha256=state["hashes"])
    part["observations"] = stats
    checks, new, next_id = segment.validate(part, current, chunks, origin["header"])
    del part["observations"]
    state["checks"].update(checks)
    require(state["checks"].hexdigest() == running["checkpoints_sha256"], "cumulative checks differ")
    state["hashes"] = part["final_kv_sha256"]
    return checks, new, next_id


def collect(proc, cfg, origin, output, arm):
    """Preserve every completed interval, never publish a success marker before a clean EOF."""
    positions, size = cfg["positions"], cfg["interval"]
    chunks = {k: b"" for k in segment.PREFIX}
    token = locked.PROMPT[0]
    state = dict(seq={str(ep): 0 for ep in ROUTES}, batches=0, hashes=cfg["sha256"],
                 checks=sha256(), load_bytes=0, store_bytes=0, dma_segments=0, dma_commits=0)
    meta = {k: cfg[k] for k in ("model", "precision", "name", "image_sha256", "schedule", "norm_policy", "mode", "rx", "mmio")}
    base = dict(meta, runtime_sha256=origin["runtime_sha256"], hardware_verified=False,
                deployable=False, physical_protocol=None, external_access=False, startup=False,
                sampling="host_greedy_cluster_ddr_f32le", reference_compared=False, restores=0)
    snapshots, inputs, generated, steps = [], [], [], []
    for first in range(0, positions, size):
        count = min(size, positions-first)
        end = first+count
        arm(f"snapshot at {end}", count*600)
        part = record(proc.stdout, count)
        checks, chunks, token = validate_snapshot(part, cfg, origin, first, count, token, chunks, state)
        part.update(base, schema="siant-fw-steady-snapshot-v1", session_complete=False)
        name = f"through-{end-1:03d}"
        segment.publish(output/name, part, checks, chunks, token)
        snapshots.append(dict(folder=name, past=first, count=count, report_sha256=digest(encoded(part))))
        inputs.extend(part["input_ids"])
        generated.extend(part["generated_ids"])
        steps.extend(part["steps"])
        locked.progress("snapshot", positions=end, batches=state["batches"],
                        checkpoints_sha256=state["checks"].hexdigest())
        if end == 512:
            terminal = output/"terminal"
            terminal.mkdir()
            for key, data in chunks.items():
                write_new(terminal/key, data)
    arm("final response", 30)
    done = record(proc.stdout, 0)
    running = part["cumulative"]
    locked.same_marker(done, dict(stream="done", positions=positions, batches=state["batches"],
                                 checkpoints_sha256=state["checks"].hexdigest(), sequences=state["seq"],
                                 final_kv_sha256=state["hashes"], requests_sha256=running["requests_sha256"],
                                 replies_sha256=running["replies_sha256"]))
    require(not proc.stdout.read(1) and proc.wait(timeout=10) == 0, "unclean steady exit")
    require(inputs == (list(locked.PROMPT)+generated)[:positions]
            and len(generated) == max(0, positions-4), "broken feedback chain")
    return dict(dict(base, **origin), schema="siant-fw-steady-v1", interval=size, positions=positions,
                input_ids=inputs, generated_ids=generated, steps=steps, session_complete=True,
                full_context=positions == 512, snapshots=snapshots, cumulative=running,
                final_kv_sha256=state["hashes"], checkpoints_sha256=state["checks"].hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("planner", "manifest", "output", "driver", "st-root", "wheel", "suite"):
        parser.add_argument("--"+name, type=Path, required=name in ("planner", "manifest", "output"))
    parser.add_argument("--schedule", choices=("paired", "pipeline"), required=True)
    parser.add_argument("--mode", choices=("hal", "c"), required=True)
    parser.add_argument("--positions", type=int, required=True)
    parser.add_argument("--interval", type=int, choices=(8, 16), default=16)
    parser.add_argument("--rx", type=int, choices=(0, 2))
    parser.add_argument("--mmio", choices=("hooks", "audit", "pages"), default="hooks")
    parser.add_argument("--profile", action="store_true", help="time host frame processing by opcode set on stderr")
    args = parser.parse_args()
    spec = assets.load_manifest(args.manifest, verify_image=False)
    cfg = settings(spec, args.schedule, args.mode, args.rx, args.positions, args.interval, args.profile, args.mmio)
    args.output.mkdir(mode=0o700)
    with TemporaryDirectory(prefix="siant-steady-") as tmp:
        frozen, origin = stage(Path(tmp), cfg, args.planner, args.manifest, args.driver, args.st_root,
                               args.suite, args.wheel)
        write_new(args.output/"origin.json", encoded(dict(origin, config=cfg)))
        with locked.deadline(600*cfg["positions"], "session") as arm, isolated(frozen, cfg["mode"]) as proc:
            report = collect(proc, cfg, origin, args.output, arm)
    write_new(args.output/"report.json", encoded(report))
    print(encoded(dict(session_complete=True, positions=cfg["positions"],
                       checkpoints_sha256=report["checkpoints_sha256"])).decode("ascii"), end="")


if __name__ == "__main__":
    main()
