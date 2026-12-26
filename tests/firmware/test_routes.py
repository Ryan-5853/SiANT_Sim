"""Audit live H723 UART resources from native builds and an optional verified Linux HAL archive."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from test_boot import HERE, ROOT, WHEEL, DIGEST, build, run_isolated
from test_m7 import FLAGS, run
from st_check import stage_headers
from config import Invalid, encode, publish
from route_check import check_image, exercise_decoder

M7 = HERE / "m7"
INTEGRATION = ROOT / "tests/integration"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def stage_layout(work, st):
    dest = work / "layout"
    dest.mkdir()
    include = stage_headers(st, dest)
    run(dest, "arm-none-eabi-gcc", *FLAGS, "-DSTM32H723xx", "-DUSE_HAL_DRIVER",
        "-I", dest, *include, "-c", M7 / "route_layout.c", "-o", "layout.o")
    run(dest, "arm-none-eabi-objcopy", "-O", "binary", "--only-section=.hal_fields",
        "layout.o", "layout.bin")
    data = iter(struct.unpack("<16I", (dest / "layout.bin").read_bytes()))
    layout = {key: dict(offset=next(data), size=next(data))
              for key in ("hdmatx", "gState", "Instance", "State", "Lock")}
    layout.update(zip(("uart_ready", "uart_busy", "dma_ready", "dma_busy", "unlocked", "locked"),
                      data, strict=True))
    (work / "fixtures/layout.json").write_text(encode(layout))


def stage_hal(work, st, suite):
    sys.path[:0] = [str(ROOT / "tools/boards"), str(INTEGRATION)]
    import board_suite as archive

    # Rebuild only after board_suite authenticates the generated source trees.
    # Original ELF, CMake and Python files never execute in the CPU model.
    raw = archive.load(suite, "acceptance.json")
    record = json.loads(raw)
    metadata = dict(schema_version=1, kind="siant-h723-linux-lab", part="STM32H723ZET6",
                    cube=archive.lab.VERSION, firmware=archive.lab.PACKAGE, wheel_sha256=DIGEST,
                    hardware_verified=False, deployable=False, flashed=False, mmio="synthetic",
                    physical_protocol=None, measured_bandwidth=None, measured_power=None, external_access=False,
                    matched_formats=["elf", "bin", "hex", "map"])
    boots = {key: archive.sha(archive.load(suite / key, name)) for key, name in (
        ("commands", "runtime_boot.json"), ("ram", "runtime_boot.json"), ("ospi", "resource-boot.json"))}
    expected = dict(metadata, boot_sha256=boots, projects=record["projects"])
    canonical = json.dumps(expected, indent=2, sort_keys=True, allow_nan=False) + "\n"
    archive.require(raw == canonical.encode() and len(record["projects"]) == 8, "incomplete or unbound suite")
    stage_layout(work, st)
    fixtures = work / "fixtures"
    for kind, prefix in archive.clocks.IMAGES.items():
        for rx in (0, 2):
            key = f"{kind}/{prefix}-rx{rx}"
            dest = work / "archive" / key
            if kind in ("boards", "ospi"):
                project = archive.primary(st, suite / key, rx, dest, ospi=kind == "ospi")
                archive.clocks.vendor(dest / "build", kind, rx, fixtures)
            else:
                ram = kind == "ram"
                archive.bridge.build(st, suite / "boards" / f"hal-tick-rx{rx}", dest, rx, ram_selftest=ram)
                project = archive.derivative(suite / key, dest, rx, ram)
                archive.runtime.fixture(dest, f"{kind}-rx{rx}", fixtures, ram)
            archive.require(encode(project) == encode(record["projects"][key]), "different project " + key)
            image = fixtures / f"{kind}-rx{rx}.bin"
            archive.require(digest(image) == project["sha256"][archive.NAME + ".bin"], "image mismatch " + key)
    return dict(acceptance_sha256=archive.sha(raw), rebuilt=8)


def stage_native(work):
    target = ROOT / "configs/targets/node0.json"
    raw = json.loads(target.read_bytes())
    board = json.loads((target.parent / raw["board"]).read_bytes())
    profile = json.loads((target.parent / raw["firmware"]).read_bytes())
    board["dma"]["rx"]["stream"] = 2
    raw.update(board="board.json", firmware="profile.json")
    for name, doc in (("target", raw), ("profile", profile), ("board", board)):
        (work / (name + ".json")).write_text(encode(doc))
    for rx, path in ((0, target), (2, work / "target.json")):
        for kind, action in (("native", "build"), ("native-ram", "build-selftest")):
            build(work, f"{kind}-rx{rx}", action, path)


def collect(work, args):
    fixtures = work / "fixtures"
    fixtures.mkdir()
    stage_native(work)
    archive = stage_hal(work, args.st_root, args.suite) if args.suite else None
    source = INTEGRATION / "hal_model.py"
    shutil.copyfile(source, fixtures / source.name)
    entry = M7 / "route_model.py"
    payload = run_isolated(args.wheel, fixtures, entry, capture=True, timeout=150)
    data = json.loads(payload)
    kinds = ["native", "native-ram"] + (["boards", "commands", "ram", "ospi"] if archive else [])
    expected = [(kind, rx, f"{kind}-rx{rx}") for kind in kinds for rx in (0, 2)]
    if [(r["kind"], r["rx"], r["name"]) for r in data["images"]] != expected:
        raise ValueError("incomplete image matrix")
    for row in data["images"]:
        if row["sha256"] != digest(fixtures / (row["name"] + ".bin")):
            raise ValueError("staged image hash mismatch")
    return dict(data, archive=archive, wheel_sha256=DIGEST,
                fixtures={p.name: digest(p) for p in (source, entry, M7 / "boot_model.py",
                                                     M7 / "route_layout.c", HERE / "route_check.py",
                                                     Path(__file__))})


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--wheel", required=True, type=Path)
    p.add_argument("--st-root", type=Path)
    p.add_argument("--suite", type=Path)
    p.add_argument("--output", type=Path, help="new or empty directory for raw samples and summary")
    args = p.parse_args()
    if bool(args.st_root) != bool(args.suite):
        p.error("--suite and --st-root are used together")
    if args.suite:
        args.suite = args.suite.absolute()
        if any(part.is_symlink() for part in (args.suite, *args.suite.parents)) or ".." in args.suite.parts:
            p.error("use a direct path to the Linux archive")
        args.st_root = args.st_root.resolve()
        if args.output and any(args.output.resolve().is_relative_to(p) for p in (args.suite, args.st_root)):
            p.error("--output overlaps read-only archive or ST root")
    if args.wheel.name != WHEEL or args.wheel.stat().st_size != 16436886 or digest(args.wheel) != DIGEST:
        p.error("expected the pinned Unicorn wheel")
    with tempfile.TemporaryDirectory(prefix="routes-") as folder:
        data = collect(Path(folder), args)
    rows, layout = data["images"], data["hal_layout"]
    errors = [err for row in rows for err in check_image(row, layout)]
    data["negative_checks"] = [] if errors else exercise_decoder(rows, layout)
    raw = encode(data).encode()
    summary = dict(ok=not errors, scope="synthetic_mmio", hardware_verified=False, deployable=False,
                   flashed=False, external_access=False, archive=data["archive"], images=len(rows),
                   mmio_stages=sum(len(row["states"]) for row in rows),
                   tx_guard_cases=sum(len(row.get("injections", [])) for row in rows),
                   decoder_cases=len(data["negative_checks"]), snapshots_sha256=sha256(raw).hexdigest(),
                   errors=errors)
    if args.output:
        with publish(args.output) as out:
            (out / "snapshots.json").write_bytes(raw)
            (out / "summary.json").write_text(encode(summary), encoding="utf-8")
    print(encode(summary), end="")
    return int(bool(errors))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Invalid, OSError, RuntimeError, KeyError, ValueError, TypeError, subprocess.SubprocessError) as err:
        print("firmware.routes:", err, file=sys.stderr)
        sys.exit(2)
