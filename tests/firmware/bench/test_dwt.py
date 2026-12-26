"""Build the isolated M7 benchmark with the read-only CMSIS DWT counter."""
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
from st_check import stage_headers
from verify import unpack_elf
import report


def inputs(driver):
    base, batches = report.collect(driver), report.nops(driver)
    cases = []
    for item in base["cases"] + batches["cases"]:
        tags = [["empty", "dispatch", "kernel", "dsp", "traffic"].index(item["scope"]),
                ["regular", "read", "write", "copy"].index(item["access"]),
                item["op"], item["fmt"], item["flags"], *item["args"],
                item["arithmetic_base_cycles"], item["axi_bytes"], item["dtcm_bytes"], item["signature"]]
        cases.append(dict(index=item["index"], nops=item.get("records", 0), fields=tags))
    return dict(driver_sha256=base["build"]["driver_sha256"], cases=cases)


def build(folder, vendor, driver):
    firmware = ROOT / "firmware/bench"
    sdk = library(folder)
    includes = stage_headers(vendor, folder)
    modules = ("bench", "dot", "counter", "dwt_cmsis")
    sources = [HERE / "dwt_fixture.c", *(firmware / f"{name}.c" for name in modules)]
    objects = []
    for path in sources:
        objects.append(path.stem + ".o")
        run(folder, "arm-none-eabi-gcc", *FLAGS, "-DSTM32H723xx", "-I", folder, *includes,
            "-c", path, "-o", objects[-1])
    fixture = folder / "fixture"
    fixture.mkdir()
    image = fixture / "bench.elf"
    run(folder, "arm-none-eabi-gcc", *ARCH, "-nostdlib", "-Wl,--gc-sections,--build-id=none",
        "-Wl,-u,dwt_prepare,-u,dwt_sample", "-T", HERE / "dwt.ld", *objects, LIBRARY,
        "-lm", "-lc", "-lgcc", "-o", image)
    data = image.read_bytes()
    entry, _, sections, symbols = unpack_elf(data)
    required = ("dwt_count", "dwt_prepare", "dwt_sample", "fw_measure", "fw_read_dwt",
                "fw_bench_prepare", "fw_bench_prepare_nops", "fw_bench_run", "fw_kernel",
                "fw_compute_request", "fw_bench_dot", "case_words", "sample_words")
    if (not all(k in symbols for k in required) or entry != symbols["dwt_count"]
            or "Reset_Handler" in symbols or ".vectors" in sections):
        raise RuntimeError("unexpected benchmark entry points")
    for name, address in (("axi", 0x24000000), ("dtcm", 0x20000000)):
        section = sections["." + name]
        if (symbols["bench_" + name] != address or section["base"] != address
                or section["bytes"] != 18432 or not section["noload"]):
            raise RuntimeError(f"unexpected {name} benchmark pool")
    info = dict(symbols=symbols, sections=sections, sha256=sha256(data).hexdigest(),
                sdk_sha256=sdk["archive_sha256"], **inputs(driver))
    (fixture / "dwt.json").write_text(json.dumps(info))
    return fixture


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("Usage: test_dwt.py ST_ROOT UNICORN_WHEEL BENCH_DRIVER")
    vendor, wheel, driver = (Path(p).resolve() for p in sys.argv[1:])
    with TemporaryDirectory(prefix="siant-h723-dwt-") as folder:
        staged = build(Path(folder), vendor, driver)
        run_isolated(wheel, staged, HERE / "dwt_model.py")
