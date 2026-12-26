"""Exercise host-side endpoint drivers against ISA v0.1, independent of either codec.

Each process starts in IDLE with MCU 0 and the lab-1 pools. A line is one
request or reply in hex. A lone '-' means the receiver discarded the frame.
Only test executables are used here. This tool has no device transport.
"""

from __future__ import annotations

import argparse
import binascii
from dataclasses import dataclass
from pathlib import Path
import struct
import subprocess


# ISA §7.1, copied from the specification rather than produced by a DUT.
FILL = bytes.fromhex(
    "5341000101000100 0100000001000000 1300000000000001 20000000a5000000 "
    "0000000000000000 0000000000000000 c3f1e49f"
)
FILLED = bytes.fromhex(
    "5341000181000100 0100000001000000 0000ffff01000000 0000000000000000 "
    "0000000000000000 0000000000000000 554b9f27"
)
AXI, DTCM = 0x01000000, 0x02000000
AXI_BYTES, DTCM_BYTES = 256 * 1024, 96 * 1024


def frame(epoch: int, seq: int, body: bytes, kind: int = 1) -> bytes:
    header = struct.pack("<2sBBBBHII", b"SA", 0, 1, kind, 0, len(body) // 32, epoch, seq)
    packet = header + body
    return packet + struct.pack("<I", binascii.crc32(packet))


def ins(op: int, *words: int) -> bytes:
    return struct.pack("<B3x7I", op, *words, *([0] * (7 - len(words))))


def reply(epoch: int, seq: int, count: int = 1, *, error: int = 0,
          index: int = 0xFFFF, detail: int = 0, report: tuple[int, int, int] | None = None) -> bytes:
    extra = (*report, AXI_BYTES, DTCM_BYTES) if report else (0,) * 5
    body = struct.pack("<HHII5I", error, index, 0 if error else count, detail, *extra)
    return frame(epoch, seq, body, 0xFF if error else 0x81)


@dataclass(frozen=True)
class Case:
    name: str
    request: bytes
    expected: bytes | None


def controls() -> list[Case]:
    probe = frame(0, 0, ins(3))
    reset = frame(1, 0, ins(2))
    return [
        Case("probe at power-on", probe, reply(0, 0, report=(0, 0, 0))),
        Case("reset", reset, reply(1, 0)),
        Case("replay last reset", reset, reply(1, 0)),
        Case("probe in ready", probe, reply(0, 0, report=(1, 1, 1))),
        Case("bad CRC", FILL[:28] + bytes([FILL[28] ^ 1]) + FILL[29:], None),
        Case("truncated frame", FILL[:-1], None),
        Case("FILL golden vector", FILL, FILLED),
        Case("probe after FILL", probe, reply(0, 0, report=(1, 1, 2))),
        Case("replay FILL after probe", FILL, FILLED),
        Case("changed body, same sequence", frame(1, 1, ins(0)), reply(1, 1, error=3, detail=2)),
        Case("skipped sequence", frame(1, 3, ins(0)), reply(1, 3, error=3, detail=2)),
        Case("old RESET", reset, reply(1, 0, error=3, detail=2)),
        Case("different pools", frame(1, 2, ins(0x12, DTCM, AXI, 32)), reply(1, 2)),
        Case("REPORT consumes its sequence", frame(1, 3, ins(3)), reply(1, 3, report=(1, 1, 4))),
        Case("last instruction may halt", frame(1, 4, ins(0) + ins(1)), reply(1, 4, 2)),
        Case("probe in halted", probe, reply(0, 0, report=(3, 1, 5))),
        Case("reset to next epoch", frame(2, 0, ins(2)), reply(2, 0)),
        Case("rejected old epoch", FILL, reply(1, 1, error=3, detail=1)),
        Case("reset invalidated AXI", frame(2, 1, ins(0x12, DTCM, AXI, 1)),
             reply(2, 1, error=10, index=0, detail=AXI)),
        Case("reset invalidated DTCM", frame(2, 2, ins(0x12, AXI, DTCM, 1)),
             reply(2, 2, error=10, index=0, detail=DTCM)),
    ]


def batches() -> list[Case]:
    last_a, last_d = AXI + AXI_BYTES - 1, DTCM + DTCM_BYTES - 1
    bad = frame(1, 1, ins(0x13, AXI, 1, 42) + ins(0xFA))
    rejected = reply(1, 1, error=5, index=1, detail=0xFA)
    return [
        Case("reset for batches", frame(1, 0, ins(2)), reply(1, 0)),
        Case("second record invalid", bad, rejected),
        Case("replay failed batch", bad, rejected),
        Case("failed batch left first destination invalid", frame(1, 2, ins(0x12, DTCM, AXI, 1)),
             reply(1, 2, error=10, index=0, detail=AXI)),
        Case("nonzero reserved byte", frame(1, 3, b"\0\0\0\1" + bytes(28)),
             reply(1, 3, error=6, index=0, detail=3)),
        Case("same-batch dependency at last byte", frame(1, 4, ins(0x13, last_a, 1, 0xFF)
             + ins(0x12, last_d, last_a, 1)), reply(1, 4, 2)),
        Case("first and last address", frame(1, 5, ins(0x12, AXI, last_d, 1)), reply(1, 5)),
        Case("maximum records", frame(1, 6, ins(0) * 16), reply(1, 6, 16)),
        Case("report after maximum frame", frame(1, 7, ins(3)), reply(1, 7, report=(1, 1, 8))),
    ]


def recovery() -> list[Case]:
    """A damaged header/body must not consume a sequence or replace the retry cache."""
    bad_version = bytearray(FILL[:-4])
    bad_version[3] = 2
    unsupported = bytes(bad_version) + struct.pack("<I", binascii.crc32(bad_version))
    return [
        Case("reset for framing", frame(1, 0, ins(2)), reply(1, 0)),
        Case("unsupported version", unsupported, reply(1, 1, error=1, detail=1)),
        Case("too many records", frame(1, 1, ins(0) * 17), None),
        Case("short header", FILL[:8], None),
        Case("restore framing", FILL, FILLED),
        Case("bad CRC on next frame", frame(1, 2, ins(0))[:-4] + bytes(4), None),
        Case("retry cache survived CRC error", FILL, FILLED),
        Case("HALT", frame(1, 2, ins(1)), reply(1, 2)),
        Case("FILL after HALT", frame(1, 3, ins(0x13, AXI, 1, 0)),
             reply(1, 3, error=4, detail=3)),
        Case("REPORT in halted", frame(1, 4, ins(3)), reply(1, 4, report=(3, 1, 5))),
        Case("recover at larger epoch", frame(42, 0, ins(2)), reply(42, 0)),
        Case("ready again", frame(42, 1, ins(0)), reply(42, 1)),
    ]


def check_driver(driver: Path, cases: list[Case]) -> None:
    payload = "".join(c.request.hex() + "\n" for c in cases)
    proc = subprocess.run([driver.resolve()], input=payload, text=True, capture_output=True,
                          timeout=15, check=False)
    if proc.returncode:
        raise RuntimeError(f"{driver}: exit {proc.returncode}\n{proc.stderr}")
    answers = proc.stdout.splitlines()
    if len(answers) != len(cases):
        raise AssertionError(f"{driver}: got {len(answers)} replies, expected {len(cases)}")
    for case, line in zip(cases, answers, strict=True):
        expected = "-" if case.expected is None else case.expected.hex()
        if line.lower() != expected:
            raise AssertionError(f"{driver}: {case.name}\nTX {case.request.hex()}\n"
                                 f"expected {expected}\nreceived {line}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drivers", type=Path, nargs="+", help="offline test driver executable(s)")
    args = parser.parse_args()
    if FILL != frame(1, 1, ins(0x13, AXI, 32, 0xA5)) or FILLED != reply(1, 1):
        raise AssertionError("reference packing disagrees with ISA §7.1")
    suites = [controls(), batches(), recovery()]
    for driver in args.drivers:
        for suite in suites:
            check_driver(driver, suite)
        print(f"{driver.name}: {sum(map(len, suites))} ISA exchanges passed")


if __name__ == "__main__":
    main()
