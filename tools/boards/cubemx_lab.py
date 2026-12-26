#!/usr/bin/env python3
"""Install the pinned Linux release or generate an isolated H723ZE laboratory project."""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "SiANT_H723ZE"
VERSION = "6.18.1"
PACKAGE = "STM32Cube_FW_H7_V1.13.1"
ARCHIVE = "08c4cef5487cd7d36c1f1e6e0267396a4e2e17f6aace401229ed7ed0baf7841f"
MX_EXE = "a2315225fc7d3107c48fd45e20fda092651565b3fd5056bb14e4ac258640d4c9"
JAVA = "cb255f2795b07ec5db97aa7694753c37342851f0867a5979b20e74ff2151ccb3"
INPUT_SHA = "80875911fa3bb1cba7affa7e0d99a10dd4787b7429acbc0bf193789fed13a2b4"
OCTAL_SHA = "2eab1817389df45a1a9383f5bdadc3567e956f1ba38c6cf0ce104e01e0e07f65"


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_mx(mx):
    require(digest(mx/"STM32CubeMX") == MX_EXE, "unexpected CubeMX executable")
    require(digest(mx/"jre/bin/java") == JAVA, "unexpected bundled JRE")


def install(package, root):
    require(package.is_file() and package.stat().st_size == 672519543 and digest(package) == ARCHIVE,
            "expected the ST Linux 6.18.1 distribution archive")
    dest = root/("CubeMX-"+VERSION)
    require(not os.path.lexists(dest), f"installation already exists: {dest}")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)/"install"
        subprocess.run(["unzip", "-qn", package, "-d", stage], check=True)
        subprocess.run(["unzip", "-qn", stage/"JavaJre.zip", "-d", stage/"MX"], check=True)
        (stage/"MX/jre/bin/java").chmod(0o755)
        check_mx(stage/"MX")
        stage.rename(dest)
    return {"cube": VERSION, "path": str(dest/"MX")}


def input_config(rx, *, octal=False):
    require(rx in (0, 2) and type(rx) is int, "expected RX Stream 0 or 2")
    path = ROOT/"configs/lab"/("ospi1" if octal else ".")/(NAME+".ioc")
    content = path.read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(content).hexdigest() == (OCTAL_SHA if octal else INPUT_SHA), "unrecognized lab template")
    return content.replace(b"DMA1_Stream0", f"DMA1_Stream{rx}".encode("ascii"))


def command(mx, fw, dest, home):
    # CubeMX must not touch another user's settings, network, probes or serial ports.
    # Keep absolute paths stable so CubeMX can save a correct relative custom FW path.
    return ["bwrap", "--die-with-parent", "--new-session", "--unshare-all", "--clearenv",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
            *(s for p in ("/etc/hosts", "/etc/fonts", "/etc/passwd", "/etc/group", "/etc/ld.so.cache",
                           "/etc/alternatives", "/var/cache/fontconfig")
              for s in ("--ro-bind-try", p, p)),
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--ro-bind", mx, mx, "--ro-bind", fw, fw, "--bind", dest, dest,
            "--setenv", "HOME", home, "--setenv", "USER", "siant",
            "--setenv", "LANG", "C.UTF-8", "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "JAVA_TOOL_OPTIONS",
            f"-Duser.home={home} -Djava.util.prefs.systemRoot={home}/prefs -Dfile.encoding=UTF-8",
            "--chdir", mx, "xvfb-run", "-a", "-s", "-screen 0 1280x800x24 -nolisten tcp",
            "./jre/bin/java", "--add-exports=java.desktop/sun.awt=ALL-UNNAMED",
            "--add-opens=java.desktop/java.awt=ALL-UNNAMED", "-jar", "./STM32CubeMX",
            "-q", dest/"run.txt"]


def generate(mx, fw, dest, rx, *, octal=False):
    for path in (mx, fw, dest):
        require(re.fullmatch(r"[/A-Za-z0-9_.+-]+", str(path)), "use a simple absolute Linux lab path")
    require(not dest.is_relative_to(mx) and not dest.is_relative_to(fw), "output overlaps tools")
    config = input_config(rx, octal=octal)
    dest.mkdir(parents=True, exist_ok=False)
    src = dest/(NAME+".ioc")
    src.write_bytes(config)
    (dest/"run.txt").write_text(
        f"config load {src}\nproject name {NAME}\nproject toolchain CMake\nproject path {dest}\n"
        f'project SetCustomFwPath "{fw}"\nconfig save {src}\n'
        f"config saveext {dest}/defaults.ioc\ncsv pinout {dest}/pinout.csv\nproject generate\nexit\n",
        encoding="ascii")
    with tempfile.TemporaryDirectory(prefix=".mx-user-", dir=dest) as home_name:
        home = Path(home_name)
        (home/"prefs/.systemPrefs").mkdir(parents=True)
        repo = home/"STM32Cube/Repository"
        repo.mkdir(parents=True)
        (repo/PACKAGE).symlink_to(fw, target_is_directory=True)
        with (dest/"mx.log").open("xb") as log:
            subprocess.run(command(mx, fw, dest, home), stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=180, stdin=subprocess.DEVNULL)
    require(src.read_bytes() == config, "input was unexpectedly changed")


