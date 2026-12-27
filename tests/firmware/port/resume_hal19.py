#!/usr/bin/env python3
"""Bounded, isolated SmolLM2 continuation from a committed KV prefix. Linux trusted builds only."""
import argparse
from contextlib import contextmanager
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT/"tests/integration")]
import feedback_hal19 as h
import firmware_512 as locked
from resume_wire import HEADS, ROW, ROWS, require

assets = h.fb.assets
PLANNER = "siant-fw-resume-plan"
DRIVER = "libsiant-fw-replay.so"
META = "metadata.json"
PREFIX = ("keys.bin", "values.bin")
CONVERTERS = {locked.CANON: "canonical", locked.BALANCED: "balanced", "siant-row-fit-v1": "fitted"}


def encoded(data):
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False)+"\n").encode("ascii")


def digest(data):
    return sha256(data).hexdigest()


def finite(data):
    require(all(word & 0x7f800000 != 0x7f800000 for word, in struct.iter_unpack("<I", data)),
            "non-finite binary32 payload")


def prefix(folder, metadata_sha256, count, name, image):
    require(folder.is_dir() and not folder.is_symlink() and
            {p.name for p in folder.iterdir()} == {META, *PREFIX}, "unexpected input directory")
    with assets.checked_open(folder/META, limit=4096) as f:
        raw = f.read(4097)
    require(digest(raw) == metadata_sha256, "wrong metadata digest")
    doc = assets.read_json(raw)
    require(doc.keys() == {"schema", "past", "input_id", "name", "image_sha256", "sha256"} and
            doc["schema"] == "siant-kv-prefix-v1" and doc["name"] == name and doc["image_sha256"] == image
            and isinstance(doc["sha256"], dict) and doc["sha256"].keys() == set(PREFIX)
            and raw == encoded(doc), "unexpected prefix schema or image")
    past, token = doc["past"], doc["input_id"]
    require(type(past) is int and 0 <= past < ROWS and type(count) is int and
            1 <= count <= min(16, ROWS-past), "invalid step span")
    require(type(token) is int and 0 < token < locked.VOCAB and
            (past >= len(locked.PROMPT) or token == locked.PROMPT[past]), "invalid initial input ID")
    span = HEADS * past * ROW
    chunks = {}
    for key in PREFIX:
        with assets.checked_open(folder/key, size=span) as f:
            data = f.read(span+1)
        require(len(data) == span and digest(data) == doc["sha256"][key], "wrong payload " + key)
        finite(data)
        chunks[key] = data
    return doc, chunks


def extend(chunks, past, count, checks):
    """New rows come only from committed checkpoints. Preserve every original bit."""
    require(len(checks) == count*locked.READ_BYTES, "wrong checkpoint length")
    output = {}
    for i, key in enumerate(PREFIX):
        data = bytearray()
        for h in range(HEADS):
            data.extend(chunks[key][h*past*ROW:(h+1)*past*ROW])
            layer, head = divmod(h, 3)
            start = layer*(5*2304+6*ROW) + 2*2304 + (2*head+i)*ROW
            for pos in range(count):
                j = pos*locked.READ_BYTES + start
                data.extend(checks[j:j+ROW])
        output[key] = data
    return output


def validate(result, cfg, chunks, header):
    count, past, token = cfg["count"], cfg["past"], cfg["input_id"]
    checks = bytes.fromhex(result.pop("_checkpoints_hex"))
    require(len(checks) == count*locked.READ_BYTES and digest(checks) == result["checkpoints_sha256"] and
            result["initial_kv_sha256"] == cfg["sha256"], "checkpoint or prefix digest mismatch")
    finite(checks)
    steps = result["steps"]
    require(len(steps) == count and result["input_ids"] == [s["input_id"] for s in steps] and
            sum(s["batches"] for s in steps) == result["traffic"]["decode"]["frames"], "position mismatch")
    ids = []
    for i, item in enumerate(steps):
        pos = past+i
        payload = checks[i*locked.READ_BYTES:(i+1)*locked.READ_BYTES]
        logits = payload[-4*locked.VOCAB:]
        expected = max(range(locked.VOCAB), key=lambda j: struct.unpack_from("<f", logits, 4*j)[0])
        require(item["input_id"] == token and item["position"] == pos and item["top1"] == expected and
                item["logits_sha256"] == digest(logits) and item["sha256"] == digest(payload)
                and item["bytes"] == locked.READ_BYTES and item["checkpoints"] == locked.READS,
                f"inconsistent result at position {pos}")
        locked.accept(pos, item, ids)
        token = locked.PROMPT[pos+1] if pos+1 < len(locked.PROMPT) else ids[-1]
    require(ids == result["generated_ids"], "generated IDs differ from actual logits")
    if cfg["mode"] == "hal":
        stats = result["observations"]
        require(stats["console"] == "hal_usart3" and stats["uart_rx_stream"] == cfg["rx"] and
                stats["uart_resource_sha256"] == header["hal19"]["uart_resource_sha256"] and
                stats["hal19"]["elf_sha256"] == header["elf_sha256"], "wrong HAL binding")
    final = extend(chunks, past, count, checks)
    hashes = {key: digest(data) for key, data in final.items()}
    require(hashes == result["final_kv_sha256"], "final DDR differs from prefix plus committed rows")
    return checks, final, token


