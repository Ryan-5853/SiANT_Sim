#!/usr/bin/env python3
"""Reconstruct a fixed synthetic v0.1 acquisition exercise before fitting.

Every label, command, response, interval and split is checked. No physical
capture format is defined here and no observations or cost overlay are emitted.
"""
import argparse
from collections import Counter, defaultdict
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from typing import NamedTuple
import zlib

from fit import (ceildiv, checked_open, digest, encoded, fields, integer, link,
                 predict, read_json, require, validate)

ROOT = Path(__file__).resolve().parents[2]
LAB = ROOT / "configs/hardware/lab-4.json"
EXAMPLE = ROOT / "configs/calibration/synthetic.json"
SOURCE = dict(source="synthetic", measured_hardware=False, fit_eligible=False)
TRAIN, HELD = (32, 256, 4096, 65536), (96, 4095, 4097, 32768)
DURATION = 10_000_000
COLUMNS = "time_ns type resource ready_ns start_ns end_ns instruction attempt cycles".split()
NO_INDEX, AXI, WORK = 65535, 0x01000000, 4096
NOP, WAIT, LOAD, STORE, FILL, LOAD_A, STORE_A = 0, 4, 16, 17, 19, 20, 21
PREFETCH, RESERVE, FLUSH = 128, 129, 130
NS = 1_000_000_000


def read(path):
    with checked_open(path, limit=2 << 20) as f:
        return f.read()


def header(hw):
    require(hw["id"] == "lab-4" and hw["isa_version"] == "0.1" and
            hw["cost"]["profile"] == "synthetic-v0.1" and hw["host"]["dispatch_ns"] == 0 and
            hw["data"]["channels_per_node"] == hw["control"]["servers"] == hw["ddr"]["servers"] == 1,
            "expected the synthetic lab-4 baseline")

    def lane(key):
        return [hw[key][name] for name in ("bandwidth_Bps", "setup_ns", "turnaround_ns")]
    return dict(SOURCE, kind="siant-link-trace-v1", clock="cluster_ns", timeout_ns=DURATION,
                clock_hz=hw["mcu"]["clock_hz"], baud=hw["command"]["baud"],
                bits_per_byte=hw["command"]["bits_per_byte"], dispatch_cycles=hw["cost"]["dispatch_cycles"],
                data=lane("data"), control=lane("control"), ddr=lane("ddr"), event_columns=COLUMNS)


def design():
    # Hold out lengths as a unit across direction, node count and mode.
    # Async twins at training sizes are diagnostics, never independent tests.
    for k in (1, 2, 4, 8, 16):
        yield 1, 0, k, "nop", "holdout" if k in (4, 16) else "train"
    for n in TRAIN:
        yield 1, n, 0, "sync", "train"
        yield 1, n, 0, "async", "comparison"
    for n in HELD:
        for nodes in (1, 2, 4):
            for mode in ("sync", "async"):
                yield nodes, n, 0, mode, "holdout"
    yield 1, 1024, 0, "retry", "diagnostic"


def plan(nodes, n, nops, mode):
    if nops:
        for _ in range(2):
            yield 0, [(NOP,)] * nops
        return
    for node in range(nodes):
        fabric = 128 + node
        for generation, direction in enumerate("RRWWR", 1):
            write = direction == "W"
            if write:
                yield fabric, [(RESERVE, node, generation, n)]
            else:
                yield fabric, [(PREFETCH, node, generation, 0, 0, n)]
            move = (STORE if write else LOAD, AXI, node, generation, n)
            fill = (FILL, AXI + 65536, WORK, 0xb5)
            if mode == "sync":
                yield node, [move, fill]
            else:
                yield node, [(STORE_A if write else LOAD_A, *move[1:], 1), fill, (WAIT, 1)]
            if write:
                yield fabric, [(FLUSH, node, generation, (node + 1) * 65536, 0, n)]


def frame(ep, seq, instructions, response=False):
    count = len(instructions)
    if response:
        body = struct.pack("<HHI24x", 0, NO_INDEX, count)
    else:
        body = b"".join(struct.pack("<B3x7I", *r, *([0] * (8 - len(r)))) for r in instructions)
    wire = struct.pack("<2sBBBBHII", b"SA", 0, 1, 129 if response else 1, ep,
                       1 if response else count, 1, seq) + body
    return wire + struct.pack("<I", zlib.crc32(wire))


