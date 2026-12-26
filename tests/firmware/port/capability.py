"""Observe successful records on the actual CPU fixture, then inject failures."""
from collections import Counter
import json
from pathlib import Path
import struct
import zlib

from arm_cluster import ArmCluster

BASE = Path("/fixtures")
BASIC = [*range(6), *range(0x10, 0x16)]
FORMATS = {
    0x20: (1, 2), 0x21: (1, 2), 0x22: (1, 2), 0x23: (1, 3),
    0x24: (1,), 0x25: (1,), 0x26: (1,), 0x27: (1,), 0x28: (1,),
    0x29: (1,), 0x2a: (2,), 0x2b: (2, 3), 0x2c: (1,), 0x2d: (1,), 0x2e: (4,)
}


class Coverage(ArmCluster):
    def __init__(self, *args):
        super().__init__(*args)
        self.observed = Counter()
        self.control = Counter()

    def frame(self, data):
        response = super().frame(data)
        if response[4] == 0x81:
            for at in range(16, len(data) - 4, 32):
                op, fmt, flags = data[at:at + 3]
                if data[5] < 128:
                    self.observed[op, fmt, flags] += 1
                else:
                    self.control[op] += 1
        return response

    def stats(self):
        cases = [dict(op=op, fmt=fmt, flags=flags, count=count)
                 for (op, fmt, flags), count in sorted(self.observed.items())]
        return dict(super().stats(), cases=cases, control_ops=sorted(self.control))


class BadInstruction(ArmCluster):
    op, fmt = 0x40, 0

    def frame(self, data):
        if data[5] == 0 and data[16] == 0x20:
            raw = bytearray(data)
            raw[16:18] = bytes([self.op, self.fmt])
            struct.pack_into("<I", raw, len(raw) - 4, zlib.crc32(raw[:-4]))
            data = bytes(raw)
        return super().frame(data)


class BadFormat(BadInstruction):
    op, fmt = 0x20, 4


class BadNumber(ArmCluster):
    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        if load and window == 0 and offset == 0:
            # Replace the first packed nibble by the forbidden I4 value -8.
            m.m.mem_write(local + 12 * 32, b"\xf8")


def verify(play):
    spec = json.loads((BASE / "port.json").read_text())
    sdk = spec["sdk"]
    result = play(Coverage, "vectors")
    assert result["ok"] and result["dma_commits"] == 4 and result["checkpoint_bytes"] == 1056, result
    assert result["load_bytes"] == 544 and result["flush_bytes"] == result["store_bytes"] == 1056
    assert result["checkpoints_sha256"] == "50aab897316026b132594b554b57643bd00588f61b32ae1c601eac09115c91d8"
    actual = {(c["op"], c["fmt"]) for c in result["cases"]}
    expected = {(op, 0) for op in BASIC} | {(op, fmt) for op, formats in FORMATS.items() for fmt in formats}
    assert actual == expected and len(actual) == 32
    assert result["control_ops"] == [2, 3, 128, 129, 130, 131]
    names = dict(zip(BASIC + sorted(FORMATS), sdk["ops"], strict=True))
    for case in result["cases"]:
        case["name"] = names[case["op"]]

    errors = []
    for pattern, code, index, detail in ((BadInstruction, 5, 0, 0x40), (BadFormat, 6, 0, 1), (BadNumber, 13, 8, 0)):
        failed = play(pattern, "vectors")
        assert not failed["ok"] and failed["flush_bytes"] == failed["store_bytes"] == 0, failed
        first = failed["first"]
        assert (first["code"], first["instruction"], first["detail"]) == (code, index, detail), first
        assert first["completed"] == index and first["seq"] == (3 if index else 2), first
        errors.append({k: first[k] for k in ("endpoint", "seq", "code", "instruction", "detail", "completed")})

    return dict(elf_sha256=spec["sha256"], sdk_sha256=sdk["archive_sha256"],
                isa=sdk["isa"], cpu_model=result["cpu_model"], profile="isolated_test_only",
                hardware_verified=False, deployable=False, physical_protocol=None,
                ops=sdk["ops"], op_count=len(names), arithmetic_pairs=len(actual) - len(BASIC),
                sdk_limits={k: sdk[k] for k in ("max_batch", "event_slots", "query_slots", "dma_channels", "line_bytes")},
                all_shapes_verified=False, cases=result["cases"],
                control_ops=result["control_ops"], negative=errors,
                checkpoint_bytes=result["checkpoint_bytes"], checkpoints_sha256=result["checkpoints_sha256"],
                replay_sha256=result["replay_sha256"], replies_sha256=result["replies_sha256"],
                transport_sha256=result["transport_sha256"])
