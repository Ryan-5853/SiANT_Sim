#!/usr/bin/env python3
"""Audit an offline, single-epoch capture of successful v0.1 MCU exchanges.

Absolute markers must share one monotonic timebase. An optional device
counter supplies a duration bound only. This program never produces costs.
"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import date
import hashlib
import json
from pathlib import Path
import stat
import struct
import sys
import zlib

NS, MOD, MAX = 10**9, 2**32, 2**64-1
LIMIT = 16 << 20
HEADER = struct.Struct("<5sBHII")
ACK = struct.Struct("<HHI24x")
PROVENANCE = ("synthetic", "unverified_capture")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def fields(obj, spec):
    check(type(obj) is dict and set(obj) == set(spec.split()), "expected fields "+spec)
    return obj


def integer(value, low=0, high=MAX):
    check(type(value) is int and low <= value <= high, "integer out of range")
    return value


def tag(value):
    check(type(value) is str and 0 < len(value) <= 128 and value.strip() == value
          and value.isprintable(), "missing or invalid label")
    return value


def array(seq, n):
    check(type(seq) is list and len(seq) == n, "invalid tuple length")
    return seq


def read(path, limit=LIMIT):
    check(stat.S_ISREG(path.lstat().st_mode), "expected a regular file")
    with path.open("rb") as f:
        data = f.read(limit+1)
    check(len(data) <= limit, "file exceeds size limit")
    return data


def unique(items):
    check(len(dict(items)) == len(items), "duplicate key")
    return dict(items)


def encode(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)+"\n").encode()


def decode(raw):
    check(type(raw) is bytes and len(raw) <= LIMIT, "capture size")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


def crc(data):
    return data+struct.pack("<I", zlib.crc32(data))


def line_ns(size, baud):
    return (10*NS*size+baud-1)//baud


def pair(wire):
    def parse(text):
        check(type(text) is str and 104 <= len(text) <= 1064, "wire size")
        data = bytes.fromhex(text)
        check(len(data)*2 == len(text) and data == crc(data[:-4]), "wire size or CRC")
        return data
    req = parse(wire["request_hex"])
    magic, ep, n, epoch, seq = HEADER.unpack_from(req)
    check(magic == b"SA\0\1\1" and 0 <= ep < 32 and 1 <= n <= 16 and
          len(req) == 20+32*n and epoch and 0 < seq < MOD-1, "MCU work frame")
    # Check framing and instruction headers, not operand or memory semantics.
    compute = (
        ((1, 2), 1), ((1, 2), 1), ((1, 2), 1), ((1, 3), 0), ((1,), 0),
        ((1,), 0), ((1,), 0), ((1,), 0), ((1,), 0), ((1,), 4), ((2,), 2),
        ((2, 3), 0), ((1,), 8), ((1,), 0), ((4,), 0))

    for offset in range(16, len(req)-4, 32):
        op, fmt, flags, reserved = req[offset:offset+4]
        if 32 <= op <= 46:
            formats, allowed = compute[op-32]
        else:
            check(op in (0, 4, 5) or 16 <= op <= 21, "unsupported opcode")
            formats, allowed = (0,), 0
        check(fmt in formats and not (reserved or flags & ~allowed) and
              (op or not any(req[offset:offset+32])), "unsupported work record")
    result = HEADER.pack(b"SA\0\1\x81", ep, 1, epoch, seq)+ACK.pack(0, 65535, n)
    check(parse(wire["response_hex"]) == crc(result), "wrong reply or completion count")
    return ep, epoch, seq, n


def device_span(node, body, dwt, error):
    if dwt is None:
        return None
    fields(dwt, "counter start stop")
    check(dwt["counter"] == node["counter"], "wrong endpoint clock")
    start, stop = [integer(dwt[k], 0, MOD-1) for k in ("start", "stop")]
    cycles = (stop-start) % MOD
    # CYCCNT endpoints are inside the processing window. The outer clock
    # supplies a conservative guard, never an offset to add to a DWT value.
    # Unknown counter phase can contribute a fractional tick. Even the
    # rounded-up count must be less than one complete counter revolution.
    limit = ((body+2*error)*node["max_hz"]+NS-1)//NS
    check(0 < cycles <= limit < MOD, "ambiguous, stalled or impossible DWT interval")
    return cycles


def activity(host, ack, services):
    result = []
    cursor = ack
    spans = host["ack_activity"]
    check(type(spans) is list, "ACK activity array")
    for item in spans:
        kind, start, stop = array(item, 3)
        check(kind in ("local", "shared", "queue", "blocked"), "unknown ACK activity")
        check(cursor <= integer(start) < integer(stop) <= host["published_ns"],
              "overlap or out-of-range ACK activity")
        if kind == "shared":
            services.append((start, stop))
        result.append((start, stop, kind))
        cursor = stop
    return result


def backpressure(spans, earliest, tx):
    check(type(spans) is list, "backpressure array")
    for span in spans:
        begin, end = map(integer, array(span, 2))
        check(earliest <= begin < end <= tx, "overlap or out-of-range backpressure")
        earliest = end


def partition(prev, host, other, tx, error):
    """Measure disjoint slices; overlapping gates are retained together."""
    a, verified, p = prev["ack"], prev["verified"], prev["published"]
    q, start, finish = host["dispatch_ns"]
    release, blocked = host["port_ready_ns"], host["backpressure_ns"]
    ready = max(release, finish)
    stable = max(ready, blocked[-1][1] if blocked else 0)
    edges = {a, p, other, release, q, start, finish, tx}
    pressure = iter(blocked)
    hold = next(pressure, None)
    for left, right in blocked:
        edges.update((left, right))
    spans = iter(prev["spans"])
    marker = next(spans, None)
    for left, right, _ in prev["spans"]:
        edges.update((left, right))
    ticks = sorted(t for t in edges if a <= t <= tx)
    parts = Counter()
    local = unseen = 0
    first = tx
    for t, end in zip(ticks, ticks[1:]):
        while marker and marker[1] <= t:
            marker = next(spans, None)
        active = []
        if t < p:
            kind = marker[2] if marker and marker[0] <= t else "unknown"
            active.append("ack."+kind)
            if kind == "local":
                local += end-t
            if kind == "unknown":
                unseen += end-t
        for gate, name in ((other, "other"), (release, "rearm")):
            if t < gate:
                active.append(name)
        while hold and hold[1] <= t:
            hold = next(pressure, None)
        if hold and hold[0] <= t:
            active.append("backpressure")
        if max(p, other) <= t < q:
            active.append("admission_unknown")
        if q <= t < start:
            active.append("host_queue")
        if start <= t < finish:
            active.append("host_dispatch")
        if not active:
            first = min(first, t)
        parts["+".join(active) or "ready_idle"] += end-t
    only = parts["ack.local"]
    # Equal timestamps can conceal a sub-resolution interval.
    classified = not unseen and (p > a or not error)
    # Moving each boundary by at most error changes the exposed measure by
    # at most their total displacement. Parent and rearm form one max gate.
    tags = sum(kind == "local" for _, _, kind in prev["spans"])
    uncertainty = (2*tags+1+2*len(blocked))*error
    bounds = [max(0, only-uncertainty), min(only+uncertainty, p-a+2*error, local+2*tags*error)]
    idle = tx-ready-sum(max(0, end-max(begin, ready)) for begin, end in blocked)
    check(sum(parts.values()) == tx-a and parts["ready_idle"] == idle, "unbalanced timeline")
    return dict(gap_ns=tx-a, publication_ns=p-a, receipt_to_validation_ns=verified-a,
                validation_to_publication_ns=p-verified, all_ack_classified=classified,
                tagged_local_ns=local, local_only_ns=only, local_overlap_ns=local-only,
                local_only_bounds_ns=bounds if classified else None,
                unknown_ack_ns=unseen, host_queue_ns=start-q, ready_idle_ns=idle,
                first_eligible_ns=first, stable_eligible_ns=stable,
                gap_bounds_ns=[max(0, tx-a-2*error), tx-a+2*error],
                publication_bounds_ns=[max(0, p-a-2*error), p-a+2*error], partition_ns=dict(parts))


def shared_queue_coverage(services, queues):
    services.sort()
    starts, prefix = [], [0]
    last = 0
    for a, b in services:
        check(last <= a, "shared Host collision")
        last = b
        starts.append(a)
        prefix.append(prefix[-1]+b-a)

    def busy(t):
        i = bisect_right(starts, t)-1
        return prefix[i]+min(t, services[i][1])-starts[i] if i >= 0 else 0

    for a, b, edge in queues:
        occupied = busy(b)-busy(a)
        edge["host_queue_busy_ns"] = occupied
        edge["host_queue_unattributed_ns"] = b-a-occupied


def summarize(groups):
    out = []
    for (ep, old, new), rows in sorted(groups.items()):
        n = len(rows)
        entry = dict(endpoint=ep, before_count=old, after_count=new, samples=n,
                     unclassified_samples=sum(not r["all_ack_classified"] for r in rows))
        for k in ("gap_ns", "publication_ns", "tagged_local_ns", "local_only_ns",
                  "local_overlap_ns", "unknown_ack_ns", "host_queue_ns", "host_queue_busy_ns",
                  "host_queue_unattributed_ns", "ready_idle_ns"):
            restrict = k in ("tagged_local_ns", "local_only_ns", "local_overlap_ns")
            x = sorted(r[k] for r in rows if not restrict or r["all_ack_classified"])
            m = len(x)
            entry[k] = dict(samples=m, median_twice=x[(m-1)//2]+x[m//2],
                            p95=x[(95*m+99)//100-1]) if x else None
        out.append(entry)
    return out


def audit(raw):
    doc = fields(decode(raw), "schema run source role conditions nodes rows")
    check(doc["schema"] == "siant-ack-samples-1" and doc["source"] in PROVENANCE and
          doc["role"] in ("characterization", "holdout"), "unexpected source, role or schema")
    tag(doc["run"])
    c = fields(doc["conditions"], "board silicon firmware build date cache interrupts baud "
               "max_baud clock error_ns discard_per_endpoint")
    for key in "board silicon firmware build date cache interrupts clock".split():
        tag(c[key])
    check(date.fromisoformat(tag(c["date"])).isoformat() == c["date"], "invalid date")
    integer(c["baud"], 1, MOD-1)
    integer(c["max_baud"], c["baud"], MOD-1)
    error = integer(c["error_ns"])
    skip = integer(c["discard_per_endpoint"])
    check(type(doc["nodes"]) is list and 1 <= len(doc["nodes"]) <= 32, "node list")
    nodes, expected, clocks = {}, {}, {c["clock"]}
    for node in doc["nodes"]:
        fields(node, "endpoint first_seq last_seq counter max_hz")
        ep = integer(node["endpoint"], 0, 31)
        check(ep not in nodes and tag(node["counter"]) not in clocks, "duplicate endpoint or clock")
        clocks.add(node["counter"])
        integer(node["max_hz"], 1, MOD-1)
        expected[ep] = integer(node["first_seq"], 1, MOD-2)
        integer(node["last_seq"], expected[ep]+1, MOD-2)
        check(node["last_seq"]-expected[ep] > skip, "warmup consumes every transition")
        nodes[ep] = node
    rows = doc["rows"]
    required = sum(n["last_seq"]-n["first_seq"]+1 for n in nodes.values())
    check(type(rows) is list and len(rows) == required, "incomplete capture")
    previous, published, services, queues = {}, {}, [], []
    results, groups = [], defaultdict(list)
    common_epoch, last_start = None, 0
    for row in rows:
        fields(row, "source role run attempts wire host device")
        check(all(row[k] == doc[k] for k in ("run", "source", "role")), "mixed provenance")
        integer(row["attempts"], 1, 1)
        w = fields(row["wire"], "clock request_hex response_hex tx_ns rx_ns")
        ep, epoch, seq, count = pair(w)
        check(ep in nodes and common_epoch in (None, epoch) and expected[ep] == seq and
              seq <= nodes[ep]["last_seq"], "wrong endpoint, epoch or sequence")
        common_epoch, expected[ep] = epoch, seq+1
        h = fields(row["host"], "clock verified_ns published_ns ack_activity parents "
                   "external_ready_ns port_ready_ns backpressure_ns dispatch_ns")
        check(w["clock"] == h["clock"] == c["clock"], "unaligned timestamps")
        tx, tx_end, rx, ack = [integer(t) for k in ("tx_ns", "rx_ns") for t in array(w[k], 2)]
        verified, pub = integer(h["verified_ns"]), integer(h["published_ns"])
        check(last_start <= tx < tx_end <= rx < ack <= verified <= pub, "wire or publication order")
        size = 20+count*32
        check(tx_end-tx+2*error >= line_ns(size, c["max_baud"]) and
              ack-rx+2*error >= line_ns(52, c["max_baud"]), "impossible 8N1 wire interval")
        last_start = tx
        cycles = device_span(nodes[ep], rx-tx_end, row["device"], error)
        spans = activity(h, ack, services)
        other = integer(h["external_ready_ns"])
        check(type(h["parents"]) is list, "invalid parent list")
        seen = set()
        for parent in h["parents"]:
            k = tuple(integer(t) for t in array(parent, 2))
            check(k not in seen and k in published and k[0] != ep, "invalid cross-route parent")
            seen.add(k)
            other = max(other, published[k])
        q, start, end = map(integer, array(h["dispatch_ns"], 3))
        prior = previous.get(ep)
        ready = max(prior["published"] if prior else 0, other)
        check(ready <= q <= start <= end <= tx, "dispatch before publication or bad queue")
        check(integer(h["port_ready_ns"]) <= tx, "request before port ready")
        backpressure(h["backpressure_ns"], prior["ack"] if prior else 0, tx)
        if start < end:
            services.append((start, end))
        out = dict(endpoint=ep, seq=seq, records=count, nominal_tx_ns=line_ns(size, c["baud"]),
                   nominal_rx_ns=line_ns(52, c["baud"]), tx_ns=tx_end-tx, body_ns=rx-tx_end,
                   rx_ns=ack-rx, round_trip_ns=ack-tx, device_cycles=cycles,
                   publication_ns=pub-ack, validation_ns=verified-ack)
        if prior:
            edge = partition(prior, h, other, tx, error)
            queues.append((q, start, edge))
            out["after_previous"] = edge
            out["discarded"] = seq-nodes[ep]["first_seq"] <= skip
            if not out["discarded"]:
                groups[ep, prior["count"], count].append(edge)
        previous[ep] = dict(ack=ack, verified=verified, published=pub, spans=spans, count=count)
        published[ep, seq] = pub
        results.append(out)
    shared_queue_coverage(services, queues)
    return dict(schema="siant-ack-audit-1", source=doc["source"], role=doc["role"],
                run=doc["run"], capture_sha256=hashlib.sha256(raw).hexdigest(), epoch=common_epoch,
                fit_eligible=False, hardware_verified=False, conditions=c, nodes=doc["nodes"],
                transitions=len(queues), discarded=sum(r.get("discarded", False) for r in results),
                groups=summarize(groups), rows=results)


def fixture():
    """Same wire and publication gaps, different exposure to other gates."""
    labels = dict(run="two-ports", source="synthetic", role="characterization")
    conditions = dict(board="example", silicon="example", firmware="example", build="fixture",
                      date="2026-01-01", cache="warm", interrupts="test", baud=3_000_000,
                      max_baud=3_000_000, clock="analyzer", error_ns=0, discard_per_endpoint=0)
    nodes = [dict(endpoint=e, first_seq=1, last_seq=2, counter=f"DWT{e}", max_hz=520_000_000)
             for e in (0, 1)]
    rows = []
    for seq in (1, 2):
        for ep in (0, 1):
            tx = 10_000+30_000*ep+446_768*(seq-1)
            ack = tx+346_768
            request = HEADER.pack(b"SA\0\1\1", ep, 1, 7, seq)+bytes(32)
            reply = HEADER.pack(b"SA\0\1\x81", ep, 1, 7, seq)+ACK.pack(0, 65535, 1)
            wire = dict(clock="analyzer", request_hex=crc(request).hex(),
                        response_hex=crc(reply).hex(), tx_ns=[tx, tx+173_334],
                        rx_ns=[tx+173_434, ack])
            host = dict(clock="analyzer", verified_ns=ack+10_000, published_ns=ack+60_000,
                        ack_activity=[["local", ack, ack+60_000]], parents=[],
                        external_ready_ns=0, port_ready_ns=0, backpressure_ns=[],
                        dispatch_ns=[tx-10_000, tx-10_000, tx])
            if seq == 2 and ep == 0:
                host["dispatch_ns"] = [tx-40_000, tx-40_000, tx]
            if seq == 2 and ep == 1:
                host.update(parents=[[0, 1]], port_ready_ns=tx-50_000,
                            backpressure_ns=[[tx-100_000, tx-30_000]],
                            dispatch_ns=[tx-40_000, tx-30_000, tx-10_000])
            start = (446_768*(seq-1)*52//100-20) % MOD
            device = dict(counter=f"DWT{ep}", start=start, stop=(start+52) % MOD)
            rows.append(dict(labels, attempts=1, wire=wire, host=host, device=device))
    return dict(labels, schema="siant-ack-samples-1", conditions=conditions, nodes=nodes, rows=rows)


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--input", type=Path, help="offline capture JSON, at most 16 MiB")
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--example", type=Path, help="write a fresh synthetic fixture")
    action.add_argument("--output", type=Path, help="write a fresh audit JSON")
    action.add_argument("--check", type=Path, help="recompute and compare the exact audit bytes")
    args = p.parse_args()
    if (args.input is None) != (args.example is not None):
        p.error("--input is required except with --example")
    try:
        out = encode(fixture()) if args.example else encode(audit(read(args.input)))
        check(len(out) <= 4*LIMIT, "report too large")
        if args.check:
            check(read(args.check, 4*LIMIT) == out, "audit bytes differ")
        else:
            with (args.example or args.output).open("xb") as f:
                f.write(out)
        print(hashlib.sha256(out).hexdigest())
    except (OSError, ValueError, RecursionError) as exc:
        print(f"ack_samples: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
