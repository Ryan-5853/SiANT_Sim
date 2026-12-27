#!/usr/bin/env python3
"""Short offline controls, or verify the bounded Full archive and reconstruct latency changes."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

import packed


def check(ok, why):
    if not ok:
        raise ValueError(why)


def reject(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError("unexpected acceptance")


def framing():
    def frame(body):
        return body + struct.pack("<I", zlib.crc32(body))

    request = frame(struct.pack("<5sBHII32x", b"SA\0\1\1", 1, 1, 1, 1))
    reply = frame(struct.pack("<5sBHIIHHI24x", b"SA\0\1\x81", 1, 1, 1, 1, 0, 65535, 1))
    row = dict(mcu_frames=1, mcu_records=1, uart_bytes=104, record_peak=1, waits=0, frames=1)
    seq = {1: 1}
    packed.wire(request, reply, seq, row)
    bad_count = frame(reply[:20] + struct.pack("<I", 2) + reply[24:-4])
    reject(lambda: packed.wire(request, reply, seq, row))
    reject(lambda: packed.wire(request, bad_count, {1: 1}, row))
    reject(lambda: packed.wire(request[:16] + b"\1" + request[17:], reply, {1: 1}, row))
    reject(lambda: packed.wire(request, reply[:-1], {1: 1}, row))
    reject(lambda: packed.wire(request, reply, {1: 1}, row | {"waits": 1}))
    # Preserve signs, head order and exact layer offsets in the separate KV digest.
    buf = bytearray(588288)
    buf[29*13056+6143] = 128
    kv = packed.kv_rows(buf)
    check(kv == bytes(46079) + b"\x80", "last cache sign or order lost")


def controls(args):
    from packed_path import FIELDS, difference, verify as account
    framing()
    sample = dict.fromkeys(FIELDS, 0)
    sample.update(compute_ns=3, wait_ns=2, overlap_ns=3, async_ns=5, dma_ns=5, elapsed_ns=5)
    account(sample)
    reject(lambda: account(sample | {"elapsed_ns": 10}))  # counted the same DMA twice
    reject(lambda: account(sample | {"wait_ns": 3, "elapsed_ns": 6}))
    reject(lambda: account(sample | {"batches": 1}))
    a = dict(total=sample, phases={"qkv":sample}, host_read_ns=1)
    b = dict(a, total=sample | {"uart_ns": 1, "elapsed_ns": 6})
    reject(lambda: difference([a,a],[a,b]))
    # Verify all steady intervals, including the first after each cache boundary.
    def synthetic(packed_case):
        end, rows = 0, []
        for i in range(512):
            latency = 1000 if i < 5 else 10
            if packed_case:
                latency += 3 if i == 256 else -1
            rows.append(dict(start_ns=end,end_ns=end+latency))
            end += latency
        return rows
    result = stats(synthetic(False), synthetic(True))
    check(result["ttft"]["packed_ns"] == 4995 and result["steady"]["packed_ns"] == 4567 and
          result["block_0"]["count"] == 123 and result["block_2"]["packed_ns"] == 1156 and
          result["regressed_positions"] == [256], "incorrect interval or regression count")
    with tempfile.TemporaryDirectory() as cwd:
        subprocess.run([args.check.resolve()], cwd=cwd, check=True, timeout=180)
    engine, feedback = args.engine.resolve(), args.feedback.resolve()
    with tempfile.TemporaryDirectory() as work:
        calls = [[engine, rate, count, engine] for rate, count in (
            ("65000000", "16"), ("052000000", "1"), ("52000000", "512"),
            ("64000000", "0"), ("64000000", "511"), ("52000000", "513"))]
        calls += [[feedback, "tiny-dense", "w4a8", "paired", "stream", "-"]]
        for fmt, schedule in [("f32", "paired"), ("w8a8", "paired"), ("w4a8", "pipeline")]:
            calls.append([feedback, "smollm2", fmt, schedule, "stream", engine])
        for call in calls:
            r = subprocess.run(call, input=b"", capture_output=True, cwd=work, timeout=10)
            check(r.returncode == 2 and not r.stdout and r.stderr and not list(Path(work).iterdir()),
                  f"expected rejection before output: {call}")
            if call[0] == feedback:
                check(b"requires SmolLM2 W4A8" in r.stderr, "model/strategy check was bypassed")
    print("Packed projection controls passed")


def durations(rows):
    return [r["end_ns"]-r["start_ns"] for r in rows]


def stats(old, new):
    """Both clocks include the five prompt positions through the first selection."""
    a, b = durations(old), durations(new)
    check(len(a) == len(b) in (16, 512), "expected 16 or 512 positions")
    groups = {"ttft": range(5), "steady": range(5, len(b))}
    for i in range(0, len(b), 128):
        groups[f"block_{i//128}"] = range(max(i, 5), min(i+128, len(b)))
    result = {}
    for group, steps in groups.items():
        before = sum(a[i] for i in steps)
        after = sum(b[i] for i in steps)
        item = dict(first=steps.start, last=steps.stop-1, count=len(steps),
                    baseline_ns=before, packed_ns=after,
                    latency_reduction_pct=(before-after)*100/before)
        if group != "ttft":
            item.update(baseline_tokens_per_second=len(steps)*1e9/before,
                        packed_tokens_per_second=len(steps)*1e9/after)
        result[group] = item
    savings = [x-y for x, y in zip(a, b, strict=True)]
    result["min_saved_ns"] = min(savings)
    result["max_saved_ns"] = max(savings)
    result["regressed_positions"] = [i for i, delta in enumerate(savings) if delta < 0]
    result["edges"] = {str(i): [a[i], b[i]] for i in (0,4,5,127,128,255,256,383,384,511)
                       if i < len(b)}
    return result


def resources(rows, reference):
    def aggregate(items, prior):
        out = {k: sum(row[k] for row in items) for k in (
            "frames", "request_bytes", "reply_bytes", "load_bytes", "store_bytes", "macs",
            "dma_commits", "dma_segments", "kv_read_bytes", "kv_write_bytes", "host_read_ns",
            "control_busy_ns", "ddr_busy_ns")}
        if prior:
            nodes = [node for row in items for node in row["nodes"]]
            counts = sum(n["reply_bytes"] for n in nodes)//52
            wire = sum(n["request_bytes"]+n["reply_bytes"] for n in nodes)
            out.update(mcu_frames=counts, uart_bytes=wire, mcu_records=(wire-72*counts)//32)
        else:
            nodes = items
            for key in ("uart_bytes", "mcu_frames", "mcu_records", "waits", "blocked_waits"):
                out[key] = sum(r[key] for r in items)
            out["record_peak"] = max(r["record_peak"] for r in items)
        for key in ("compute_busy_ns", "overlap_ns", "wait_ns", "dma_busy_ns", "uart_busy_ns"):
            out[key] = sum(n[key] for n in nodes)
        return out

    return {"baseline": aggregate(reference, True), "packed": aggregate(rows, False)}


def bind(checker, case, rate):
    """Compare a checked plan build against a previously committed Full execution."""
    rows = case["steps"]
    ids = [len(rows)] + [t["input_id"] for t in rows]
    seq = {ep: 1 for ep in (*range(4), *range(128,132))}
    requests, replies = hashlib.sha256(), hashlib.sha256()
    with subprocess.Popen([checker.resolve(), "--wire", str(rate)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as proc:
        proc.stdin.write((" ".join(map(str, ids))+"\n").encode())
        proc.stdin.close()
        for i, row in enumerate(rows):
            shape = list(map(int,proc.stdout.readline(128).split()))
            check(shape == [i,row["request_bytes"],row["reply_bytes"]], f"frame size {i}")
            request = packed.take(proc.stdout,shape[1])
            reply = packed.take(proc.stdout,shape[2])
            packed.wire(request,reply,seq,row)
            check(packed.sha(request) == row["request_sha256"] and
                  packed.sha(reply) == row["reply_sha256"], f"changed wire plan {i}")
            requests.update(request)
            replies.update(reply)
        check(not proc.stdout.read(1) and proc.wait() == 0, "unexpected plan end")
    check(requests.hexdigest() == case["request_sha256"] and
          replies.hexdigest() == case["reply_sha256"], "aggregate frame digest")
    return dict(request_sha256=requests.hexdigest(), expected_reply_sha256=replies.hexdigest(),
                positions=len(rows), frames=sum(r["frames"] for r in rows))


def verify(args):
    root = args.verify
    top = packed.verified(root/"index.json", args.trust)
    host, controls_by_rate = packed.references(args.baseline)
    count = top["positions"]
    check(top["schema"] == "siant-packed-w4-full-1" and top["mode"] == "Full" and
          top["hardware_verified"] is False and type(count) is int and count in (16, 512) and
          top["image_sha256"] == packed.IMAGE and top["source_sha256"] == packed.C_SOURCE and
          top["baseline_sha256"] == packed.TIMING, "index binding")
    result = dict(top, index_sha256=args.trust, values_per_position=147072,
                  evidence="simulated full, per-rate independent greedy", cases={})
    if args.bind:
        result["binding"] = dict(checker_sha256=packed.sha(args.bind.read_bytes()), cases={})
    other = None
    for rate in packed.RATES:
        case = packed.verified(root/f"{rate}.json", top["result_sha256"][str(rate)])
        base = controls_by_rate[rate]
        check(case["header"] == base["header"] and
              case["layout_sha256"] == host["layout_sha256"] == base["layout_sha256"], "layout drift")
        rows, old = case["steps"], base["steps"][:count]
        check(len(rows) == count, "truncated trajectory")
        prev, now = None, 0
        for i, (row, ref) in enumerate(zip(rows, old, strict=True)):
            for k, v in row.items():
                if k.endswith("sha256"):
                    check(len(v) == 64 and bytes.fromhex(v).hex() == v, f"digest {k}")
                else:
                    check(type(v) is int and v >= 0, f"counter {k}")
            packed.compare(row, ref, host["steps"][i], now, prev)
            check(row["mcu_frames"]+480 == sum(n["reply_bytes"]//52 for n in ref["nodes"]) and
                  72*row["mcu_frames"]+32*row["mcu_records"] == row["uart_bytes"], "MCU accounting")
            check(row["frames"] == 8386 + 270*(i//128), "wrong KV block progression")
            now, prev = row["end_ns"], row["top1"]
        if count == 512:
            check(case["checkpoints_sha256"] == host["checkpoints_sha256"], "trajectory digest")
        if other:
            for k in ("request_sha256", "reply_sha256", "kv_sha256", "checkpoints_sha256"):
                check(other[k] == case[k], f"rate-dependent aggregate {k}")
            for a, b in zip(other["steps"], rows, strict=True):
                for k in a:
                    if not k.endswith("_ns") and k != "blocked_waits":
                        check(a[k] == b[k], f"rate-dependent {k}")
        if args.bind:
            result["binding"]["cases"][str(rate)] = bind(args.bind,case,rate)
        other = case
        result["cases"][str(rate)] = {
            "digests": {k: v for k, v in case.items() if k.endswith("_sha256")},
            "latency": stats(old, rows), "resources": resources(rows, old)}
    if args.summary:
        print(packed.write(args.summary, result))
    else:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("check", "engine", "feedback", "verify", "summary", "baseline", "bind"):
        cli.add_argument("--"+key, type=Path)
    cli.add_argument("--trust")
    opts = cli.parse_args()
    if opts.verify:
        if not opts.trust or not opts.baseline:
            cli.error("--verify requires --trust and --baseline")
        verify(opts)
    else:
        if opts.bind:
            cli.error("--bind requires --verify")
        if not opts.check or not opts.engine or not opts.feedback:
            cli.error("supply --check, --engine and --feedback to run offline controls")
        controls(opts)
