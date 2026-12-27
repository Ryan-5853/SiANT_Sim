"""Verify bounded peripheral pages against the original HAL hooks on both routes."""
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import feedback_hal19 as h


def check(work, suite, archive, sdk, rx):
    out = work/f"ro{rx}"
    out.mkdir()
    header = h._fixture(work, suite, archive, sdk, rx, out)
    cfg = h.fb._settings(dict(model="tiny-dense", precision="f32", schedule="paired", prompt_ids=[2, 5, 7],
                              eos_id=None, max_new_tokens=3, image_sha256=None), None, rx)
    (out/"config.json").write_text(h.fb.assets.canonical(cfg))
    for name in ("steady_mmio.py", "resume_wire.py"):
        shutil.copyfile(h.HERE/name, out/name)
    shutil.copyfile(h.HERE/"steady_mmio_probe.py", out/"firmware_feedback.py")
    result = h._isolate(out, work/"package", cfg)
    stats = result["stats"]
    h.require(stats["hal19"]["elf_sha256"] == header["elf_sha256"] and stats["uart_rx_stream"] == rx
              and stats["console"] == "hal_usart3" and stats["uart_wraps"] == 4, "unexpected UART profile")
    h.require(len(result["faults"]) == 4 and len(result["traces"]) == 4 and result["rollovers"] == [1]*4,
              "missing alias, fault or rollover checks")
    print(h.encode(dict(rx=rx, elf=header["elf_sha256"], traces=result["traces"], hardware_verified=False)))
    return stats["transport_sha256"], header["elf_sha256"]


def main(st, wheel, suite):
    with TemporaryDirectory(prefix="hal19-mmio-") as tmp:
        work = Path(tmp)
        h.fb.extract(wheel, work/"package")
        suite = h.direct_folder(suite)
        archive = h.compare_boards(st.resolve(strict=True), suite, work, h.hal.PARAMETERS)
        sdk = h.port.library(work)
        a, b = [check(work, suite, archive, sdk, rx) for rx in (0, 2)]
        h.require(a[0] == b[0] and a[1] != b[1], "unexpected route identity or transfer difference")


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
