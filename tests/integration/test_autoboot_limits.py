#!/usr/bin/env python3
"""Link the exact test-only boot objects at, and one byte beyond, the xE limits.

No ELF escapes the temporary directory. The positive fill probes are linker
fixtures only. The CPU harness always uses the separately pinned unfilled ELF.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"firmware/port"))
import test_auto19 as auto
from test_auto19 import hand, layout, legacy, port, require, reset, vf

# Independent physical bounds, and usage for the two pinned linked fixtures.
BUDGET = dict(TABLE=(0x08000000, 1024, 716), FLASH=(0x08000400, 511*1024, 41596),
              DTCM=(0x20000000, 96*1024, 96*1024), SYS=(0x20018000, 16*1024, 5128),
              STACK=(0x2001C000, 16*1024, 16*1024), AXI=(0x24000000, 320*1024, 307200),
              DMA=(0x30004000, 16*1024, 2112))


def run_link(args, directory, label, script, reason=None):
    desc = directory/(label+".ld")
    elf = directory/(label+".elf")
    desc.write_text(script, encoding="ascii")
    proc = subprocess.run([*args, "-T", desc, "-o", elf], cwd=directory, capture_output=True,
                          text=True, timeout=45, env=dict(PATH=os.environ["PATH"], TMPDIR=str(directory), LC_ALL="C"))
    if reason:
        require(proc.returncode != 0 and not elf.exists()
                and any(line.endswith(reason) for line in proc.stderr.splitlines()),
                f"expected {reason} in {label}, got {proc.stderr[:600]}")
        return None
    require(proc.returncode == 0 and elf.is_file(), f"bad edge link {label}: {proc.stderr[:600]}")
    return elf.read_bytes()


def trial(work, path, rx, prior):
    args, changed = layout.commands(work, rx, prior, path)
    script = layout.xe.SCRIPT.read_text(encoding="ascii")
    good = run_link(args, path, "control", script)
    require(sha256(good).hexdigest() == auto.IMAGES[rx], "boot image drift")
    require(changed["bytes"] == 56 and len(changed["rejected_changes"]) == 6, "changed insertion")
    discard, data = "    /DISCARD/", "    .data : {"
    require(script.count(discard) == script.count(data) == 1, "ambiguous linker fixture")
    results = {}
    for name, (base, capacity, used) in BUDGET.items():
        space = capacity-used
        # The final four physical bytes of Flash are reserved in the CPU model.
        # Fill up to this sentinel BEFORE .data, which has a load address in Flash.
        safe = space-4 if name == "FLASH" else space
        marker = data if name == "FLASH" else discard
        if safe:
            block = f"    .probe : {{ . += {safe-1}; BYTE(0x5a) }} > {name}\n"
            expected_end = base+used+safe
            end = ("_sidata + SIZEOF(.data)" if name == "FLASH" else "ADDR(.probe) + SIZEOF(.probe)")
            positive = script.replace(marker, block+marker)+f'\nASSERT({end} == {expected_end}, "wrong end")\n'
            run_link(args, path, name+"-exact", positive)
        if name == "FLASH":
            block = f"    .probe : {{ . += {safe}; BYTE(1) }} > FLASH\n"
            run_link(args, path, "return-guard", script.replace(data, block+data),
                     "overlap with model return address")
        # Count the final byte against the real MEMORY region. With FLASH the
        # probe follows the .data load image so there is no alignment padding.
        bad = f"    .probe : {{ . += {space}; BYTE(1) }} > {name}\n"
        run_link(args, path, name+"-over", script.replace(discard, bad+discard),
                 f"region `{name}' overflowed by 1 byte")
        results[name] = dict(base=base, capacity=capacity, used=used, safe_added=safe, rejected_added=space+1)
    return dict(rx=rx, elf_sha256=sha256(good).hexdigest(), model_return_reserved=4, regions=results)


def check(st, suite, work):
    source = legacy.compare_boards(st, suite, work, legacy.PARAMETERS)
    port.library(work)
    peer = work/"peer"
    peer.mkdir()
    port.add_cluster(peer, None)
    routes = []
    for project in source["projects"]:
        rx = project["rx"]
        raw = hand.read_file(suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
        require(sha256(raw).hexdigest() == project["report_sha256"], "source changed")
        pads = {k: v["af"] for k, v in json.loads(raw)["pins"].items()}
        base, initial = reset.link(work, rx, pads, peer)
        _, prior = hand.relink(work, rx, base, initial, [])
        require(prior["elf_sha256"] == vf.IMAGES[rx], "original boot image drift")
        path = work/f"links-{rx}"
        path.mkdir()
        routes.append(trial(work, path, rx, prior))
    require([a["rx"] for a in routes] == [0, 2], "missing USART route")
    return dict(schema="siant-autoboot-link-v1", routes=routes,
                hardware_verified=False, flashed=False, deployable=False)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("st-root", "suite"):
        parser.add_argument("--"+key, type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="autoboot-edges-") as name:
        proof = check(args.st_root.resolve(strict=True), hand.direct_folder(args.suite), Path(name))
    print(json.dumps(proof, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
