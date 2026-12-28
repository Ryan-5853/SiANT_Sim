#!/usr/bin/env python3
"""Verify W8A8 paired local normalization against frozen Timing and C results.

The Full executable receives only the immutable image, data rate and count.
Reconstruct the old wire stream independently by undoing each local reuse.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zlib

import packed
from packed import (CHECKPOINT_BYTES, KV_BYTES, PROMPT, RATES, TIMING, sha, verified,
                    load_manifest, require, write)

IMAGE = "4a6089732f84f0c8a6ecebe06d1a74fb2a2cb5fccacc6de405dad23ba19dbd70"
SOURCE = "b17ce38accfd334e47cac49fa737214cca6244fc0a39284501e133f70f6b9cb4"
PREFIX = "canonical-w8a8-paired"
SCHEMA = "siant-norm-w8-full-1"
INST = struct.Struct("<4B7I")
U32 = struct.Struct("<I")
X, G, Y = 16907392, 16913536, 16919680
VECTOR = 576*4


def references(root):
    summary = verified(root/"summary.json", TIMING)
    host = verified(root/"sources"/(PREFIX+".json"), SOURCE)["host"]
    require(host["image_sha256"] == IMAGE and host["positions"] == 512 and
            host["input_ids"] == PROMPT+host["generated_ids"][:-1], "wrong ordered source")
    prior = {}
    for rate in RATES:
        name = f"{PREFIX}-{rate}.json"
        prior[rate] = verified(root/name, summary["result_sha256"][name])
    return host, prior


def command(op, *args):
    return INST.pack(op, 0, 0, 0, *args, *([0]*(7-len(args))))


def rebase(ep, records, removed):
    if ep not in (0, 128):
        return records
    out = bytearray(records)
    for i in range(0, len(records), 32):
        op = out[i]
        if op in (0x80, 0x81, 0x82):
            w = i+4
        elif op in (0x10, 0x11, 0x14, 0x15):
            w = i+8
        else:
            continue
        if U32.unpack_from(out, w)[0] == 0:
            old = U32.unpack_from(out, w+4)[0]+removed
            U32.pack_into(out, w+4, old)
    return out


def restore(request, prior):
    """Reinsert old reads by resolving each from its preceding live STORE and FLUSH."""
    tx, rx = hashlib.sha256(), hashlib.sha256()
    frames, idx = [], 0
    while idx < len(request):
        _, ep, count, _, seq = packed.HEADER.unpack_from(request, idx)
        stop = idx+16+32*count
        require(1 <= count <= 16 and stop+4 <= len(request), "truncated request")
        frames.append((ep, seq, request[idx+16:stop]))
        idx = stop+4

    def add(h, body):
        h.update(body)
        h.update(U32.pack(zlib.crc32(body)))

    def emit(ep, seq, body, skip):
        if ep in (0, 128):
            seq += skip
        count = len(body)//32
        add(tx, packed.HEADER.pack(b"SA\x00\x01\x01", ep, count, 1, seq)+rebase(ep, body, skip))
        add(rx, packed.RESULT.pack(b"SA\x00\x01\x81", ep, 1, 1, seq, 0, 65535, count))

    i = norms = 0
    skip = 61*prior["position"]
    while i < len(frames):
        ep, seq, body = frames[i]
        if i+3 >= len(frames) or len(frames[i+2][2]) != 96 or frames[i+2][2][32] != 0x26:
            emit(ep, seq, body, skip)
            i += 1
            continue
        require(i >= 6 and norms < 61, "missing producer")
        owner, _, producer = frames[i-2]
        flush_ep, _, publication = frames[i-1]
        rs, ticket, reserve = frames[i+1]
        cpu, serial, work = frames[i+2]
        dst, finish, flush = frames[i+3]
        require((owner, flush_ep, ep, rs, cpu, dst) == (0, 128, 128, 128, 0, 128)
                and len(producer) == 64, "changed normalization path")
        local = X if not norms else Y
        produced = INST.unpack(publication)
        _, gen, addr = produced[4:7]
        gain_gen, gain_addr = INST.unpack(body)[5:7]
        result_addr = INST.unpack(flush)[6]
        require(publication == command(0x82, 0, gen, addr, 0, VECTOR)
                and producer[0] == (0x2b if not norms else 0x23)
                and U32.unpack_from(producer, 4)[0] == local
                and producer[32:] == command(0x11, local, 0, gen, VECTOR), "wrong producer")
        current = gen+1
        load, rms, store = work[:32], bytearray(work[32:64]), work[64:]
        require(body == command(0x80, 4, gain_gen, gain_addr, 0, VECTOR)
                and reserve == command(0x81, 0, current, VECTOR)
                and load == command(0x10, G, 4, gain_gen, VECTOR)
                and INST.unpack(rms)[:9] == (0x26, 1, 0, 0, Y, local, G, 1, 576)
                and store == command(0x11, Y, 0, current, VECTOR)
                and flush == command(0x82, 0, current, result_addr, 0, VECTOR),
                "bad operand, generation or normalization ticket")
        # The old activation read and its matching LOAD both preceded the reserve.
        emit(128, seq, command(0x80, 0, current, addr, 0, VECTOR), skip)
        emit(128, seq, body, skip+1)
        emit(0, serial, command(0x10, X, 0, current, VECTOR)+load, skip)
        skip += 1
        emit(128, ticket, reserve, skip)
        U32.pack_into(rms, 8, X)
        emit(0, serial, rms+store, skip)
        emit(128, finish, flush, skip)
        norms += 1
        i += 4
    require(norms == 61 and tx.hexdigest() == prior["request_sha256"]
            and rx.hexdigest() == prior["reply_sha256"], "cannot reconstruct the original frame digests")
    return dict(original_request_sha256=tx.hexdigest(), original_reply_sha256=rx.hexdigest())


def compare(row, prior, host, start, previous, rate):
    p = row["position"]

    def check(ok, what):
        require(ok, f"position {p}: {what}")

    for key in ("position", "input_id", "top1", "sha256", "logits_sha256"):
        check(row[key] == host[key], "ordered "+key)
    for key in ("position", "input_id", "store_bytes", "kv_read_bytes", "kv_write_bytes",
                "norm_read_bytes", "macs", "host_read_ns"):
        check(row[key] == prior[key], "unchanged "+key)
    check(row["input_id"] == (PROMPT[p] if p < len(PROMPT) else previous), "feedback")
    check(row["kv_write_bytes"] == KV_BYTES and row["kv_read_bytes"] == KV_BYTES*(p+1)
          and row["norm_read_bytes"] == 61*VECTOR, "cache or normalization extent")
    check(row["original_request_sha256"] == prior["request_sha256"] and
          row["original_reply_sha256"] == prior["reply_sha256"], "original frame binding")
    check(row["start_ns"] == start < row["end_ns"], "clock discontinuity")
    # All 61 norm phases are on the critical chain, with only MCU 0 active.
    # 2x(84 B + 52 B) -> 116 B + 52 B. The surviving read still turns
    # the link around. One 52-cycle LOAD dispatch disappears per phase.
    payload = 2000+(VECTOR*10**9+rate-1)//rate
    uart, control, ddr, dispatch = 346667, 3040, 7400, 100
    nodes = prior["nodes"]
    old_mcu = sum(n["reply_bytes"] for n in nodes)//52
    old_uart = sum(n["request_bytes"]+n["reply_bytes"] for n in nodes)
    check(old_mcu-row["mcu_frames"] == 61 and old_uart-row["uart_bytes"] == 61*104 and
          (old_uart-old_mcu*72)//32-row["mcu_records"] == 61, "MCU traffic")
    check(row["record_peak"] == 8 and row["waits"] == 2220 and
          0 <= row["blocked_waits"] <= row["waits"], "batch or WAIT count")
    for key, delta in (("frames", 2), ("load_bytes", VECTOR), ("dma_commits", 1), ("dma_segments", 1),
                       ("request_bytes", 104), ("reply_bytes", 104), ("ddr_busy_ns", ddr),
                       ("control_busy_ns", control)):
        check(prior[key]-row[key] == delta*61, "service delta "+key)
    for key, delta in (("compute_busy_ns", 0), ("overlap_ns", 0), ("wait_ns", 0),
                       ("dma_busy_ns", payload), ("uart_busy_ns", uart)):
        check(sum(n[key] for n in nodes)-row[key] == delta*61, "node delta "+key)
    elapsed = prior["end_ns"]-prior["start_ns"]-(row["end_ns"]-start)
    check(elapsed == 61*(uart+control+ddr+dispatch+payload), "elapsed delta")


def capture(engine, image, count, rate, host, old):
    steps = []
    seq = {ep:1 for ep in (*range(4), *range(128, 132))}
    hashes = {key:hashlib.sha256() for key in ("request", "reply", "checkpoints", "kv")}
    with tempfile.TemporaryDirectory() as cwd, subprocess.Popen(
            [engine, str(rate), str(count), image], cwd=cwd, stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL) as proc:
        pipe = proc.stdout
        header = json.loads(pipe.readline(4096))
        layout = sha(Path(cwd, "layout.json").read_bytes())
        require(header == old["header"] and layout == old["layout_sha256"] == host["layout_sha256"],
                "wrong memory layout or profile")
        for p in range(count):
            row = json.loads(pipe.readline(4096))
            require(row["position"] == p and all(type(x) is int and x >= 0 for x in row.values()),
                    "bad step index or counter")
            request = packed.take(pipe, row["request_bytes"])
            reply = packed.take(pipe, row["reply_bytes"])
            packed.wire(request, reply, seq, row)
            row.update(restore(request, old["steps"][p]))
            values = packed.take(pipe, CHECKPOINT_BYTES)
            kv = packed.kv_rows(values)
            for key, data in (("request", request), ("reply", reply), ("checkpoints", values), ("kv", kv)):
                hashes[key].update(data)
            row.update(request_sha256=sha(request), reply_sha256=sha(reply), sha256=sha(values),
                       kv_sha256=sha(kv), logits_sha256=sha(values[-49152*4:]))
            compare(row, old["steps"][p], host["steps"][p], steps[-1]["end_ns"] if p else 0,
                    steps[-1]["top1"] if p else None, rate)
            steps.append(row)
            if (p+1)%128 == 0:
                print(f"{rate} B/s verified {p+1}/{count}", flush=True)
        for row in steps:
            require(sha(packed.take(pipe, KV_BYTES)) == row["kv_sha256"], "old KV changed")
        require(not pipe.read(1) and proc.wait(timeout=30) == 0, "trailing data or failed simulation")
    totals = {key+"_sha256":value.hexdigest() for key, value in hashes.items()}
    if count == 512:
        require(totals["checkpoints_sha256"] == host["checkpoints_sha256"], "final checkpoint digest")
    return dict(header=header, layout_sha256=layout, steps=steps, **totals)


def intervals(rows, prior):
    def span(n, end):
        a = prior[end-1]["end_ns"]-prior[n]["start_ns"]
        b = rows[end-1]["end_ns"]-rows[n]["start_ns"]
        return dict(begin=n, end=end, baseline_ns=a, candidate_ns=b, saved_ns=a-b)

    count = len(rows)
    groups = {"all":span(0, count)}
    if count >= 5:
        groups["ttft"] = span(0, 5)
    if count > 5:
        groups["steady"] = span(5, count)
        for i in range(0, count, 128):
            groups[f"block_{i//128}"] = span(max(5, i), min(count, i+128))
    return groups


def run(args):
    host, old = references(args.baseline)
    engine = args.engine.resolve(strict=True)
    worker = sha(engine.read_bytes())
    spec = load_manifest(args.manifest, verify_image=True)
    require(spec["image"]["sha256"] == IMAGE, "wrong canonical W8A8 image")
    image = (args.manifest.parent/spec["image"]["file"]).resolve(strict=True)
    args.output.mkdir()
    reports, timing = {}, {}
    for rate in RATES:
        data = capture(engine, image, args.positions, rate, host, old[rate])
        if reports:
            for a, b in zip(first, data["steps"], strict=True):
                for key in ("request_sha256", "reply_sha256", "sha256", "kv_sha256"):
                    require(a[key] == b[key], "rate changed "+key)
        else:
            first = data["steps"]
        reports[str(rate)] = write(args.output/f"{rate}.json", data)
        timing[str(rate)] = intervals(data["steps"], old[rate]["steps"])
    require(worker == sha(engine.read_bytes()), "worker changed during run")
    report = dict(schema=SCHEMA, mode="Full", hardware_verified=False, positions=args.positions,
                  engine_sha256=worker, image_sha256=IMAGE, source_sha256=SOURCE,
                  baseline_sha256=TIMING, result_sha256=reports, intervals=timing)
    print(write(args.output/"index.json", report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("engine", "manifest", "baseline", "output"):
        parser.add_argument("--"+field, type=Path, required=True)
    parser.add_argument("--positions", type=int, choices=(1, 16, 512), default=16)
    try:
        run(parser.parse_args())
    except (OSError, ValueError, KeyError, TypeError, IndexError, struct.error, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