def publish(output, report, checks, chunks, token):
    """Atomically publish a new directory; never accept even an empty existing one."""
    end = report["past"]+report["count"]
    with TemporaryDirectory(dir=output.parent, prefix=".siant-prefix-") as temp:
        folder = Path(temp)/"result"
        folder.mkdir()
        (folder/"checkpoints.bin").write_bytes(checks)
        report["next_metadata_sha256"] = None
        if end < ROWS:
            nxt = folder/"next"
            nxt.mkdir()
            for name, data in chunks.items():
                (nxt/name).write_bytes(data)
            meta = encoded(dict(schema="siant-kv-prefix-v1", past=end, input_id=token,
                                image_sha256=report["image_sha256"], sha256=report["final_kv_sha256"],
                                name=report["name"]))
            (nxt/META).write_bytes(meta)
            report["next_metadata_sha256"] = digest(meta)
        (folder/"report.json").write_bytes(encoded(report))
        # Linux renameat2(AT_FDCWD, ..., AT_FDCWD, ..., RENAME_NOREPLACE).
        if ctypes.CDLL(None, use_errno=True).renameat2(-100, os.fsencode(folder), -100, os.fsencode(output), 1):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), output)


def binary(source, destination, executable):
    # Like feedback_port, accept only trusted, freshly built Linux test artifacts.
    # An ELF format check and output digest do not authenticate untrusted binaries.
    require(source.name == (PLANNER if executable else DRIVER), "wrong artifact name")
    with assets.checked_open(source, limit=128 << 20) as stream:
        info = os.fstat(stream.fileno())
        require(not info.st_mode & (stat.S_ISUID | stat.S_ISGID) and
                (not executable or info.st_mode & 0o111), "expected ordinary build")
        header = stream.read(64)
        require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01", "expected ELF64 little-endian")
        kind, cpu, version, entry, table = struct.unpack_from("<HHIQQ", header, 16)
        block, count = struct.unpack_from("<HH", header, 54)
        require(cpu == 62 and version == 1 and table >= 64 and block == 56 and count > 0
                and table+count*block <= info.st_size and
                ((executable and kind in (2, 3) and entry) or (not executable and kind == 3)), "wrong host ELF")
        stream.seek(0)
        h.fb._copy(stream, destination, info.st_size)
    destination.chmod(0o500 if executable else 0o400)


def isolate(folder, boot, cfg):
    python = Path("/usr/bin/python3").resolve(strict=True)
    stdlib = Path("/usr/lib")/python.name
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--ro-bind", python, "/usr/bin/python3", "--ro-bind", stdlib, stdlib,
            "--ro-bind", "/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu",
            "--ro-bind", "/lib64/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2",
            "--ro-bind", folder, "/fixtures"]
    entry = "/fixtures/firmware_feedback.py"
    if cfg["mode"] == "hal":
        entry = "/entry.py"
        args += ["--ro-bind", boot/"package", "/package", "--ro-bind", boot/"boot_model.py", "/boot_model.py",
                 "--ro-bind", boot/"entry.py", entry]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--remount-ro", "/", "--chdir", "/tmp",
             "/usr/bin/python3", "-I", "-B", "-S", entry]
    child = subprocess.run(args, check=True, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           timeout=600*cfg["count"])
    require(len(child.stdout) <= 2*locked.READ_BYTES*cfg["count"]+(2 << 20), "oversized result")
    return assets.read_json(child.stdout)


def frozen(work):
    return {str(path.relative_to(work)): locked.file_hash(path)
            for path in sorted(work.rglob("*")) if path.is_file()}