def verify(root, mx, dest=None):
    args = [ROOT/"tools/firmware/siant-fw"]
    if dest is None:
        args.extend(["verify-st", "--target", ROOT/"configs/targets/node0.json"])
    else:
        args.extend(["verify-cubemx", "--cube-db", mx/"db", "--input", dest])
    proc = subprocess.run(args+["--vendor-root", root], stdout=subprocess.PIPE, check=True, timeout=90)
    evidence = json.loads(proc.stdout)
    require(evidence["ok"] and not evidence["hardware_verified"], "invalid evidence")
    if dest is not None:
        require(evidence["generator_verified"] and evidence["native_differences"] == [],
                "generated configuration differs from the native firmware")
        (dest/"cubemx-evidence.json").write_bytes(proc.stdout)
    return evidence


CORE_HANDLERS = {2: "NMI_Handler", 3: "HardFault_Handler", 4: "MemManage_Handler",
                 5: "BusFault_Handler", 6: "UsageFault_Handler", 15: "SysTick_Handler"}


def inspect_vectors(raw, symbols, rx):
    require(256 < len(raw) <= 512*1024, "invalid Flash image length")
    stack, reset = struct.unpack_from("<II", raw)
    require(stack == 0x20020000 and reset == (symbols["Reset_Handler"] | 1)
            and 0x08000000 <= reset < 0x08000000+len(raw), "startup vectors")
    for index, name in CORE_HANDLERS.items():
        pointer, = struct.unpack_from("<I", raw, 4*index)
        require(pointer == (symbols[name] | 1) and symbols[name] != symbols["Default_Handler"]
                and 0x08000000 <= pointer < 0x08000000+len(raw), f"core vector {index} {name}")
    irq = {11+rx: f"DMA1_Stream{rx}_IRQHandler", 12: "DMA1_Stream1_IRQHandler",
           39: "USART3_IRQHandler", 11+(2-rx): "Default_Handler"}
    for n, symbol in irq.items():
        pointer, = struct.unpack_from("<I", raw, 4*(16+n))
        require(pointer == (symbols[symbol] | 1) and 0x08000000 <= pointer < 0x08000000+len(raw)
                and (symbol == "Default_Handler" or symbols[symbol] != symbols["Default_Handler"]),
                f"IRQ {n} does not resolve to {symbol}")
    return {f"IRQ_{n}": s for n, s in irq.items()}


def inspect_calls(disassembly, symbols, strong, rx, *, ram_selftest=False):
    """Catch a weak alias, a no-op ISR, or an unhooked HAL timebase after linking."""
    edges = {"main": ("HAL_Init", "SystemClock_Config", "HAL_UART_Init"),
             "HAL_Init": ("HAL_InitTick",), "HAL_InitTick": ("HAL_SYSTICK_Config",),
             "SysTick_Handler": ("HAL_IncTick",),
             f"DMA1_Stream{rx}_IRQHandler": ("HAL_DMA_IRQHandler",),
             "DMA1_Stream1_IRQHandler": ("HAL_DMA_IRQHandler",),
             "USART3_IRQHandler": ("HAL_UART_IRQHandler",)}
    if ram_selftest:
        edges.update(main=("HAL_Init", "SystemClock_Config", "siant_command_main"),
                     siant_command_main=("fw_ram_selftest", "fw_init", "__wrap_board_init"),
                     __wrap_board_init=("HAL_UART_Init", "board_init"))
    required = set(CORE_HANDLERS.values()) | {name for name in edges if name.endswith("IRQHandler")}
    require(required <= strong, f"missing strong handlers: {sorted(required-strong)}")
    bodies = {}
    for segment in re.split(r"(?m)(?=^[\da-f]+ <[\w.$]+>:$)", disassembly):
        match = re.match(r"[\da-f]+ <([\w.$]+)>:", segment)
        if match:
            bodies[match.group(1)] = segment
    checked = []
    for name, targets in edges.items():
        direct = {(int(address, 16), label) for address, label in re.findall(
            r"\s(?:blx?|b(?:\.w)?)\s+([\da-f]+) <([\w.$]+)>", bodies.get(name, ""))}
        for target in targets:
            require(target in symbols and (symbols[target], target) in direct, f"missing {name} -> {target}")
            checked.append([name, target])
    return checked