class Slot(NamedTuple):
    ready: int
    start: int
    end: int

    @property
    def duration(self):
        return self.end - self.start


class Events:
    """Consume each expected event exactly once, including its second boundary."""
    def __init__(self, events):
        require(type(events) is list and 0 < len(events) <= 64, "event count")
        self.pending = {}
        last = 0
        for e in events:
            require(type(e) is list and len(e) == len(COLUMNS), "missing event columns")
            t, name, lane, ready, start, end, i, attempt, cycles = e
            require(type(name) is str and type(lane) is str and
                    all(type(v) is int and 0 <= v < 1 << 63
                        for v in (t, ready, start, end, i, attempt, cycles)), "event field types")
            key = name, i, attempt
            require(t >= last and ready <= start <= end and key not in self.pending,
                    f"duplicate or disordered event {key}")
            self.pending[key] = (Slot(ready, start, end), lane, t, cycles)
            last = t

    def take(self, name, lane, i=NO_INDEX, attempt=1, cycles=0, begin=False):
        key = name, i, attempt
        require(key in self.pending, f"missing {key}")
        slot, resource, t, cost = self.pending.pop(key)
        require(resource == lane and cost == cycles and t == (slot.start if begin else slot.end),
                f"wrong clock, resource or cycles for {key}")
        return slot

    def service(self, kind, lane, ready, i=NO_INDEX, attempt=1, cycles=0, terminal=None):
        slot = self.take(kind + "_start", lane, i, attempt, cycles, begin=True)
        tail = self.take(terminal or kind + "_end", lane, i, attempt, cycles)
        require(slot == tail and slot.ready == ready and slot.duration > 0, f"wrong {kind} boundaries")
        return slot


