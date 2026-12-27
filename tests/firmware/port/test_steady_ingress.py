"""CPU ingress, HAL callbacks and MMIO transactions under both RX configurations."""
from collections import Counter
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import feedback_hal19 as h


def decode(dump, event):
    instructions = {int(at, 16): op for at, op in re.findall(
        r"^\s*([\da-f]+):\s+(?:[\da-f]{4}\s+){1,2}([a-z][\w.]*)", dump, re.MULTILINE)}
    expected = {("r", 1): "ldrb", ("w", 1): "strb", ("r", 2): "ldrh", ("w", 2): "strh",
                ("r", 4): "ldr", ("w", 4): "str"}
    widths = Counter()
    unexpected = set()
    exclusive_loads, compare, commit = Counter(), Counter(), Counter()
    for pc, direction, width, n in event["sites"]:
        opcode = instructions.get(pc, "?").split(".")[0]
        if opcode == "ldrex" and direction == "r" and width == 4:
            exclusive_loads[pc] += n
        elif opcode == "strex" and width == 4:
            # Unicorn checks the previous word before each successful exclusive
            # write. These are transactions from the CPU model, not CPU cycles.
            (compare if direction == "r" else commit)[pc] += n
        elif opcode != expected[(direction, width)]:
            unexpected.add((hex(pc), opcode, direction, width))
        widths[direction+str(width)] += n
    h.require(compare == commit and sum(commit.values()) == sum(exclusive_loads.values()),
              "unpaired exclusive compare or store")
    h.require(not unexpected, f"unexpected CPU access sites {sorted(unexpected)}")
    h.require(widths == event["counts"], "observed widths do not match the ELF")
    return len(event["sites"])


def check(work, suite, archive, sdk, rx):
    out = work/f"ro{rx}"
    out.mkdir()
    header = h._fixture(work, suite, archive, sdk, rx, out)
    cfg = h.fb._settings(dict(model="tiny-dense", precision="f32", schedule="paired", prompt_ids=[2, 5, 7],
                              eos_id=None, max_new_tokens=3, image_sha256=None), None, rx)
    (out/"config.json").write_text(h.fb.assets.canonical(cfg))
    for name in ("steady_mmio.py", "steady_mmio_probe.py", "resume_wire.py"):
        shutil.copyfile(h.HERE/name, out/name)
    shutil.copyfile(h.HERE/"steady_ingress.py", out/"firmware_feedback.py")
    dump = h.port.run(work, "arm-none-eabi-objdump", "-d", out/"port.elf")
    result = h._isolate(out, work/"package", cfg)
    good = result["live"]
    h.require(good["stats"]["hal19"]["elf_sha256"] == header["elf_sha256"], "wrong ELF")
    traces = good["traces"]
    sites = [decode(dump, item) for item in [*traces, result["stall"]["trace"]]]
    print(h.encode(dict(rx=rx, elf=header["elf_sha256"], firmware_sites=sites,
                        cpu_accesses=[item["accesses"] for item in traces],
                        cpu_sha256=[item["cpu_trace_sha256"] for item in traces],
                        hse_stalled=result["stall"]["pc"], aligned_pages=result["aligned_pages"],
                        nonaligned_ldr=result["unaligned_ldr"], hardware_verified=False)))


def main(st, wheel, suite):
    with TemporaryDirectory(prefix="siant-mmio-audit-") as tmp:
        work = Path(tmp)
        h.fb.extract(wheel, work/"package")
        suite = h.direct_folder(suite)
        archive = h.compare_boards(st.resolve(strict=True), suite, work, h.hal.PARAMETERS)
        sdk = h.port.library(work)
        for rx in (0, 2):
            check(work, suite, archive, sdk, rx)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
