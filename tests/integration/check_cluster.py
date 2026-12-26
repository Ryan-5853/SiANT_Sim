"""Black-box checks for the static W8A8 plan specified by SIMULATION §3."""

import argparse
from heapq import heappop, heappush
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from check_gemv import check, record, wire
from check_lab import ROOT, load, run


def baseline_frames(node):
    """Fixed addresses and batch sequences of the four-node double buffer."""
    a, b, x, scale, activation, y = (0x01000000, 0x01010000, 0x01020000,
                                      0x01021000, 0x01022000, 0x01028000)
    d = 0x02000000
    start = 2 * node
    control, mcu = [], []
    for addr, offset, gen, source, length in (
        (x, 0, 1, 0x01000000, 4096),
        (scale, 1, 1, 0x01001000 + 4096 * node, 4096),
        (activation, 0, 2, 0x01005000, 4),
    ):
        control.append(record(0x80, start + offset, gen, source, 0, length))
        mcu.append(record(0x10, addr, start + offset, gen, length))
    mcu.append(record(0x10, a, start, 3, 65536))
    for tile in range(64):
        odd = tile % 2
        gen = 3 + tile // 2 - odd
        weight = (64 * node + tile) * 65536
        control.append(record(0x80, start + odd, gen, weight, 0, 65536))
        gemv = record(0x21, d + tile * 64, (a, b)[odd], x, 16, 4096, fmt=2)
        if tile < 63:
            load_next = record(0x14, (b, a)[odd], start + 1 - odd, 2 + tile // 2 + 2 * odd, 65536, 1)
            mcu.append(load_next + gemv + record(4, 1))
        else:
            decode = record(0x2B, y, d, scale, 1, 1024, activation, fmt=3)
            mcu.append(gemv + decode + record(0x11, y, start, 35, 4096))
    control.append(record(0x81, start, 35, 4096))
    control.append(record(0x82, start, 35, 0x01006000 + 4096 * node, 0, 4096))
    for ep, frames in ((node, mcu), (128 + node, control)):
        for seq, body in enumerate(frames, 1):
            reply = struct.pack("<HHI24x", 0, 0xFFFF, len(body) // 32)
            yield (ep, seq), (wire(ep, seq, body), wire(ep, seq, reply, 0x81))


def waves(node):
    """The two queues advance independently only inside each listed fork."""
    control = node + 128
    for seq in range(1, 4):
        yield [(control, seq)]
        yield [(node, seq)]
    yield [(control, 4)]
    for seq in range(4, 68):
        yield [(node, seq), (control, seq + 1)]
    yield [(node, 68)]
    yield [(control, 69)]


def time_model(hw):
    """Collapse all node-local operations analytically. Only two FIFOs are shared."""
    def ns(units, rate):
        return (units * 10**9 + rate - 1) // rate

    def channel(name, size, turn=False):
        lane = hw[name]
        return (lane["setup_ns"] + ns(size, lane["bandwidth_Bps"])
                + (lane["turnaround_ns"] if turn else 0))

    def cpu(cycles=0):
        return ns(cycles + hw["cost"]["dispatch_cycles"], hw["mcu"]["clock_hz"])

    def uart(length):
        return ns(length * hw["command"]["bits_per_byte"], hw["command"]["baud"])

    def mcu_duration(seq):
        if seq <= 4:
            length = (4096, 4096, 4, 65536)[seq - 1]
            return 2 * uart(52) + cpu() + channel("data", length)
        dot = cpu(2 * 16 * 4096)
        if seq <= 67:
            # LOAD_ASYNC dispatch precedes GEMV and WAIT. Both overlap DMA.
            work = cpu() + max(channel("data", 65536), dot + cpu())
        else:
            # D in DTCM, S, U and Y in AXI. The output STORE changes direction.
            decode = cpu(max(4 * 1024, 1024 + 4096 + 4 + 4096))
            work = dot + decode + cpu() + channel("data", 4096, True)
        return uart(116) + work + uart(52)

    pending, intervals = [], {}
    streams = [waves(i) for i in range(4)]
    outstanding = [0] * 4
    available, busy, waiting, last = ({} for _ in range(4))

    def issue(node, ready):
        group = next(streams[node], [])
        outstanding[node] = len(group)
        for ep, seq in group:
            intervals[ep, seq] = {"ready_ns": ready}
            heappush(pending, (ready, ep, seq, "tx"))

    def reserve(name, ready, length, direction):
        start = max(ready, available.get(name, 0))
        duration = channel(name, length, last.get(name, direction) != direction)
        busy[name] = busy.get(name, 0) + duration
        waiting[name] = waiting.get(name, 0) + start - ready
        last[name] = direction
        available[name] = start + duration
        return start, start + duration

    for i in range(4):
        issue(i, 0)
    while pending:
        ready, ep, seq, action = heappop(pending)
        entry = intervals[ep, seq]
        node = ep % 128
        if action == "done":
            entry["end_ns"] = ready
            outstanding[node] -= 1
            if not outstanding[node]:
                issue(node, ready)
        elif ep < 128:
            entry["start_ns"] = ready
            heappush(pending, (ready + mcu_duration(seq), ep, seq, "done"))
        elif action == "ddr":
            length = {1: 4096, 2: 4096, 3: 4, 69: 4096}.get(seq, 65536)
            _, finish = reserve("ddr", ready, length, "write" if seq == 69 else "read")
            heappush(pending, (finish, ep, seq, "rx"))
        else:
            start, finish = reserve("control", ready, 52, action)
            if action == "tx":
                entry["start_ns"] = start
            following = "done" if action == "rx" else ("rx" if seq == 68 else "ddr")
            heappush(pending, (finish, ep, seq, following))
    totals = {"sim_time_ns": max(t["end_ns"] for t in intervals.values())}
    for lane in ("control", "ddr"):
        totals[lane + "_busy_ns"] = busy[lane]
        totals[lane + "_wait_ns"] = waiting[lane]
    return totals, intervals


def verify_numeric(result, rows, nodes, mode):
    numeric = mode != "timing"
    check(result, {
        "mode": mode, "status": "OK", "numeric_checked": numeric,
        "numeric_valid": True if numeric else None, "node_count": nodes,
        "rows": rows, "macs": rows * 4096,
        "ddr_read_bytes": rows * (4096 + 4) + nodes * (4096 + 4),
        "data_read_bytes": rows * (4096 + 4) + nodes * (4096 + 4),
        "ddr_write_bytes": rows * 4, "data_write_bytes": rows * 4,
    }, "W8A8")
    # The pair of signed products repeats 2,048 times. All these exact F32
    # values can be checked as bytes, including the three extra tail rows.
    dot = [2048 * (3 * (row % 5 - 2) + 2) for row in range(rows)]
    values = [d * (1 + row % 7) / 16 for row, d in enumerate(dot)]
    if numeric:
        for key, expected in (("partial_i32", dot), ("output_f32", values)):
            for i, (actual, value) in enumerate(zip(result[key], expected, strict=True)):
                if isinstance(actual, bool) or actual != value:
                    raise AssertionError(f"{key}[{i}] is {actual!r}, expected {value}")
        if bytes.fromhex(result["output_hex"]) != struct.pack(f"<{rows}f", *values):
            raise AssertionError("committed DDR image differs from the independent row oracle")
    else:
        check(result, {"partial_i32": None, "output_f32": None, "output_hex": None}, "timing")
    for i, node in zip(range(nodes), result["nodes"], strict=True):
        start, end = rows * i // nodes, rows * (i + 1) // nodes
        check(node, {"node": i, "first_row": start, "rows": end - start,
                     "macs": (end - start) * 4096}, f"node {i}")


def verify_pipeline(result, hw):
    expected_times, timeline = time_model(hw)
    check(result, {
        **expected_times, "schedule": "pipeline", "tile_rows": 16,
        "gemv_calls": 256, "mcu_instructions": 784, "instructions": 1060,
        "mcu_request_frames": 272, "mcu_response_frames": 272, "command_bytes": 44672,
        "control_request_frames": 276, "control_response_frames": 276, "control_bytes": 28704,
        "request_frames": 548, "response_frames": 548,
    }, "pipeline")
    for node in result["nodes"]:
        check(node, {"peak_axi_bytes": 143392, "peak_dtcm_bytes": 4096,
                     "axi_high_water_bytes": 0x29000}, "node")
    frames = dict(pair for n in range(4) for pair in baseline_frames(n))
    for batch in result["batches"]:
        key = batch["endpoint"], batch["seq"]
        req, ack = frames.pop(key)
        check(batch, {"epoch": 1, "status": "OK", "request_hex": req, "response_hex": ack,
                      **timeline.pop(key)}, f"transaction {key}")
    if frames or timeline:
        raise AssertionError(f"missing transactions: {list(frames)[:4]}")
    if not 0 < result["overlap_ns"] <= result["dma_busy_ns"]:
        raise AssertionError("invalid compute/DMA overlap")


def verify_trace(path, total):
    events = load(path)["traceEvents"]
    labels = {(e["pid"], e["tid"]) for e in events
              if e["ph"] == "M" and e["name"] == "thread_name"}
    last = 0
    for event in events:
        if event["ph"] != "X":
            continue
        pair = event["pid"], event["tid"]
        if any(type(key) is not int for key in pair) or pair not in labels:
            raise AssertionError(f"missing trace track metadata for {pair}")
        args = event["args"]
        duration = args["end_ns"] - args["start_ns"]
        if (duration <= 0 or round(1000 * event["ts"]) != args["start_ns"]
                or round(1000 * event["dur"]) != duration):
            raise AssertionError(f"lost precision for trace interval {event['name']}")
        last = max(last, args["end_ns"])
    if last != total:
        raise AssertionError(f"trace ends at {last} ns instead of {total} ns")


def verify(simulator, work):
    base = ROOT / "configs/experiments/p3-w8a8.json"
    ex = load(base)
    hw = load(base.parent / ex["hardware"])
    # Load experiment paths relative to their new location, outside the source tree.
    (work / "lab.json").write_text(json.dumps(hw), encoding="utf-8")
    ex.update(hardware="lab.json")
    full = None
    for name, mode, rows, schedule in (
        ("pipeline", "full", 4096, "pipeline"),
        ("timing", "timing", 4096, "pipeline"),
        ("serial", "full", 4096, "serial"),
        ("tail", "full", 4099, "pipeline"),
        ("slow-ddr", "timing", 4096, "pipeline"),
    ):
        source = work / f"{name}.json"
        if name == "slow-ddr":
            # Make the DDR path limit progress, without changing the program.
            hw["ddr"].update(bandwidth_Bps=139_000_000, setup_ns=270, turnaround_ns=230)
            hw["data"]["bandwidth_Bps"] = 73_000_000
            hw["mcu"]["clock_hz"] = 432_000_000
            hw["cost"]["dispatch_cycles"] = 47
            (work / "lab.json").write_text(json.dumps(hw), encoding="utf-8")
        workload = dict(ex, rows=rows, mode=mode, schedule=schedule, trace=name == "pipeline",
                        replan=rows != 4096)
        source.write_text(json.dumps(workload), encoding="utf-8")
        result = run(simulator, source, work / name)
        verify_numeric(result, rows, 4, mode)
        if name in ("pipeline", "timing", "slow-ddr"):
            verify_pipeline(result, hw)
            if name == "pipeline":
                full = result
                if not (work / name / "events.jsonl").stat().st_size:
                    raise AssertionError("empty timeline")
                verify_trace(work / name / "trace.json", result["sim_time_ns"])
            elif name == "timing" and (
                    result["nodes"] != full["nodes"] or result["batches"] != full["batches"]):
                raise AssertionError("Timing changed the node metrics or transaction timeline")
        elif name == "serial":
            if any(node["overlap_ns"] for node in result["nodes"]):
                raise AssertionError("serial schedule overlaps compute with asynchronous DMA")
        print(f"{name}: {rows} rows, {result['macs']} MAC, {result['sim_time_ns']} ns")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="siant W8A8 ") as directory:
        verify(args.simulator.resolve(), Path(directory))