class Scene:
    """Each node runs a single dependent chain on one cluster clock."""
    def __init__(self, hw, split):
        self.hw, self.split = hw, split
        self.servers = defaultdict(list)
        self.count = Counter(wait_ns=0, fill_overlap_ns=0, wait_issue_overlap_ns=0, retry_idle_ns=0)
        self.wires = []

    def queue(self, lane, ep, slot, size, write):
        # One data port per node. Fabric queues all use the same two servers.
        self.servers[lane, ep if lane == "data" else None].append(
            (slot.ready, ep, slot, size, write))

    def execute(self, events, ep, records, ready):
        op, *args = records[0]
        if op == RESERVE:
            require(events.take("instruction_end", "fabric", 0) == Slot(ready, ready, ready),
                    "RESERVE must not consume DDR service")
            return ready
        if op in (PREFETCH, FLUSH):
            slot = events.service("transfer", "ddr", ready, 0)
            self.queue("ddr", ep, slot, args[-1], op == FLUSH)
            return slot.end
        dma = None
        for i, (op, *args) in enumerate(records):
            cycles = self.hw["dispatch_cycles"] + (WORK if op == FILL else 0)
            end = ready + ceildiv(cycles * NS, self.hw["clock_hz"])
            move = op in (LOAD, STORE, LOAD_A, STORE_A)
            stalled = op == WAIT and end < dma.end
            tag = "dispatch_end" if move else "wait_start" if stalled else "instruction_end"
            cpu = events.service("instruction", "cpu", ready, i, cycles=cycles, terminal=tag)
            require(cpu.start == ready and cpu.end == end, "CPU issue or service")
            self.count["cpu_ns"] += cpu.duration
            ready = end
            if move:
                dma = events.service("transfer", "data", ready, i)
                self.queue("data", ep, dma, args[3], op in (STORE, STORE_A))
                ready = dma.start if op in (LOAD_A, STORE_A) else dma.end
            elif dma:
                overlap = max(0, min(dma.end, end) - max(cpu.start, dma.start))
                key = "fill" if op == FILL else "wait_issue"
                self.count[key + "_ns"] += cpu.duration
                self.count[key + "_overlap_ns"] += overlap
                if stalled:
                    require(events.take("wait_end", "cpu", i) == Slot(end, end, dma.end),
                            "WAIT must charge only remaining service")
                    self.count["wait_ns"] += dma.end - end
                    ready = dma.end
        return ready

    def batch(self, tx, ep, seq, records, ready, retry):
        fields(tx, "request_hex response_hex ready_ns end_ns request_bytes response_bytes events".split())
        request, reply = frame(ep, seq, records), frame(ep, seq, records, True)
        attempts = 2 if retry else 1
        require(tx["request_hex"] == request.hex() and tx["response_hex"] == reply.hex(),
                "frame, route or payload mismatch")
        require(integer(tx["ready_ns"], 0) == ready and
                integer(tx["request_bytes"]) == len(request) * attempts and
                integer(tx["response_bytes"]) == len(reply) * attempts, "stop-and-wait or wire count")
        events = Events(tx["events"])
        control = ep >= 128
        for attempt in range(1, attempts + 1):
            lost = attempt < attempts
            req = events.service("request", "control" if control else "uart_tx", ready, attempt=attempt)
            # Cached replies rerun neither instructions nor transfers.
            start = self.execute(events, ep, records, req.end) if attempt == 1 else req.end
            rsp = events.service("response", "control" if control else "uart_rx", start,
                                 attempt=attempt, terminal="response_lost" if lost else None)
            if control:
                self.queue("control", ep, req, len(request), False)
                self.queue("control", ep, rsp, len(reply), True)
            else:
                for name, slot, size in (("tx", req, len(request)), ("rx", rsp, len(reply))):
                    bits = size * self.hw["bits_per_byte"]
                    require(slot.start == slot.ready and slot.duration == ceildiv(bits * NS, self.hw["baud"]),
                            f"UART {name} serialization")
                    self.wires.append((bits, slot.duration))
                    self.count["uart_" + name + "_ns"] += slot.duration
                    self.count["uart_" + name + "_bytes"] += size
                self.count["uart_attempts"] += 1
                self.count["uart_round_trip_ns"] += rsp.end - req.start
                self.count["uart_reply_gap_ns"] += rsp.start - req.end
            ready = rsp.end
            if lost:
                deadline = req.start + self.hw["timeout_ns"]
                require(ready < deadline and events.take("timeout", "host") ==
                        Slot(req.start, req.start, deadline), "loss or timeout boundary")
                self.count["retry_idle_ns"] += deadline - ready
                ready = deadline
        require(not events.pending and integer(tx["end_ns"]) == ready, "extra events or undrained reply")
        return ready

    def services(self, rows):
        for (lane, _), records in self.servers.items():
            last, previous = 0, None
            rate, setup, turn = self.hw[lane]
            # Per-node chains prevent tied work on one endpoint. The global
            # server resolves tied demand by endpoint, not by file order.
            for ready, ep, slot, size, write in sorted(records):
                require(slot.start == max(ready, last), f"missing queue or overlap on {lane}, ep={ep}")
                change = int(previous is not None and previous != write)
                require(slot.duration == setup + turn * change + ceildiv(size * NS, rate),
                        f"service duration or direction on {lane}, ep={ep}")
                if lane != "control":
                    direction = "write" if write else "read"
                    rows[lane, direction].append(dict(group=lane, split=self.split,
                                                      cold=previous is None, bytes=size,
                                                      change=change, observed=slot.duration))
                last, previous = slot.end, write
                self.count[lane + "_ns"] += slot.duration
                self.count[lane + "_queue_ns"] += slot.start - ready
                self.count[lane + "_bytes"] += size
                self.count[lane + "_turns"] += change
                self.count[lane + "_services"] += 1

    def audit(self, doc, spec, rows):
        nodes, n, nops, mode, split = spec
        doc = doc.copy()
        batches, elapsed = doc.pop("batches", None), doc.pop("elapsed_ns", None)
        expected = dict(SOURCE, nodes=nodes, bytes=n, nops=nops, mode=mode, split=split)
        require(encoded(doc) == encoded(expected), "untrusted origin, split or scene")
        instructions = list(plan(nodes, n, nops, mode))
        require(type(batches) is list and len(batches) == len(instructions), "incomplete plan")
        last, seq = Counter(), Counter()
        for j, ((ep, records), tx) in enumerate(zip(instructions, batches), 1):
            seq[ep] += 1
            node = ep % 128
            try:
                last[node] = self.batch(tx, ep, seq[ep], records, last[node], mode == "retry" and j == 2)
            except ValueError as exc:
                raise ValueError(f"batch {j}: {exc}") from exc
        self.services(rows)
        c = self.count
        if nops:
            # Only these pairs have no intervening Fabric or other work.
            c["between_nops_ns"] = batches[1]["events"][0][0] - batches[0]["end_ns"]
            require(c["between_nops_ns"] == 0, "unexpected NOP request gap")
        require(c["uart_round_trip_ns"] == c["uart_tx_ns"] + c["uart_rx_ns"] + c["uart_reply_gap_ns"],
                "hidden UART or processing interval")
        # Sum node-local response chains. WAIT residual is already in DMA.
        hidden = c["fill_overlap_ns"] + c["wait_issue_overlap_ns"]
        charged = sum(c[k + "_ns"] for k in ("uart_tx", "uart_rx", "cpu", "retry_idle", "control",
                                             "control_queue", "data", "data_queue", "ddr", "ddr_queue"))
        require(sum(last.values()) == charged - hidden and max(last.values()) == integer(elapsed),
                "node time or global drain mismatch")
        require(hidden + c["wait_ns"] == (c["data_ns"] if mode in ("async", "retry") else 0),
                "hidden or double-counted asynchronous service")
        return dict(expected, elapsed_ns=elapsed, batches=len(batches), **c)


