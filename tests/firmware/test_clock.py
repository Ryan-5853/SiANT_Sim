"""Build native images and an optional independent ST clock reader for CPU-only checks."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from test_boot import HERE, ROOT, build, run_isolated
from test_m7 import ARCH, FLAGS, run
from ioc import read_file
from st_check import PACKAGE, stage_headers
from verify import unpack_elf

M7 = HERE / "m7"
PINNED = {
    "CMSIS/Device/ST/STM32H7xx/Source/Templates/system_stm32h7xx.c":
        "29459e922f8c9e99fbee1008c09d5242fcd5ac4ceff4125b0133a73fc5731302",
    "STM32H7xx_HAL_Driver/Src/stm32h7xx_hal_rcc.c":
        "d94087028f3cfde2ce9e5d5c38b4daa594823c452052d1455a56e07cd33bd7c8",
    "STM32H7xx_HAL_Driver/Src/stm32h7xx_hal_rcc_ex.c":
        "ba3ffa42989a60a93e8de7f148cde4fa22c6853223d00d5d9954ad370c6012fe",
}


def build_reader(work, vendor):
    folder = work / "rcc"
    folder.mkdir()
    includes = stage_headers(vendor, folder)
    files = []
    for name, expected in PINNED.items():
        data = read_file(vendor / PACKAGE / "Drivers" / name, 1 << 20)
        if sha256(data).hexdigest() != expected:
            raise ValueError("Unexpected ST driver content: " + name)
        src = folder / Path(name).name
        src.write_bytes(data)
        files.append(src)
    objects = []
    for src in [*files, M7 / "clock_probe.c"]:
        obj = src.stem + ".o"
        run(folder, "arm-none-eabi-gcc", *FLAGS, "-DSTM32H723xx", "-DUSE_HAL_DRIVER",
            "-I", folder, *includes, "-c", src, "-o", obj)
        objects.append(obj)
    image = work / "fixtures/reader.elf"
    run(folder, "arm-none-eabi-gcc", *ARCH, "-nostdlib", "-Wl,--gc-sections,--build-id=none",
        "-Wl,-Ttext=0x08000000,-Tdata=0x20000000,-e,clock_probe", *objects, "-lm", "-lgcc", "-o", image)
    data = image.read_bytes()
    entry, _, sections, symbols = unpack_elf(data)
    required = {"clock_probe", "clock_samples", "SystemCoreClockUpdate", "HAL_RCC_GetSysClockFreq",
                "HAL_RCC_GetHCLKFreq", "HAL_RCCEx_GetPLL2ClockFreq"}
    if not required.issubset(symbols) or entry != symbols["clock_probe"] or "Reset_Handler" in symbols:
        raise ValueError("Invalid clock reader ELF")
    meta = dict(entry=entry, sha256=sha256(data).hexdigest(), samples=symbols["clock_samples"],
                sections=sections, inputs=PINNED)
    image.with_suffix(".json").write_text(json.dumps(meta))


def build_matrix(work):
    target_path = ROOT / "configs/targets/node0.json"
    tx = ("PD8", "PB10", "PC10")
    rx = ("PD9", "PB11", "PC11")
    for i in range(9):
        name = f"node{i}"
        if not i:
            build(work, name, "build", target_path)
            continue
        target = json.loads(target_path.read_bytes())
        board = json.loads((target_path.parent / target["board"]).read_bytes())
        profile = json.loads((target_path.parent / target["firmware"]).read_bytes())
        target.update(target_id=name, node_id=i, board="board.json", firmware="profile.json")
        board["clock"]["uart_source"] = "PCLK1" if i % 2 else "PLL2_Q"
        board["command"]["tx"]["pin"] = tx[i // 3]
        board["command"]["rx"]["pin"] = rx[i % 3]
        board["dma"]["rx"]["stream"] = i if i < 8 else 2
        board["dma"]["tx"]["stream"] = (i + 1) % 8
        board["memory"]["partition"] = f"{i % 4:02b}"
        profile.update(axi_pool_bytes=262144 - i % 4 * 65536, optimization="-O2" if i % 3 else "-Os")
        if i == 6:
            board["command"]["baud"] = 7500000  # BRR lower endpoint on PLL2Q
        if i == 8:
            board["command"].update(baud=1831, timeout_ms=4000)  # BRR upper endpoint
        for file, obj in (("board", board), ("profile", profile), ("target", target)):
            (work / (file + ".json")).write_text(json.dumps(obj))
        build(work, name, "build", work / "target.json")


def main(wheel, vendor=None):
    with TemporaryDirectory(prefix="siant-clock-") as temp:
        work = Path(temp)
        fixtures = work / "fixtures"
        fixtures.mkdir()
        if vendor:
            build_reader(work, Path(vendor))
        build_matrix(work)
        shutil.copyfile(M7 / "h723_clock.py", fixtures / "h723_clock.py")
        run_isolated(wheel, fixtures, M7 / "clock_model.py", timeout=150)


if __name__ == "__main__":
    main(*sys.argv[1:])