def audit_binary(build, rx, *, layout_check=None, ram_selftest=False):
    elf, binary, ihex = (build/(NAME+"."+ext) for ext in ("elf", "bin", "hex"))
    for fmt, path in (("binary", binary), ("ihex", ihex)):
        subprocess.run(["arm-none-eabi-objcopy", "-O", fmt, elf, path], check=True)
    tables = subprocess.check_output(["arm-none-eabi-nm", "-n", elf], text=True)
    symbols = {name: int(address, 16) for address, name in
               re.findall(r"^([a-fA-F0-9]+) [TtW] (\w+)$", tables, re.M)}
    vectors = inspect_vectors(binary.read_bytes(), symbols, rx)
    strong = set(re.findall(r"^[a-fA-F0-9]+ T (\w+)$", tables, re.M))
    disassembly = subprocess.check_output(["arm-none-eabi-objdump", "-d", elf], text=True)
    calls = inspect_calls(disassembly, symbols, strong, rx, ram_selftest=ram_selftest)
    row = subprocess.check_output(["arm-none-eabi-size", elf], text=True).splitlines()[-1].split()
    text, data, bss = map(int, row[:3])
    flash = binary.stat().st_size
    require(0 < text+data <= flash <= 524288, "firmware Flash limit including gaps")
    extra = {}
    if layout_check is None:
        require(data+bss <= 131072, "initialization RAM limit")
    else:
        extra["runtime"] = layout_check(elf, binary, tables, data+bss)
    return dict(flash_bytes=flash, flash_padding_bytes=flash-(text+data),
                ram_data_bss_bytes=data+bss, bin_bytes=flash,
                core_vectors={str(k): v for k, v in CORE_HANDLERS.items()}, irq_vectors=vectors,
                linked_branches=calls, sha256={p.name: digest(p) for p in (elf, binary, ihex)}, **extra)


def build(source, build_dir, rx, *, layout_check=None, ram_selftest=False):
    with (build_dir.parent/"compile.log").open("xb") as log:
        for args in (["cmake", "-S", source, "-B", build_dir, "-G", "Ninja",
                      f"-DCMAKE_TOOLCHAIN_FILE={source}/cmake/gcc-arm-none-eabi.cmake",
                      "-DCMAKE_BUILD_TYPE=Release"],
                     ["cmake", "--build", build_dir, "-j4"]):
            subprocess.run(args, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=240)
    return audit_binary(build_dir, rx, layout_check=layout_check, ram_selftest=ram_selftest)


def run(root, dest, rx):
    mx = root/("CubeMX-"+VERSION)/"MX"
    check_mx(mx)
    verify(root, mx)
    generate(mx, root/PACKAGE, dest, rx)
    evidence = verify(root, mx, dest)
    primary = build(dest/NAME, dest/"arm-build", rx)
    # Copy only generated sources. No original build or cached CMake state.
    with tempfile.TemporaryDirectory(prefix="siant-rebuild-", dir=dest) as tmp:
        other = Path(tmp)
        clean = shutil.copytree(dest/NAME, other/NAME)
        rebuilt = build(clean, other/"build", rx)
        for ext in (".bin", ".hex"):
            key = NAME+ext
            require(primary["sha256"][key] == rebuilt["sha256"][key], f"{ext} rebuild mismatch")
    result = dict(schema_version=1, generator_verified=True, hardware_verified=False,
                  native_runtime_linked=False, deployable=False, flashed=False,
                  chip=evidence["part"], package=evidence["package"], cube=VERSION,
                  firmware=evidence["firmware_package"], rx_stream=rx,
                  log=evidence["generator_log"], hal_checks=evidence["hal_checks"],
                  settings=evidence["settings"], clock=evidence["clock"],
                  build=primary, clean_rebuild_match=["bin", "hex"],
                  input_sha256=digest(dest/(NAME+".ioc")), pinout_sha256=digest(dest/"pinout.csv"))
    (dest/"board-report.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--st-root", type=Path, default=ROOT/"out/st")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("install").add_argument("--archive", type=Path, required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--output", type=Path, required=True)
    gen.add_argument("--rx-stream", type=int, choices=[0, 2], default=0)
    args = parser.parse_args()
    try:
        require(sys.platform == "linux" and platform.machine() == "x86_64", "Linux x86_64 required")
        root = args.st_root.resolve()
        if args.action == "install":
            result = install(args.archive.resolve(), root)
        else:
            require(not os.path.lexists(args.output), "output must be a new directory")
            result = run(root, args.output.resolve(), args.rx_stream)
        print(json.dumps(result))
        return 0
    except (OSError, KeyError, ValueError, struct.error, subprocess.SubprocessError) as exc:
        print(f"cubemx-lab: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
