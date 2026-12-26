#!/usr/bin/env python3
"""Create or independently verify an eight-project STM32H723ZE Linux lab. No hardware access."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

import cubemx_lab as lab
from cubemx_lab import NAME, ROOT, require
import cubemx_command as bridge
import cubemx_ospi as octal
import doctor
from config import Invalid, encode
import cubemx
from ioc import read_file

sys.path.insert(0, str(ROOT/"tests/integration"))
import check_cubemx_runtime as runtime
import check_hal_clock as clocks

LIMIT = 16 << 20
REGIONS = {"FLASH": (0x08000000, 512 << 10), "ITCMRAM": (0, 64 << 10),
           "RAM_D1": (0x24000000, 320 << 10), "RAM_D2": (0x30000000, 32 << 10),
           "RAM_D3": (0x38000000, 16 << 10)}
STANDARD = (".isr_vector", ".text", ".data", ".bss", "._user_heap_stack")
HEX = r"(0x[0-9A-Fa-f]+)"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load(folder, key, limit=LIMIT):
    require(not Path(key).is_absolute() and ".." not in Path(key).parts, "expected a relative lab file")
    p = folder/key
    require(not folder.is_symlink() and all(not d.is_symlink() for d in p.parents if d.is_relative_to(folder)),
            "symlink in archive path")
    return read_file(p, limit)


def linkage(raw, dump, runtime_linked):
    """Independently compare the link map, section addresses in the ELF, and the selected TCM option."""
    text = raw.decode("utf-8", errors="strict")
    require(text.count("Memory Configuration") == 1 and text.count("Linker script and memory map") == 1,
            "invalid map structure")
    _, rest = text.split("Memory Configuration")
    regions, sections = rest.split("Linker script and memory map")
    expected = REGIONS.copy()
    if runtime_linked:
        expected.update(SIANT_DTCM=(0x20000000, 96 << 10), DTCMRAM=(0x20018000, 32 << 10))
    else:
        expected.update(DTCMRAM=(0x20000000, 128 << 10))
    pattern = r"^(\w+)\s+"+HEX+r"\s+"+HEX+r"\s+(\w+)\s*$"
    entries = re.findall(pattern, regions, re.M)
    actual = {name: (int(start, 16), int(length, 16)) for name, start, length, _ in entries}
    require(len(entries) == len(actual) and expected == actual, "unrecognized memory regions")
    used = {}
    for section in [*STANDARD, *(bridge.POOLS if runtime_linked else ())]:
        key = re.escape(section)
        fields = re.findall("^"+key+r"\s+"+HEX+r"\s+"+HEX+r"\b", sections, re.M)
        elf = re.findall(r"^\s*\d+\s+"+key+r"\s+([\da-fA-F]+)\s+([\da-fA-F]+)\s+", dump, re.M)
        require(len(fields) == len(elf) == 1, "missing or duplicate section "+section)
        start, size = (int(x, 16) for x in fields[0])
        require((size, start) == tuple(int(x, 16) for x in elf[0]) and size > 0, "map/ELF disagree "+section)
        if section in STANDARD:
            base, count = expected["FLASH" if section in (".isr_vector", ".text") else "DTCMRAM"]
            require(base <= start and start+size <= base+count, "section outside region "+section)
        else:
            require((start, size) == bridge.POOLS[section], "fixed section moved "+section)
        for name, old in used.items():
            require(start >= old["address"]+old["bytes"] or start+size <= old["address"],
                    "overlapping regions "+name+" "+section)
        used[section] = dict(address=start, bytes=size)
    require(used[".isr_vector"]["address"] == expected["FLASH"][0], "vector table moved")
    return dict(memory={k: dict(address=a, bytes=b) for k, (a, b) in expected.items()}, sections=used)


def compare_build(run, other, runtime_linked):
    """The compiler, nm and objdump only touch a locally rebuilt image from checked sources."""
    hashes = {}
    for ext in (".map", ".elf", ".hex", ".bin"):
        name = NAME+ext
        raw = load(run, "arm-build/"+name)
        require(raw == load(other, name), "clean build differs "+name)
        hashes[name] = sha(raw)
    dump = subprocess.check_output(["arm-none-eabi-objdump", "-h", other/(NAME+".elf")], timeout=15, text=True)
    audit = linkage(load(other, NAME+".map"), dump, runtime_linked)
    return dict(sha256=hashes, **audit)


def primary(st, run, rx, scratch, *, ospi=False):
    if ospi:
        evidence = octal.inspect(st, run, rx)
        report_name = "ospi-resources.json"
        signature = octal.VENDOR[rx]
    else:
        evidence = cubemx.verify_cube(run, st, st/("CubeMX-"+lab.VERSION)/"MX/db", None)
        serialized = encode(evidence).encode()
        require(load(run, "cubemx-evidence.json") == serialized, "different CubeMX evidence")
        # Match the sorted object received by the generator over the CLI.
        evidence = json.loads(serialized)
        require(evidence["hal_timebase"]["source_complete"] and not evidence["native_differences"],
                "HAL timebase or pin mismatch")
        report_name = "board-report.json"
        signature = bridge.SOURCES[rx]
    require(load(run, NAME+".ioc") == lab.input_config(rx, octal=ospi) and
            bridge.signature(run/NAME, vendor=True) == signature, "unrecognized Linux source tree")
    copy = shutil.copytree(run/NAME, scratch/NAME)
    require(bridge.signature(copy, vendor=True) == signature, "changed source copy")
    build = lab.build(copy, scratch/"build", rx)
    match = compare_build(run, scratch/"build", False)
    raw = load(run, report_name)
    if ospi:
        octal.check_vectors(scratch/"build"/(NAME+".bin"))
        octal.match_report(raw, evidence, build)
    else:
        expected = dict(schema_version=1, generator_verified=True, hardware_verified=False,
                        native_runtime_linked=False, deployable=False, flashed=False,
                        chip=evidence["part"], package=evidence["package"], cube=lab.VERSION,
                        firmware=evidence["firmware_package"], rx_stream=rx,
                        log=evidence["generator_log"], hal_checks=evidence["hal_checks"],
                        settings=evidence["settings"], clock=evidence["clock"], build=build,
                        clean_rebuild_match=["bin", "hex"], input_sha256=sha(load(run, NAME+".ioc")),
                        pinout_sha256=sha(load(run, "pinout.csv")))
        require(raw == (json.dumps(expected, indent=2)+"\n").encode(), "different HAL report")
    return dict(rx_stream=rx, runtime_linked=False, report_sha256=sha(raw), source_sha256=signature,
                flash_bytes=build["flash_bytes"], ioc_sha256=sha(load(run, NAME+"/"+NAME+".ioc")),
                log=evidence["generator_log"], **match)


def derivative(original, rebuilt, rx, ram):
    source = bridge.signature(rebuilt/NAME, vendor=False)
    require(source == bridge.signature(original/NAME, vendor=False), "different command source tree")
    for file in ("command-report.json", "cubemx-evidence.json", "identity.json", "vectors.json"):
        require(load(original, file) == load(rebuilt, file), "command evidence mismatch "+file)
    report = json.loads(load(rebuilt, "command-report.json"))
    require(report["rx_stream"] == rx and report["command_runtime_linked"] is True and
            report.get("ram_boot_check", False) is ram and report["hardware_verified"] is
            report["deployable"] is report["flashed"] is False, "incorrect H723 command profile")
    memory = report["build"]["runtime"]
    return dict(rx_stream=rx, runtime_linked=True, boot_ram=ram, source_sha256=source,
                report_sha256=sha(load(original, "command-report.json")), build_id=report["build_id"],
                ioc_sha256=sha(load(original, NAME+"/"+NAME+".ioc")),
                flash_bytes=report["build"]["flash_bytes"], dtcm_free=memory["dtcm_free_after_stack_heap"],
                dtcm_padding=memory["dtcm_padding_bytes"], stack_bytes=memory["dtcm_stack_bytes"],
                **compare_build(original, rebuilt/"arm-build", True))


def create(st, folder, wheel):
    require(not os.path.lexists(folder), "choose a new directory")
    for path in (st/("CubeMX-"+lab.VERSION), st/lab.PACKAGE, st/"pin-data"):
        require(not folder.resolve().is_relative_to(path.resolve()), "output overlaps vendor inputs")
    folder.mkdir(parents=True)
    for rx in (0, 2):
        lab.run(st, folder/"boards"/f"hal-tick-rx{rx}", rx)
        octal.generate(st, folder/"ospi", rx)
    for ram in (False, True):
        with contextlib.redirect_stdout(sys.stderr):
            runtime.check(folder/"boards", folder/("ram" if ram else "commands"), st, wheel, ram_selftest=ram)
    octal.probe(st, {i: folder/"ospi"/f"ospi-rx{i}" for i in (0, 2)}, wheel, folder/"ospi/resource-boot.json")


def audit(st, folder, wheel):
    for p in (folder, *(folder/d for d in ("boards", "ospi", "ram", "commands"))):
        require(p.is_dir() and not p.is_symlink(), "need a complete lab directory")
    projects, boots = {}, {}
    with tempfile.TemporaryDirectory(prefix="siant-h723-check-") as scratch:
        tmp = Path(scratch)
        captures = tmp/"clocks"/"fixtures"
        captures.mkdir(parents=True)
        for rx in (0, 2):
            for ospi in (False, True):
                name = ("ospi/ospi-" if ospi else "boards/hal-tick-")+f"rx{rx}"
                projects[name] = primary(st, folder/name, rx, tmp/name, ospi=ospi)
                clocks.vendor(tmp/name/"build", "ospi" if ospi else "boards", rx, captures)
        for ram in (False, True):
            kind = "ram" if ram else "commands"
            base = tmp/kind
            with contextlib.redirect_stdout(sys.stderr):
                runtime.check(folder/"boards", base, st, wheel, ram_selftest=ram)
            data = load(base, "runtime_boot.json")
            require(data == load(folder/kind, "runtime_boot.json"), "different CPU boot record "+kind)
            boots[kind] = sha(data)
            for rx in (0, 2):
                path = kind+("/hal-ram-" if ram else "/hal-command-")+f"rx{rx}"
                projects[path] = derivative(folder/path, tmp/path, rx, ram)
                runtime.fixture(tmp/path, kind+f"-rx{rx}", captures, ram)
        record = tmp/"ospi-boot.json"
        probe = octal.probe(st, {i: folder/"ospi"/f"ospi-rx{i}" for i in (0, 2)}, wheel, record,
                            clock_inputs=captures)
        data = load(folder/"ospi", "resource-boot.json")
        require(data == record.read_bytes(), "different driver admission record")
        boots["ospi"] = sha(data)
        readback = clocks.check(st, wheel, captures.parent, projects, probe)
    require(len(projects) == 8 and len(boots) == 3, "incomplete suite")
    acceptance = dict(schema_version=1, kind="siant-h723-linux-lab", part="STM32H723ZET6", cube=lab.VERSION,
                firmware=lab.PACKAGE, hardware_verified=False, deployable=False, flashed=False, mmio="synthetic",
                physical_protocol=None, measured_bandwidth=None, measured_power=None, external_access=False,
                wheel_sha256=lab.digest(wheel), matched_formats=["elf", "bin", "hex", "map"],
                boot_sha256=boots, projects=projects)
    return acceptance, readback


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("action", choices=("generate", "verify"))
    p.add_argument("--st-root", type=Path, default=ROOT/"out/st")
    p.add_argument("--wheel", type=Path, required=True, help="verified local Unicorn 2.1.4 wheel")
    p.add_argument("--clocks", type=Path, help="save the active register paths to a new JSON outside the suite")
    p.add_argument("--suite", type=Path, required=True, help="new directory for generate, existing for verify")
    args = p.parse_args()
    require(sys.platform == "linux" and platform.machine() == "x86_64", "Linux x86-64 only")
    st, folder, wheel = args.st_root.resolve(), args.suite.absolute(), args.wheel.resolve()
    require(not folder.is_symlink() and not any(p.is_symlink() for p in folder.parents), "lab path alias")
    require(not any(i in folder.parts for i in ("..", ".")), "relative lab path component")
    if args.clocks:
        require(not os.path.lexists(args.clocks) and args.clocks.parent.is_dir() and
                not args.clocks.resolve().is_relative_to(folder.resolve()), "expected a new clock file outside the suite")
    if args.action == "generate":
        status = doctor.report(st, None)
        require(status["ok"], "run siant-fw doctor for details "+str(status["diagnostics"]))
        create(st, folder, wheel)
    result, readback = audit(st, folder, wheel)
    content = (json.dumps(result, indent=2, sort_keys=True, allow_nan=False)+"\n").encode()
    if args.action == "generate":
        with (folder/"acceptance.json").open("xb") as fp:
            fp.write(content)
    else:
        require(content == load(folder, "acceptance.json"), "different lab acceptance record")
    readback["acceptance_sha256"] = sha(content)
    if args.clocks:
        with args.clocks.open("x", encoding="utf-8") as fp:
            json.dump(readback, fp, indent=2, sort_keys=True, allow_nan=False)
            fp.write("\n")
    print(json.dumps(dict(ok=True, projects=len(result["projects"]), matched=result["matched_formats"],
                          clock_images=len(readback["images"]), sha256=sha(content),
                          hardware_verified=False, deployable=False)))


if __name__ == "__main__":
    try:
        main()
    except (Invalid, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print("board-suite:", exc, file=sys.stderr)
        sys.exit(2)
