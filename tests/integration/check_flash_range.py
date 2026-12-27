"""Compare FW3 mock-text erase sets with the Linux manager at every sector edge.

One continuous load, starting at application origin, for this synthetic H723ZE
profile only. Multi-load ELF images use the full firmware verifier.
"""
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/firmware"))
from config import Invalid
from h723 import layout
from verify import ImageError, affected_sectors

SECTOR = 131072
ORIGIN = 0x08000000


def vectors():
    board = json.loads((ROOT/"configs/boards/h723-lab.json").read_bytes())
    firmware = json.loads((ROOT/"configs/firmware/command.json").read_bytes())
    sample = dict(format="siant-mock-text-v1")
    sizes = [i*SECTOR+delta for i in range(5) for delta in (-1, 0, 1)]
    lists = [[], [1], [0, 0], [0, 2], [0, 1, 1], [1, 0], [0, 1, 3]]
    lists.extend(list(range(n)) for n in range(1, 5))
    for n in range(1, 5):
        for k in range(5-n):
            for reserved in permutations(range(n, 4), k):
                memory = dict(board["memory"], flash_bytes=n*SECTOR, reserved_sectors=list(reserved))
                _, flash = layout(dict(board, memory=memory), firmware)
                for size in sizes:
                    try:
                        expected = affected_sectors(flash, [dict(base=ORIGIN, bytes=size)])
                    except ImageError:
                        expected = None
                    for sectors in lists:
                        yield dict(sample, flash=flash, image_bytes=size, affected_sectors=sectors), sectors == expected

    invalid = [dict(flash_bytes=1), dict(flash_bytes=SECTOR+1), dict(flash_origin=ORIGIN+SECTOR)]
    invalid.extend(dict(reserved_sectors=bad) for bad in ([3, 3], [4], [0], [1], ["2"], [False]))
    for changed in invalid:
        memory = dict(board["memory"], flash_bytes=2*SECTOR, reserved_sectors=[])
        memory.update(changed)
        try:
            layout(dict(board, memory=memory), firmware)
        except Invalid:
            flash = dict(origin=memory["flash_origin"], bytes=memory["flash_bytes"], device_bytes=4*SECTOR,
                         sector_bytes=SECTOR, reserved_sectors=memory["reserved_sectors"])
            yield dict(sample, flash=flash, image_bytes=1, affected_sectors=[0]), False
        else:
            raise AssertionError(f"unexpected board acceptance: {changed}")


def main(node):
    cases, expected = zip(*vectors())
    if len(cases) != 3969 or sum(expected) != 108:
        raise AssertionError("sector matrix changed")
    # No answer bits cross into the manager process.
    proc = subprocess.run([node, Path(__file__).with_suffix(".mjs")], cwd=ROOT,
                          input=json.dumps(cases).encode("ascii"), stdout=subprocess.PIPE,
                          timeout=20, check=True)
    observed = json.loads(proc.stdout)
    if type(observed) is not list:
        raise AssertionError("missing verdicts")
    for item, want, got in zip(cases, expected, observed, strict=True):
        if got is not want:
            raise AssertionError(f"{item}: expected {want}, got {got}")
    print(f"{len(cases)} H723ZE mock sector cases agree, {sum(expected)} accepted, "
          f"{len(cases)-sum(expected)} rejected")


if __name__ == "__main__":
    main(sys.argv[1])
