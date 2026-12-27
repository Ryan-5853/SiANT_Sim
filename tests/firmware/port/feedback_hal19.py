"""Live feedback with four independent copies of one verified, vectorless HAL19 test ELF."""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import feedback_port as fb
import test_hal19 as hal
from test_linear19 import compare_boards, digest, direct_folder, encode, port, read_file, require

HERE, ROOT = port.HERE, port.ROOT
WRAPPER = HERE/"feedback_hal19_node.c"


def _link(work, folder, rx, pads, out):
    # First run the entire HAL19 link audit. Reuse those exact verified objects
    # for a second, independent ELF. The only extra input sets the logical ID
    # before the real binder. Do not modify the generated main or startup code.
    base, audit = hal.link(work, folder, rx, pads)
    original = json.loads((base/"port.json").read_bytes())
    root = work/f"ospi/ospi-rx{rx}"
    vendor = root/"SiANT_H723ZE"
    drivers = vendor/"Drivers/STM32H7xx_HAL_Driver/Src"
    for key, sha in port.SOURCES.items():
        require(digest((drivers/f"stm32h7xx_hal_{key}.c").read_bytes()) == sha, "wrong driver source " + key)
    objects = []
    for key in hal.VENDOR:
        obj, = (root/"build").rglob(key+".c.obj")
        objects.append(obj)
    objects.extend(folder/(src.stem+".o") for src in hal.SOURCES)
    require({o.name: digest(o.read_bytes()) for o in objects} == audit["objects"], "HAL objects changed")
    flags = [*port.FLAGS, "-DSTM32H723xx", "-DUSE_HAL_DRIVER", "-DUSE_PWR_LDO_SUPPLY",
             "-DSIANT_TEST_HAL19_CLUSTER", "-I", folder, "-I", ROOT/"firmware/port", "-I", ROOT/"firmware/h723"]
    for inc in ("Inc", "Drivers/STM32H7xx_HAL_Driver/Inc", "Drivers/STM32H7xx_HAL_Driver/Inc/Legacy",
                "Drivers/CMSIS/Device/ST/STM32H7xx/Include", "Drivers/CMSIS/Include"):
        flags.extend(("-I", vendor/inc))
    node = folder/"feedback_node.o"
    port.run(folder, "arm-none-eabi-gcc", *flags, "-c", WRAPPER, "-o", node)
    calls = ["ExitRun0Mode", "SystemInit", "hal_prepare", "hal_service", "SysTick_Handler",
             "USART3_IRQHandler", *original["uart"]["handlers"].values()]
    path = out/"port.elf"
    port.run(folder, "arm-none-eabi-gcc", *port.ARCH, "-nostdlib", "-Wl,--gc-sections,--build-id=none",
             *["-Wl,-u," + k for k in calls], "-T", HERE/"hal19.ld", "-Wl,--wrap=fw_ospi_bind",
             *objects, node, work/port.LIBRARY, "-lm", "-lc", "-lgcc", "-o", path)
    raw = path.read_bytes()
    entry, _, sections, symbols = port.unpack_elf(raw)
    require(set(original["symbols"]) <= symbols.keys() and
            {"requested_node", "bound_node", "__wrap_fw_ospi_bind", "fw_ospi_bind"} <= symbols.keys() and
            entry == symbols["main"] and not {"Reset_Handler", "g_pfnVectors"} & symbols.keys() and
            digest(raw) != audit["elf_sha256"], "unexpected test-only functions")
    require(sections.keys() == original["sections"].keys() and sections[".text"]["base"] == 0x08000400 and
            sections[".bss"]["base"] + sections[".bss"]["bytes"] <= 0x2001c000, "unexpected vectorless layout")
    for name, section in sections.items():
        require(section["noload"] == (name not in (".text", ".data")), "load mode changed " + name)
        if name not in (".text", ".data", ".bss"):
            require(all(section[k] == original["sections"][name][k] for k in ("base", "bytes")),
                    "pool or DMA alias " + name)
    code = sections[".text"]
    dump = port.run(folder, "arm-none-eabi-objdump", "-d", path)
    success = hal.idle_loop(dump, bytes(1024) + raw[code["offset"]:code["offset"] + code["bytes"]])
    spec = dict(original, sha256=digest(raw), sections=sections, symbols=symbols, success=success)
    (out/"port.json").write_text(encode(spec))
    return spec["sha256"], dict(base_elf_sha256=audit["elf_sha256"], objects=audit["objects"],
                                wrapper_sha256=digest(WRAPPER.read_bytes()), wrapper_object_sha256=digest(node.read_bytes()),
                                uart_resource_sha256=audit["uart_sha256"], success=success, pads=pads)