def compatible_rates(train):
    """Exact ambiguity from integer ns, without the configured rate or holdout.

    For two sizes with equal direction history, subtracting their ceil
    durations gives d-1 < (B2-B1)*1e9/rate < d+1. The extreme pair bounds
    this fixture's search to a few thousand candidates. For each rate the two
    intercepts are either unique or inconsistent.
    """
    same = sorted((r["bytes"], r["observed"]) for r in train if not r["change"])
    units = (same[-1][0] - same[0][0]) * NS
    diff = same[-1][1] - same[0][1]
    require(diff > 1, "insufficient same-direction span")
    low, high = units // (diff + 1) + 1, (units - 1) // (diff - 1)
    require(0 < low <= high < 1 << 32 and high - low < 10_000, "unexpected slope domain")
    ranges, count = [], 0
    for rate in range(low, high + 1):
        offsets = [set(), set()]
        for r in train:
            offsets[r["change"]].add(r["observed"] - ceildiv(r["bytes"] * NS, rate))
        if len(offsets[0]) == len(offsets[1]) == 1:
            base, reverse = min(offsets[0]), min(offsets[1])
            if 0 <= base <= reverse:
                count += 1
                turn = reverse - base
                if (ranges and ranges[-1]["max_Bps"] == rate-1 and ranges[-1]["setup_ns"] == base
                        and ranges[-1]["turnaround_ns"] == turn):
                    ranges[-1]["max_Bps"] = rate
                else:
                    ranges.append(dict(min_Bps=rate, max_Bps=rate, setup_ns=base, turnaround_ns=turn))
    require(ranges, "no exact integer service profile")
    return dict(count=count, ranges=ranges)


def slopes(rows, hw):
    result = {}
    for lane in ("data", "ddr"):
        for direction in ("read", "write"):
            group = rows[lane, direction]
            train = [r for r in group if r["split"] == "train" and not r["cold"]]
            held = [r for r in group if r["split"] == "holdout"]
            require(Counter((r["bytes"], r["change"]) for r in train) ==
                    Counter((n, c) for n in TRAIN for c in (0, 1)) and
                    set(r["bytes"] for r in held) == set(HELD) and not set(TRAIN).intersection(HELD),
                    "confounded direction, missing size or overlapping holdout")
            fitted = link(train)
            require([fitted[k] for k in ("bandwidth_Bps", "setup_ns", "turnaround_ns")] == hw[lane],
                    "synthetic slope recovery")

            def max_error(points):
                return max(abs(predict(r, {}, {lane: fitted}) - r["observed"]) for r in points)

            train_error, holdout_error = max_error(train), max_error(held)
            require(train_error == holdout_error == 0, "synthetic service prediction")
            result[lane + "_" + direction] = dict(fitted, train=len(train), holdout=len(held),
                                                   train_compatible=compatible_rates(train),
                                                   train_max_abs_ns=train_error,
                                                   holdout_max_abs_ns=holdout_error)
    return result


