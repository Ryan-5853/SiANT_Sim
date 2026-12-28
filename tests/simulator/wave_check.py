#!/usr/bin/env python3
"""Run small synthetic controls or re-bind a trusted Full archive to the planner."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

import norm_check
import norm_reuse as norm
import packed
import wave as study
from packed import RATES, require, sha, take, verified

# Real p=0, input 504. Original and new logical batch order, excluding link startup.
FIRST = {
    "w8a8": (
        9464, "7e4ff4ce48830baf21f094f28534263d1a93db6c38faa263937a4d0fd8ca799b",
        "b382e5d82587f9301aba8ca7b7d5e53b9e1b13d72774b7414894516e40fbfcf0",
        "8535ab1b9bb0efd199853eef548f48a39a2d0e2d0e5b57640f39373efa861dae",
        "f01cc06e271457cfa91cdef4753bd3a364f699fb7dab03d44ccddc7fd53c27c0"),
    "w4a8": (
        8386, "11f873de5d05bb2e6aa1fff5dddc6bf995cb7f87cd8a996d540aac1f7fa6126c",
        "c32e9885f0b01bc1513e00c702e0c63a36a06955ee135d7be172824a8de792ad",
        "7f645d14d46b6678072e060158280ec3fd4d23a1eab73e440f6ee5265a794447",
        "ec68aebe61603f1f2efc76dad576dcb89b983f0479f8af9f78ad2f3074f59e5b")
}


def frames(check, precision, rate, ids):
    with subprocess.Popen([check, "--wire", precision, str(rate)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as p:
        p.stdin.write((" ".join(map(str, [len(ids), *ids]))+"\n").encode("ascii"))
        p.stdin.close()
        try:
            for pos in range(len(ids)):
                i, a, b, c = map(int, p.stdout.readline(96).split())
                require(i == pos, "position order")
                yield take(p.stdout, a), take(p.stdout, b), take(p.stdout, c)
            require(not p.stdout.read(1) and p.wait(timeout=30) == 0, "bad wire rebind exit")
        finally:
            if p.poll() is None:
                p.kill()


def reject(action):
    try:
        action()
    except (ValueError, IndexError, struct.error):
        return
    raise AssertionError("invalid reassembly accepted")


def controls(args):
    with tempfile.TemporaryDirectory() as cwd:
        # Two independent model images. Keep the process deadline for each
        # and let CTest enforce the full wall-clock limit on the whole group.
        for fmt in FIRST:
            subprocess.run([args.check, "--controls", fmt], cwd=cwd, check=True, timeout=150)
        for parameters in (["--wire", "f32", "52000000"], ["--wire", "w4a8", "53000000"],
                           ["--wire", "w8a8", "64000000"]):
            rc = subprocess.run([args.check, *parameters], cwd=cwd, input=b"1 49152\n",
                                capture_output=True, timeout=10)
            require(rc.returncode != 0 and not rc.stdout, "invalid wire input")
        for argv in ([args.feedback, "tiny-dense", "w8a8", "paired", "stream", "-"],
                     [args.engine, "64000000", "0", "-", "w4a8"]):
            rc = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=10)
            require(rc.returncode != 0 and not rc.stdout, "out-of-scope launch")
    for fmt, data in FIRST.items():
        n, old_tx, old_rx, new_tx, new_rx = data
        old = dict(frames=n, request_sha256=old_tx, reply_sha256=old_rx)
        four = fmt == "w4a8"
        for rate in RATES:
            [(tx, rx, shape)] = frames(args.check, fmt, rate, [504])
            require(sha(tx) == new_tx and sha(rx) == new_rx, "startup prefix changed")
            def undo(raw, cuts):
                return study.restore(raw, cuts, norm_check.sequence(), old, four)
            undo(tx, shape)
            reject(lambda: undo(tx, shape[:-2]))
            reject(lambda: undo(tx, bytes([shape[0]^1])+shape[1:]))
            reject(lambda: undo(tx, shape[:1]+bytes([0])+shape[2:]))
            reject(lambda: undo(tx[:-1], shape))
            # Mutate the very last operand and recompute its frame CRC.
            start = 0
            while start < len(tx):
                last = start
                start += 20+32*packed.HEADER.unpack_from(tx, start)[2]
            require(start == len(tx), "truncated final frame")
            damaged = bytearray(tx)
            damaged[-20] ^= 1
            packed.CRC.pack_into(damaged, len(damaged)-4, zlib.crc32(damaged[last:-4]))
            reject(lambda: undo(damaged, shape))


def rebind(args):
    index = verified(args.archive/"index.json", args.trust)
    n, fmt = index["positions"], index["precision"]
    require(index["schema"] == study.SCHEMA and index["hardware_verified"] is False
            and index["mode"] == "Full" and fmt in FIRST and n in (1, 16, 512),
            "invalid archive scope")
    host, prior, original = study.base(fmt, args.original, args.baseline)
    require(index["image_sha256"] == host["image_sha256"] and
            index["baseline_sha256"] == norm.TIMING and index["original_index_sha256"] == original and
            index["engine_sha256"] == sha(args.engine.read_bytes()), "wrong worker, image or reference")
    first = None
    for rate in RATES:
        data = verified(args.archive/f"{rate}.json", index["result_sha256"][str(rate)])
        old = prior[rate]
        steps = data["steps"]
        require(len(steps) == n and data["header"] == old["header"] and
                data["layout_sha256"] == old["layout_sha256"] == host["layout_sha256"], "layout or size")
        seq, prior_seq = norm_check.sequence(), norm_check.sequence()
        frame_hashes = {key: hashlib.sha256() for key in ("request", "reply", "boundaries")}
        totals = 0
        stream = frames(args.check, fmt, rate, host["input_ids"][:n])
        for p, (row, (raw, ack, shape)) in enumerate(zip(steps, stream, strict=True)):
            base = old["steps"][p]
            require(row["position"] == p and len(raw) == row["request_bytes"]
                    and len(ack) == row["reply_bytes"], "position or lengths")
            packed.wire(raw, ack, seq, row)
            rebuilt = study.restore(raw, shape, prior_seq, base, fmt == "w4a8")
            require(all(row[k] == v for k, v in rebuilt.items()), "inverse proof")
            for k, payload in (("request", raw), ("reply", ack), ("boundaries", shape)):
                require(row[k+"_sha256"] == sha(payload), f"position {p} {k} mismatch")
                frame_hashes[k].update(payload)
            check = dict(row)
            study.compare(check, base, host["steps"][p], steps[p-1]["end_ns"] if p else 0,
                          steps[p-1]["top1"] if p else None, fmt == "w4a8")
            require(check == row, "unexplained timing difference")
            totals += row["frames"]
        require(all(data[k+"_sha256"] == h.hexdigest() for k, h in frame_hashes.items()),
                "full stream digest")
        require(index["intervals"][str(rate)] == norm.intervals(steps, old["steps"]), "intervals")
        if n == 512:
            require(data["checkpoints_sha256"] == old["checkpoints_sha256"] == host["checkpoints_sha256"]
                    and data["kv_sha256"] == old["kv_sha256"], "frozen numeric evidence")
        same = tuple(data[k+"_sha256"] for k in study.OBSERVED)
        require(first is None or first == same, "rate changed counters or payload")
        first = same
        print(fmt, rate, totals, data["request_sha256"], data["reply_sha256"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", required=True, type=Path)
    parser.add_argument("--engine", required=True, type=Path)
    parser.add_argument("--feedback", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--original", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--trust")
    args = parser.parse_args()
    args.check = args.check.resolve(strict=True)
    args.engine = args.engine.resolve(strict=True)
    if args.archive:
        if not (args.trust and args.original and args.baseline):
            parser.error("--archive requires --trust, --original and --baseline")
        rebind(args)
    else:
        if not args.feedback:
            parser.error("synthetic tests require --feedback")
        args.feedback = args.feedback.resolve(strict=True)
        controls(args)