@contextmanager
def prepared(*, planner, manifest, schedule, mode, driver=None, st_root=None, wheel=None, suite=None, rx=None):
    """Reuse verified immutable build products. Each call still starts a fresh isolated cluster."""
    require(schedule in ("paired", "pipeline") and mode in ("c", "hal"), "unknown schedule or backend")
    require((mode == "c" and driver is not None and all(x is None for x in (st_root, wheel, suite, rx))) or
            (mode == "hal" and driver is None and type(rx) is int and rx in (0, 2)
             and all(x is not None for x in (st_root, wheel, suite))), "backend arguments differ")
    spec = assets.load_manifest(manifest, verify_image=False)
    p, image = spec["precision"], spec["image"]["sha256"]
    require(locked.PINS.get((spec["converter"], p)) == image, "unlocked conversion")
    name = CONVERTERS[spec["converter"]]+"-"+p
    with TemporaryDirectory(prefix="siant-segment-") as temp:
        work = Path(temp)
        boot = work/"frozen"
        src = boot/"fixtures"
        src.mkdir(parents=True)
        binary(planner, src/PLANNER, True)
        h.fb._stage_image(manifest, dict(precision=p, image_sha256=image), src)
        if mode == "hal":
            h.fb.extract(wheel, boot/"package")
            suite = h.direct_folder(suite)
            archive = h.compare_boards(st_root.resolve(strict=True), suite, work, h.hal.PARAMETERS)
            sdk = h.port.library(work)
            header = h._fixture(work, suite, archive, sdk, rx, src)
            shutil.copyfile(HERE.parent/"m7/boot_model.py", boot/"boot_model.py")
            shutil.copyfile(HERE/"feedback_hal19_entry.py", boot/"entry.py")
        else:
            binary(driver, src/"peer.so", False)
            shutil.copyfile(HERE.parent/"replay.py", src/"fw_replay.py")
            header = dict(peer_sha256=locked.file_hash(src/"peer.so"), firmware="host_c", deployable=False,
                          hardware_verified=False, physical_protocol=None, external_access=False)
        for origin, target in ((HERE/"resume_wire.py", "resume_wire.py"),
                               (HERE/"resume_entry.py", "firmware_feedback.py"),
                               (h.fb.CONTROLLER, "legacy_feedback.py"),
                               (ROOT/"tests/integration/firmware_512.py", "firmware_512.py"),
                               (ROOT/"tools/models/siant_image.py", "siant_image.py")):
            shutil.copyfile(origin, src/target)
        fingerprints = frozen(boot)
        require(fingerprints["fixtures/weights.bin"] == image, "image changed")
        stamp = digest(encoded(fingerprints))

        def run(input_dir, metadata_sha256, steps, output_dir):
            require(output_dir.parent.is_dir() and not os.path.lexists(output_dir), "expected new output directory")
            doc, chunks = prefix(input_dir, metadata_sha256, steps, name, image)
            require(frozen(boot) == fingerprints, "frozen runtime changed")
            cfg = dict(doc, model="smollm2", precision=p, schedule=schedule, mode=mode, rx=rx, count=steps)
            with TemporaryDirectory(dir=work) as scratch:
                folder = Path(scratch)
                for path in src.iterdir():
                    os.link(path, folder/path.name)
                for key, data in chunks.items():
                    (folder/key).write_bytes(data)
                (folder/"config.json").write_bytes(encoded(cfg))
                result = isolate(folder, boot, cfg)
            checks, final, token = validate(result, cfg, chunks, header)
            report = dict(result, schema="siant-fw-resume-v1", model="smollm2", name=name, precision=p,
                          schedule=schedule, norm_policy="stream", mode=mode, rx=rx, image_sha256=image,
                          input_id=doc["input_id"], past=doc["past"], count=steps, metadata_sha256=metadata_sha256,
                          header=header, runtime_sha256=stamp, planner_sha256=fingerprints["fixtures/"+PLANNER],
                          sampling="host_greedy_cluster_ddr_f32le", deployable=False, hardware_verified=False,
                          physical_protocol=None, external_access=False, startup=False, ok=True)
            publish(output_dir, report, checks, final, token)
            return report

        yield run


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("planner", "manifest", "input", "output", "driver", "st-root", "wheel", "suite"):
        parser.add_argument("--"+name, type=Path, required=name in ("planner", "manifest", "input", "output"))
    parser.add_argument("--metadata-sha256", required=True)
    parser.add_argument("--schedule", choices=("paired", "pipeline"), required=True)
    parser.add_argument("--mode", choices=("hal", "c"), required=True)
    parser.add_argument("--steps", type=int, required=True)
    parser.add_argument("--rx", type=int, choices=(0, 2))
    args = parser.parse_args()
    with prepared(planner=args.planner, manifest=args.manifest, schedule=args.schedule, mode=args.mode,
                  driver=args.driver, st_root=args.st_root, wheel=args.wheel, suite=args.suite, rx=args.rx) as run:
        report = run(args.input, args.metadata_sha256, args.steps, args.output)
    print(json.dumps(dict(ok=True, checkpoints_sha256=report["checkpoints_sha256"],
                          next_metadata_sha256=report["next_metadata_sha256"]), sort_keys=True))


if __name__ == "__main__":
    main()