def _fixture(work, suite, archive, sdk, rx, out):
    source, = (row for row in archive["projects"] if row["rx"] == rx)
    report = read_file(suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
    require(digest(report) == source["report_sha256"], "OSPI report changed")
    pads = {k: v["af"] for k, v in json.loads(report)["pins"].items()}
    folder = work/f"rx{rx}"
    folder.mkdir()
    elf, detail = _link(work, folder, rx, pads, out)
    runtime = ROOT/"firmware/runtime"
    sources = [runtime/(n+".c") for n in ("command", "stream", "compute", "layout", "kernels", "port_hal")]
    port.run(work, "cc", "-std=c11", "-fPIC", "-shared", "-O2", "-Wall", "-Wextra", "-Werror",
             "-ffp-contract=off", "-fno-fast-math", "-I", runtime, *sources, HERE.parent/"replay.c",
             "-lm", "-o", out/"peer.so")
    for module in (*hal.MODULES, HERE/"hal19_model.py", HERE/"native_uart.py", HERE/"arm_cluster.py"):
        shutil.copyfile(module, out/module.name)
    shutil.copyfile(HERE.parent/"replay.py", out/"fw_replay.py")
    detail.update(source=source, acceptance_sha256=archive["acceptance_sha256"],
                  resource_boot_sha256=archive["resource_boot_sha256"], peer_sha256=digest((out/"peer.so").read_bytes()))
    return dict(elf_sha256=elf, sdk_sha256=sdk["archive_sha256"], drivers=port.SOURCES, firmware="test_only",
                callbacks="foreground", deployable=False, hardware_verified=False, physical_protocol=None,
                startup=False, external_access=False, uart_rx_stream=rx, node_id_source="test_wrap", hal19=detail)


def _isolate(out, package, cfg):
    # Fixed Linux x86-64 interpreter, stdlib and runtime libraries only. Each
    # invocation gets its own PID/network namespaces and an empty writable tmpfs.
    python = Path("/usr/bin/python3").resolve(strict=True)
    stdlib = Path("/usr/lib")/python.name
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
               "--ro-bind", python, "/usr/bin/python3", "--ro-bind", stdlib, stdlib,
               "--ro-bind", "/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu",
               "--ro-bind", "/lib64/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2",
               "--ro-bind", package, "/package", "--ro-bind", out, "/fixtures",
               "--ro-bind", HERE.parent/"m7/boot_model.py", "/boot_model.py",
               "--ro-bind", HERE/"feedback_hal19_entry.py", "/entry.py",
               "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--remount-ro", "/", "--chdir", "/tmp",
               "/usr/bin/python3", "-I", "-B", "-S", "/entry.py"]
    # The last generated token is returned without another decode. The wall
    # watchdog is independent of the existing per-call M7 instruction guards.
    positions = len(cfg["prompt_ids"]) + cfg["max_new_tokens"] - 1
    require(1 <= positions <= 7, "feedback position budget")
    # Tiny has always used one 600-second watchdog for the entire case.
    budget = 600*positions if cfg["model"] == "smollm2" else 600
    child = subprocess.run(command, check=True, close_fds=True, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, timeout=budget)
    return fb.assets.read_json(child.stdout)


def run_hal(engine, manifest, config, st_root, wheel, suite, rx):
    """Same trusted arguments and result as run_arm, with the mandatory Linux suite and RX0 or RX2."""
    cfg = fb._settings(config, manifest, rx)
    require(rx is not None, "HAL19 needs RX0 or RX2")
    suite = direct_folder(suite)
    require(suite.is_dir(), "missing Linux suite")
    require(fb.CONTROLLER.is_file() and not fb.CONTROLLER.is_symlink(), "missing trusted feedback controller")
    with TemporaryDirectory(prefix="siant-hal-feedback-") as tmp:
        work = Path(tmp)
        out = work/"ro"
        out.mkdir()
        fb._stage_engine(engine, out)
        if manifest is not None:
            fb._stage_image(manifest, cfg, out)
        fb.extract(wheel, work/"package")
        archive = compare_boards(st_root.resolve(strict=True), suite, work, hal.PARAMETERS)
        sdk = port.library(work)
        header = _fixture(work, suite, archive, sdk, rx, out)
        (out/"config.json").write_text(fb.assets.canonical(cfg), encoding="utf-8")
        shutil.copyfile(fb.CONTROLLER, out/"firmware_feedback.py")
        result = _isolate(out, work/"package", cfg)
        require(result["console"] == "hal_usart3" and result["uart_rx_stream"] == rx and
                result["uart_resource_sha256"] == header["hal19"]["uart_resource_sha256"] and
                result["hal19"]["elf_sha256"] == header["elf_sha256"], "wrong HAL signal path")
        return header, result