def counterexamples(raw):
    """Existing synthetic observations lose queue origin after aggregation."""
    doc = read_json(raw)
    require(doc["source"] == "synthetic" and doc["measured_hardware"] is False,
            "counterexamples require the synthetic fixture")
    samples = validate(doc)["data"]
    output = {}
    for name, fixed, slope in (("original", 0, 0), ("plus_5000_ns", 5000, 0), ("plus_4_ns_per_B", 0, 4)):
        groups = {split: [dict(r, observed=r["observed"] + fixed + slope * r["bytes"]) for r in rs]
                  for split, rs in samples.items()}
        fitted = link(groups["train"])
        errors = {split + "_max_abs_ns": max(abs(predict(r, {}, {"data": fitted}) - r["observed"])
                                             for r in rs) for split, rs in groups.items()}
        output[name] = dict(fitted, **errors)
    return output


def audit(raw):
    lab, example = read(LAB), read(EXAMPLE)
    hw = header(read_json(lab))
    specs = list(design())
    lines = raw.splitlines()
    require(len(lines) == len(specs) + 1 and encoded(read_json(lines[0])) == encoded(hw),
            "incomplete sweep, clock, provenance or event schema")
    rows, scenes = defaultdict(list), []
    wires, control_sizes = [], set()
    for spec, line in zip(specs, lines[1:]):
        scene = Scene(hw, spec[-1])
        try:
            item = scene.audit(read_json(line), spec, rows)
        except ValueError as exc:
            raise ValueError(f"scene {spec}: {exc}") from exc
        scenes.append(item)
        control_sizes.update(s[3] for s in scene.servers["control", None])
        if item["mode"] == "nop" and item["split"] == "train":
            wires.extend(scene.wires)
    # ceil(bits*1e9/baud) = ns identifies an interval, not an exact clock.
    low = max(ceildiv(bits * NS, ns) for bits, ns in wires)
    high = min((bits * NS - 1) // (ns - 1) for bits, ns in wires)
    require(low <= hw["baud"] <= high, "inconsistent UART samples")
    require(control_sizes == {52}, "unexpected Fabric control frame size")
    return dict(SOURCE, kind="siant-link-audit-v1", trace_sha256=digest(raw),
                lab_sha256=digest(lab), fixture_sha256=digest(example),
                train_bytes=TRAIN, holdout_bytes=HELD, links=slopes(rows, hw),
                nop_train_baud_interval=[low, high], configured_baud=hw["baud"],
                control=dict(frame_bytes=sorted(control_sizes), slope_identifiable=False),
                unobserved=["physical_first_byte", "interrupt_and_cache", "cpu_dma_start_and_completion",
                            "physical_clock_alignment", "physical_error_rate"],
                contamination_examples=counterexamples(example), scenes=scenes)


def publish(engine, output):
    require(not os.path.lexists(output), "choose a new output directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as name:
        stage = Path(name) / "synthetic"
        stage.mkdir()
        trace = stage / "trace.jsonl"
        with trace.open("xb") as f:
            subprocess.run([engine.resolve(strict=True)], stdout=f, timeout=60, check=True)
        report = encoded(audit(read(trace)))
        (stage / "audit.json").write_bytes(report)
        stage.rename(output)
    return digest(report)


def verify(folder, sha256):
    report = read(folder / "audit.json")
    require(digest(report) == sha256, "audit SHA-256 mismatch")
    require(report == encoded(audit(read(folder / "trace.jsonl"))), "inconsistent replay")
    return sha256


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--engine", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--check", type=Path)
    p.add_argument("--sha256")
    args = p.parse_args()
    if args.engine and args.output and args.check is None and args.sha256 is None:
        result = publish(args.engine, args.output)
    elif args.check and args.sha256 and args.engine is None and args.output is None:
        result = verify(args.check, args.sha256)
    else:
        p.error("supply --engine and --output, or --check and a trusted --sha256")
    print("synthetic link audit", result)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, subprocess.SubprocessError) as exc:
        print(f"link audit: {exc}", file=sys.stderr)
        sys.exit(2)
