#!/usr/bin/env python3
"""Small offline controls, or checksummed re-binding to W8A8 Full results."""
import argparse
import hashlib
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

import norm_reuse as norm
import packed
from packed import RATES, require, sha, verified

# Frozen canonical-w8a8-paired position 0 in stream-timing-85d5024-01.
# Only the test uses these reference digests. The engines receive no oracle.
FIRST = dict(position=0, request_sha256="f8534a66e1a8af403be45907f2e82bcc22275ca58a33aef7f093499ab00bbd5b",
             reply_sha256="aeac2716e021ceeaabbc951281bb4cf7259b86aca63e6ac93acf62d6119a4fa4")


def sequence():
    return {ep:1 for ep in (*range(4), *range(128,132))}


def stream(worker, rate, ids):
    request = " ".join(map(str, [len(ids), *ids]))+"\n"
    with subprocess.Popen([worker, "--wire", str(rate)], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
        p.stdin.write(request.encode("ascii"))
        p.stdin.close()
        for i in range(len(ids)):
            index, a, b = map(int,p.stdout.readline(96).split())
            require(index == i, "misordered re-encoding")
            yield packed.take(p.stdout, a), packed.take(p.stdout, b)
        require(not p.stdout.read(1) and p.wait(timeout=30) == 0, "bad binding exit")


def reject(action):
    try:
        action()
    except (ValueError, struct.error, IndexError):
        return
    raise AssertionError("accepted a corrupted normalization or reference")


def controls(args):
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([args.check], cwd=tmp, check=True, timeout=160)
    with tempfile.TemporaryDirectory() as tmp:
        invalid = [["tiny-dense", "w8a8", "paired", "stream", "-"]]
        for fmt, strategy, policy in [("f32", "paired", "stream"), ("w4a8", "paired", "stream"),
                                      ("w8a8", "pipeline", "stream"), ("w8a8", "paired", "resident")]:
            invalid.append(["smollm2", fmt, strategy, policy, args.engine])
        calls = [[args.feedback, *av] for av in invalid]
        calls += [[args.engine, rate, count, args.engine] for rate, count in (
            ("65000000", "1"), ("052000000", "1"), ("64000000", "0"), ("64000000", "513"),
            ("52000000", "16"))]
        for cmd in calls:
            p = subprocess.run(cmd, cwd=tmp, capture_output=True, input=b"", timeout=15)
            require(p.returncode == 2 and p.stderr and not p.stdout and not list(Path(tmp).iterdir()),
                    "bad invocation should fail before writing layout or stdout")
        for data in (b"0\n", b"512 504\n", b"1 49152\n", b"1 504 1\n"):
            p = subprocess.run([args.check, "--wire", "52000000"], cwd=tmp,
                               capture_output=True, input=data, timeout=15)
            require(p.returncode != 0, "accepted bad binding input")

    row = dict(frames=9464, mcu_frames=2996, mcu_records=13666, uart_bytes=653024,
               record_peak=8, waits=2220)
    [(request, reply)] = stream(args.check, RATES[0], [504])
    packed.wire(request, reply, sequence(), row)
    norm.restore(request, FIRST)
    require(list(stream(args.check, RATES[1], [504])) == [(request, reply)], "link changed work")
    reject(lambda: norm.restore(request, FIRST | {"position":1}))
    reject(lambda: norm.restore(request, FIRST | {"reply_sha256":"0"*64}))
    reject(lambda: norm.restore(request[:-1], FIRST))
    # Each mutation is made to a complete frame, then given a fresh CRC.
    # Raw wire validation must still pass. The semantic or inverse check must fail.
    starts = []
    i = 0
    while i < len(request):
        starts.append(i)
        i += 20+32*packed.HEADER.unpack_from(request, i)[2]
    for batch, offset in ((5, 4), (6, 12), (7, 12), (8, 8), (9, 8),
                          (9, 32+8), (9, 32+24), (9, 64+12), (10, 12),
                          (175, 32+8), (8655, 32+8), (9464, 12)):
        start = starts[batch-1]
        end = starts[batch] if batch < len(starts) else len(request)
        bad = bytearray(request)
        bad[start+16+offset] ^= 4
        packed.CRC.pack_into(bad, end-4, zlib.crc32(bad[start:end-4]))
        packed.wire(bad, reply, sequence(), row)
        reject(lambda: norm.restore(bad, FIRST))


def archive(args):
    # A trusted index binds the original observations. Re-encoding proves
    # plan compatibility, not a new measurement or a second execution.
    host, prior = norm.references(args.baseline)
    index = verified(args.archive/"index.json", args.trust)
    n = index["positions"]
    require(n in (1, 16, 512) and type(n) is int and index["schema"] == norm.SCHEMA and
            index["mode"] == "Full" and index["hardware_verified"] is False and
            index["baseline_sha256"] == norm.TIMING and index["image_sha256"] == norm.IMAGE
            and index["source_sha256"] == norm.SOURCE, "wrong W8A8 reference")
    require(index["engine_sha256"] == sha(args.engine.read_bytes()), "wrong original executable")
    for rate in RATES:
        label = str(rate)
        data = verified(args.archive/(label+".json"), index["result_sha256"][label])
        base = prior[rate]
        rows = data["steps"]
        require(len(rows) == n and data["header"] == base["header"] and
                data["layout_sha256"] == base["layout_sha256"] == host["layout_sha256"],
                "wrong memory layout")
        require(norm.intervals(rows, base["steps"]) == index["intervals"][label], "interval mismatch")
        counter = sequence()
        request_hash, reply_hash = hashlib.sha256(), hashlib.sha256()
        for i, (request, reply) in enumerate(stream(args.check, rate, host["input_ids"][:n])):
            row, old = rows[i], base["steps"][i]
            packed.wire(request, reply, counter, row)
            require(len(request) == row["request_bytes"] and len(reply) == row["reply_bytes"]
                    and sha(request) == row["request_sha256"] and sha(reply) == row["reply_sha256"],
                    "re-encoded frame mismatch")
            norm.restore(request, old)
            norm.compare(row, old, host["steps"][i], rows[i-1]["end_ns"] if i else 0,
                         rows[i-1]["top1"] if i else None, rate)
            request_hash.update(request)
            reply_hash.update(reply)
        require(request_hash.hexdigest() == data["request_sha256"] and
                reply_hash.hexdigest() == data["reply_sha256"], "whole wire mismatch")
        if n == 512:
            require(data["checkpoints_sha256"] == host["checkpoints_sha256"], "ordered reference mismatch")
        if rate == RATES[0]:
            first = rows
        else:
            for a, b in zip(first, rows, strict=True):
                for key in ("request_sha256", "reply_sha256", "sha256", "kv_sha256"):
                    require(a[key] == b[key], "rate changed "+key)
        print(f"{rate} B/s verified {n} positions and {sum(r['frames'] for r in rows)} frame pairs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("check", "engine"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--feedback", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--trust")
    args = parser.parse_args()
    args.engine, args.check = args.engine.resolve(strict=True), args.check.resolve(strict=True)
    if args.archive:
        if args.feedback or not args.baseline or not args.trust:
            parser.error("archive mode requires --baseline and --trust only")
        archive(args)
    else:
        if args.trust or args.baseline or not args.feedback:
            parser.error("control mode requires --feedback only")
        args.feedback = args.feedback.resolve(strict=True)
        controls(args)
