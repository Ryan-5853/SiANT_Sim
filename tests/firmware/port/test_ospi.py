"""Compile the pinned ST drivers and test firmware on a synthetic CPU only."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import shutil
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(ROOT / "tools/firmware"))
from test_m7 import ARCH, FLAGS, LIBRARY, library, run
from test_boot import run_isolated
from st_check import PACKAGE, stage_headers
from verify import unpack_elf

SOURCES = {
    "ospi": "c6b599c6e03d0f29503372a5ea01a50dfce2b8e37a406e94beee45ea9c0dbf4c",
    "mdma": "674d7a273d208509e2941cb88d9419f549cbdfd35d4aa81b2da135bf1c1a30ad"
}


def build(folder, vendor):
    firmware = ROOT / "firmware/port"
    fixture = folder / "fixture"
    fixture.mkdir()
    sdk = library(folder)
    includes = stage_headers(vendor, folder)
    flags = [*FLAGS, "-DSTM32H723xx", "-DUSE_HAL_DRIVER", "-I", folder, "-I", firmware, *includes]
    objects = []
    for name, expected in SOURCES.items():
        file = "stm32h7xx_hal_" + name + ".c"
        data = (vendor / PACKAGE / "Drivers/STM32H7xx_HAL_Driver/Src" / file).read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError("ST driver input mismatch " + name)
        (folder / file).write_bytes(data)
        objects.append("hal_" + name + ".o")
        run(folder, "arm-none-eabi-gcc", *flags, "-c", file, "-o", objects[-1])
    for source in (firmware / "ospi.c", HERE / "lab.c"):
        objects.append(source.stem + ".o")
        run(folder, "arm-none-eabi-gcc", *flags, "-c", source, "-o", objects[-1])
    image = fixture / "port.elf"
    run(folder, "arm-none-eabi-gcc", *ARCH, "-nostdlib", "-Wl,--gc-sections,--build-id=none",
        "-Wl,-u,lab_frame,-u,lab_ticket,-u,lab_isolate", "-T", HERE / "lab.ld",
        *objects, LIBRARY, "-lm", "-lc", "-lgcc", "-o", image)
    data = image.read_bytes()
    _, _, sections, symbols = unpack_elf(data)
    functions = ["fw_ospi_bind", "fw_kernel", "fw_hal_take",
                 "HAL_OSPI_Init", "HAL_OSPI_Command", "HAL_OSPI_Transmit_DMA", "HAL_OSPI_Receive_DMA",
                 "HAL_OSPI_Abort_IT", "HAL_OSPI_IRQHandler", "HAL_MDMA_Init", "HAL_MDMA_Start_IT",
                 "HAL_MDMA_Abort_IT", "HAL_MDMA_IRQHandler"]
    if any(k not in symbols for k in functions) or "Reset_Handler" in symbols or ".vectors" in sections:
        raise RuntimeError("unexpected symbols in the isolated fixture")
    digest = sha256(data).hexdigest()
    info = dict(symbols=symbols, sections=sections, sha256=digest)
    (fixture / "port.json").write_text(json.dumps(info))
    print(json.dumps(dict(elf_sha256=digest, sdk_sha256=sdk["archive_sha256"], drivers=SOURCES,
                          firmware="test_only", callbacks="foreground", deployable=False,
                          hardware_verified=False, physical_protocol=None)), flush=True)
    return fixture


def add_cluster(fixture, capture):
    """Stage only regular data files. Code and native library come from this checkout."""
    runtime = ROOT / "firmware/runtime"
    sources = [runtime / (name + ".c") for name in ("command", "stream", "compute", "layout", "kernels", "port_hal")]
    run(fixture, "cc", "-std=c11", "-fPIC", "-shared", "-O2", "-Wall", "-Wextra", "-Werror",
        "-ffp-contract=off", "-fno-fast-math", "-I", runtime, *sources, HERE.parent / "replay.c",
        "-lm", "-o", "peer.so")
    shutil.copyfile(HERE.parent / "replay.py", fixture / "fw_replay.py")
    shutil.copyfile(HERE / "arm_cluster.py", fixture / "arm_cluster.py")
    (fixture / "capture").mkdir()
    if capture is None:
        from test_replay import capture as records, write_tape
        write_tape(fixture / "capture", records())
        (fixture / "self-check").touch()
        return
    for name in ("layout.json", "metadata.json", "replay.jsonl"):
        source = capture / name
        maximum = 1152 << 20 if name.endswith(".jsonl") else 8 << 20
        if source.is_symlink() or not source.is_file() or not 0 < source.stat().st_size <= maximum:
            raise ValueError(f"Invalid replay file {name}")
        with source.open("rb") as f, (fixture / "capture" / name).open("xb") as out:
            while data := f.read(1 << 20):
                maximum -= len(data)
                if maximum < 0:
                    raise ValueError(f"Excess input for {name}")
                out.write(data)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3, 4):
        raise SystemExit("Usage: test_ospi.py ST_ROOT [UNICORN_WHEEL [CAPTURE_DIR | --self-check]]")
    with TemporaryDirectory(prefix="siant-h723-port-") as path:
        fixtures = build(Path(path), Path(sys.argv[1]).resolve())
        external = len(sys.argv) == 4 and sys.argv[3] != "--self-check"
        if len(sys.argv) == 4:
            add_cluster(fixtures, Path(sys.argv[3]) if external else None)
        if len(sys.argv) > 2:
            run_isolated(Path(sys.argv[2]).resolve(), fixtures, HERE / "model.py",
                         timeout=600 if external else 60)
