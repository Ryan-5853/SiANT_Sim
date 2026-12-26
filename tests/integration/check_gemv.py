"""Independent six-batch oracle for the v0.1 W[2,3] @ X[3] experiment."""

import argparse
import binascii
from itertools import accumulate
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from check_lab import ROOT, load, run


def timings(hw):
    """Compute the dependency paths specified in ISA §7.2."""
    def ticks(amount, rate):
        return (amount * 1_000_000_000 + rate - 1) // rate

    def cpu(work=0):
        return ticks(hw["cost"]["dispatch_cycles"] + work, hw["mcu"]["clock_hz"])

    def uart(size):
        return ticks(size * hw["command"]["bits_per_byte"], hw["command"]["baud"])

    def bus(bus_name, size, turn=False):
        link = hw[bus_name]
        return (link["setup_ns"] + ticks(size, link["bandwidth_Bps"])
                + (link["turnaround_ns"] if turn else 0))

    control = 2 * bus("control", 52)
    # LOAD's dispatch overlaps the weight transfer. The next transfer waits for
    # both the command and the shared DMA. The final WAIT overlaps STORE.
    loads = cpu() + max(bus("data", 24), cpu()) + bus("data", 12) + cpu()
    gemv = cpu(max(6 * 3, 24 + 12 + 8))
    store = cpu() + max(bus("data", 8, turn=True), cpu())
    return list(accumulate([
        control + bus("ddr", 24),
        control + bus("ddr", 12),
        uart(148) + loads + gemv + uart(52),
        control,
        uart(84) + store + uart(52),
        control + bus("ddr", 8, turn=True),
    ]))


def record(op, *args, fmt=0):
    return struct.pack("<BB2x7I", op, fmt, *args, *([0] * (7 - len(args))))


def wire(endpoint, seq, body, kind=1):
    data = struct.pack("<2sBBBBHII", b"SA", 0, 1, kind, endpoint, len(body) // 32, 1, seq) + body
    return (data + struct.pack("<I", binascii.crc32(data))).hex()


W, X, D = 0x01000000, 0x01020000, 0x01028000
BATCHES = (
    (128, 1, record(0x80, 0, 1, 0x1000, 0, 24)),
    (128, 2, record(0x80, 1, 1, 0x1100, 0, 12)),
    (0, 1, record(0x14, W, 0, 1, 24, 1) + record(0x10, X, 1, 1, 12)
     + record(4, 1) + record(0x21, D, W, X, 2, 3, fmt=1)),
    (128, 3, record(0x81, 0, 2, 8)),
    (0, 2, record(0x15, D, 0, 2, 8, 2) + record(4, 2)),
    (128, 4, record(0x82, 0, 2, 0x1200, 0, 8)),
)


def check(actual, expected, context):
    for k, value in expected.items():
        if k not in actual or type(actual[k]) is not type(value) or actual[k] != value:
            raise AssertionError(f"{context}.{k} expected {value!r}, got {actual.get(k)!r}")


def verify(simulator, work):
    config = ROOT / "configs/experiments/p2-gemv.json"
    ex = load(config)
    hw = load(config.parent / ex["hardware"])
    (work / "base.json").write_text(json.dumps(hw), encoding="utf-8")
    ex.update(hardware="base.json")
    checkpoints = [3315, 6593, 678209, 681249, 1137308, 1140673]
    if timings(hw) != checkpoints:
        raise AssertionError("unexpected lab-1 timing constants")

    weights, x = ((1, 2, 3), (-1, 0, 4)), (2, -1, 3)
    y = [sum(a * b for a, b in zip(row, x, strict=True)) for row in weights]
    vector = struct.pack("<2f", *y).hex()
    for trial in ("full", "timing", "other-rates"):
        mode = "timing" if trial == "timing" else "full"
        if trial == "other-rates":
            hw["command"]["baud"] = 2_000_000
            hw["data"].update(bandwidth_Bps=48_000_000, turnaround_ns=730)
            hw["ddr"].update(bandwidth_Bps=240_000_000, turnaround_ns=150)
            hw["control"]["setup_ns"] = 1400
            hw["cost"]["dispatch_cycles"] = 63
            (work / "changed.json").write_text(json.dumps(hw), encoding="utf-8")
            ex.update(hardware="changed.json")
            checkpoints = timings(hw)
        source = work / f"{trial}.json"
        source.write_text(json.dumps(dict(ex, mode=mode, trace=True)), encoding="utf-8")
        result = run(simulator, source, work / trial)
        check(result, {
            "status": "OK", "mode": mode, "numeric_checked": mode == "full",
            "sim_time_ns": checkpoints[-1], "output_hex": vector if mode == "full" else None,
            "request_frames": 6, "response_frames": 6, "request_bytes": 440, "response_bytes": 312,
            "mcu_request_bytes": 232, "mcu_response_bytes": 104, "control_request_bytes": 208,
            "control_response_bytes": 208, "instructions": 10, "macs": 6,
            "data_read_bytes": 36, "data_write_bytes": 8, "ddr_read_bytes": 36, "ddr_write_bytes": 8,
        }, trial)
        start = 0
        for i, (actual, (ep, seq, body), end) in enumerate(
                zip(result["batches"], BATCHES, checkpoints, strict=True), 1):
            reply_body = struct.pack("<HHI24x", 0, 0xFFFF, len(body) // 32)
            check(actual, {
                "batch": i, "endpoint": ep, "epoch": 1, "seq": seq, "status": "OK",
                "request_hex": wire(ep, seq, body), "response_hex": wire(ep, seq, reply_body, 0x81),
                "start_ns": start, "end_ns": end,
            }, f"{trial} batch {i}")
            start = end
        plan = load(work / trial / "plan.json")
        if len(plan["batches"]) != 6 or not plan["allocations"]:
            raise AssertionError(f"{trial}: plan must list all six batches and allocations")
        print(f"{trial}: {checkpoints} ns, DDR={result['output_hex']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="siant gemv ") as tmp:
        verify(args.simulator.resolve(), Path(tmp))
