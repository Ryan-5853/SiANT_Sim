"""Compile the pinned ST drivers and test firmware on a synthetic CPU only."""
from hashlib import sha256
import json
from pathlib import Path
import sys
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


if __name__ == "__main__":
    with TemporaryDirectory(prefix="siant-h723-port-") as path:
        fixtures = build(Path(path), Path(sys.argv[1]).resolve())
        if len(sys.argv) > 2:
            run_isolated(Path(sys.argv[2]).resolve(), fixtures, HERE / "model.py")
