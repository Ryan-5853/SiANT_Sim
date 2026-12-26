"""Collect rebuilt CubeMX images for an independent audit of the active H723 clock paths."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"tools/boards"), str(ROOT/"tests/firmware")]
from cubemx_lab import NAME, digest, require
from test_boot import run_isolated
from test_clock import build_reader

LAB = Path(__file__).parent
M7 = ROOT/"tests/firmware/m7"
IMAGES = {"boards": "hal-tick", "commands": "hal-command", "ram": "hal-ram", "ospi": "ospi"}


def idle_loop(dump, binary):
    """Follow the final successful HAL call, not the adjacent IRQ-disabled Error_Handler loop."""
    found = re.findall(r"\bbl\s+[0-9a-f]+ <HAL_UARTEx_DisableFifoMode>\n"
                       r"\s*([a-f0-9]+):\s+b108\s+cbz\s+r0, ([a-f0-9]+) <main\+0x[a-f0-9]+>", dump)
    require(len(found) == 1, "expected exactly one final UART status check in main")
    start, target = (int(s, 16) for s in found[0])
    offset = start-0x08000000
    require(0 <= offset <= len(binary)-8 and target == start+6 and
            binary[offset:offset+8] == bytes.fromhex("08 b1 72 b6 fe e7 fe e7"), "ambiguous HAL main loop")
    return target


def vendor(build, group, rx, fixtures):
    image = build/NAME
    raw = image.with_suffix(".bin")
    elf = image.with_suffix(".elf")
    nm = subprocess.check_output(["arm-none-eabi-nm", "-n", elf], timeout=15, text=True)
    symbols = {key: int(a, 16) for a, key in re.findall(r"^([a-f0-9]+) \w (\w+)$", nm, re.M)}
    require(not {"siant_diagnostic", "board_receive"}.intersection(symbols), "expected a vendor image")
    dump = subprocess.check_output(["arm-none-eabi-objdump", "-d", elf], timeout=15, text=True)
    meta = dict(symbols=symbols, success=idle_loop(dump, raw.read_bytes()), sha256=digest(raw))
    tag = group+f"-rx{rx}"
    shutil.copyfile(raw, fixtures/(tag+".bin"))
    (fixtures/(tag+".json")).write_text(json.dumps(meta), encoding="utf-8")


def check(st, wheel, work, projects, probe):
    fixtures = work/"fixtures"
    entry = LAB/"hal_clock_model.py"
    sources = [M7/"h723_clock.py", M7/"clock_model.py", LAB/"hal_model.py"]
    for path in sources:
        shutil.copyfile(path, fixtures/path.name)
    build_reader(work, st)
    expected = {}
    linked = {}
    for group, prefix in IMAGES.items():
        for rx in (0, 2):
            name = group+f"-rx{rx}"
            key = group+f"/{prefix}-rx{rx}"
            expected[name] = projects[key]["sha256"][NAME+".bin"]
            linked[name] = key
    for image in probe["images"]:
        name = "bind-rx"+str(image["rx_stream"])
        expected[name] = image["build"]["sha256"][NAME+".bin"]
        linked[name] = None  # temporary bind test, never the unmodified resource project
    require(len(expected) == 10 and all(digest(fixtures/(k+".bin")) == v for k, v in expected.items()),
            "incomplete clock fixtures")
    raw = run_isolated(wheel, fixtures, entry, capture=True)
    require(run_isolated(wheel, fixtures, entry, capture=True) == raw, "different clock snapshots")
    results = json.loads(raw)
    require(len(results) == 10, "incomplete clock results")
    for (name, checksum), row in zip(expected.items(), results, strict=True):
        require(row["name"] == name and row["bin_sha256"] == checksum and
                row["cpu_model"] == 10 and len(row["registers"]) == 24 and len(row["st_readback"]) == 9 and
                row["systick_irq_increment"] == 1 and row["nominal"]["cpu_hz"] == 520000000 and
                row["flash_acr_at_switch"] & 63 == 0x37 and
                row["inherited_test"]["timing_valid"] is (not name.startswith(("boards-", "ospi-"))) and
                row["nominal"]["actual_baud"] == 3000000 and
                (row["octospi"] is not None) == name.startswith(("ospi-", "bind-")), "bad readback "+name)
        row["project"] = linked[name]
    return dict(schema_version=1, kind="siant-h723-hal-clocks", scope="synthetic_mmio", measured_hz=None,
                hardware_verified=False, deployable=False, flashed=False, external_access=False,
                assumed_hse_hz=25000000, flash_acr_reset=0x37, cpu_model="Cortex-M7", double_probe="vcvt.f64.f32",
                repeat_matched=True, wheel_sha256=digest(wheel), reader=json.loads((fixtures/"reader.json").read_bytes()),
                fixtures={p.name: digest(p) for p in [*sources, entry, M7/"boot_model.py", M7/"clock_probe.c"]},
                images=results)
