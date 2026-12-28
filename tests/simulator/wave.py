#!/usr/bin/env python3
"""Full run with a frozen W4 packed V2 or W8 normalization starting point.

Check the new frames, then rebuild the old requests and successful replies
using only their boundary table and the new payloads, without a large ledger.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile

import norm_check
import norm_reuse as norm
import packed
import replay_studies as studies
from packed import RATES, PROMPT, CHECKPOINT_BYTES, KV_BYTES, verified, require, sha, write, take

SCHEMA = "siant-wave-full-1"
COMMON = ("load_bytes", "store_bytes", "macs", "kv_read_bytes", "kv_write_bytes",
          "waits", "blocked_waits", "wait_ns", "dma_commits", "dma_segments",
          "dma_busy_ns", "compute_busy_ns", "control_busy_ns", "overlap_ns",
          "mcu_records", "host_read_ns")
OBSERVED = ("request", "reply", "checkpoints", "kv", "boundaries")
SIZES = struct.Struct("<BB")


def base(precision, folder, baseline):
    four = precision == "w4a8"
    source = packed if four else norm
    image = source.IMAGE
    index_hash = studies.W4 if four else studies.W8
    original = verified(folder/"index.json", index_hash)
    host, _ = source.references(baseline)
    require(original["image_sha256"] == image == host["image_sha256"], "starting image")
    files = {rate: verified(folder/f"{rate}.json", original["result_sha256"][str(rate)])
             for rate in RATES}
    return host, files, index_hash


def restore(request, shape, seq, old, four):
    """Reassemble every byte of the old wire stream from actual new records."""
    by_route = {ep: bytearray() for ep in seq}
    frames = dict.fromkeys(seq, 0)
    i = 0
    while i < len(request):
        _, ep, n, _, _ = packed.HEADER.unpack_from(request, i)
        end = i+16+n*32
        require(ep in seq and 1 <= n <= 16 and end+4 <= len(request), "bad new frame")
        by_route[ep].extend(request[i+16:end])
        frames[ep] += 1
        i = end+4
    require(i == len(request) and len(shape) == old["frames"]*2, "frame count")
    tx, rx = hashlib.sha256(), hashlib.sha256()
    cursor = dict.fromkeys(seq, 0)
    for ep, count in SIZES.iter_unpack(shape):
        require(ep in seq and 1 <= count <= (16 if ep < 128 else 1), "invalid starting boundary")
        start = cursor[ep]
        stop = start+count*32
        require(stop <= len(by_route[ep]), "missing endpoint record")
        header = packed.HEADER.pack(b"SA\x00\x01\x01", ep, count, 1, seq[ep])
        status = packed.RESULT.pack(b"SA\x00\x01\x81", ep, 1, 1, seq[ep], 0, 65535, count)
        tx.update(studies.crc_frame(header+by_route[ep][start:stop]))
        rx.update(studies.crc_frame(status))
        seq[ep] += 1
        frames[ep] -= 1
        cursor[ep] = stop
    for ep, data in by_route.items():
        extra = (48 if four else 108) if ep < 128 else 0
        require(cursor[ep] == len(data) and frames[ep] == extra, "endpoint count or leftover bytes")
    require(tx.hexdigest() == old["request_sha256"] and rx.hexdigest() == old["reply_sha256"],
            "starting wire mismatch")
    return dict(base_request_sha256=tx.hexdigest(), base_reply_sha256=rx.hexdigest(),
                boundaries_sha256=sha(shape))


def compare(row, old, ref, start, last, four):
    p = row["position"]
    require(row["start_ns"] == start and start < row["end_ns"], "discontinuous time")
    require(row["input_id"] == (PROMPT[p] if p < len(PROMPT) else last), "wrong feedback")
    for key in ("position", "input_id", "top1", "sha256", "logits_sha256"):
        require(row[key] == old[key] == ref[key], "changed output or feedback "+key)
    require(row["kv_sha256"] == old["kv_sha256"], "changed KV")
    for key in COMMON:
        require(row[key] == old[key], "changed work cost or volume "+key)
    added = 192 if four else 432
    for key, cost in (("frames", 1), ("mcu_frames", 1), ("reply_bytes", 52),
                      ("request_bytes", 20), ("uart_bytes", 72)):
        require(row[key]-old[key] == cost*added, "wrong added framing "+key)
    require(row["record_peak"] <= 16 and row["norm_read_bytes"] == 61*2304, "record or gain count")
    require(row["ddr_jobs"] == row["dma_commits"]+1, "DDR transfer count including host")
    elapsed = row["end_ns"]-start
    charged = sum(row[k] for k in ("critical_uart_ns", "critical_control_ns", "critical_control_queue_ns",
                  "critical_ddr_ns", "critical_ddr_queue_ns", "critical_compute_ns", "critical_issue_ns",
                  "critical_sync_ns", "critical_wait_ns", "host_read_ns"))
    require(elapsed == charged, "unaccounted time")
    row["saved_ns"] = old["end_ns"]-old["start_ns"]-elapsed
    # The base is a locked archive. Do not hide a different turnaround cost
    # or a timing regression by guessing an identical service order.
    row["ddr_delta_ns"] = row["ddr_busy_ns"]-old["ddr_busy_ns"]
    require(row["ddr_delta_ns"] % 100 == 0, "non-turnaround DDR difference")


def capture(engine, image, precision, count, rate, host, old):
    seq, src_seq = norm_check.sequence(), norm_check.sequence()
    steps = []
    hashes = {key: hashlib.sha256() for key in OBSERVED}
    four = precision == "w4a8"
    with tempfile.TemporaryDirectory() as cwd, subprocess.Popen(
            [engine, str(rate), str(count), image, precision], cwd=cwd, stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL) as proc:
        pipe = proc.stdout
        header = json.loads(pipe.readline(8192))
        layout = sha(Path(cwd, "layout.json").read_bytes())
        require(header == old["header"] and layout == old["layout_sha256"] == host["layout_sha256"],
                "hardware or layout")
        for i in range(count):
            row = json.loads(pipe.readline(8192))
            require(row["position"] == i and all(type(v) is int and v >= 0 for v in row.values()),
                    "invalid step counters")
            raw = take(pipe, row["request_bytes"])
            ack = take(pipe, row["reply_bytes"])
            packed.wire(raw, ack, seq, row)
            prior = old["steps"][i]
            shape = take(pipe, 2*prior["frames"])
            row.update(restore(raw, shape, src_seq, prior, four))
            values = take(pipe, CHECKPOINT_BYTES)
            kv = packed.kv_rows(values)
            for key, data in zip(OBSERVED, (raw, ack, values, kv, shape), strict=True):
                hashes[key].update(data)
            row.update(request_sha256=sha(raw), reply_sha256=sha(ack), kv_sha256=sha(kv),
                       sha256=sha(values), logits_sha256=sha(values[-49152*4:]))
            compare(row, prior, host["steps"][i], steps[-1]["end_ns"] if i else 0,
                    steps[-1]["top1"] if i else None, four)
            steps.append(row)
            if (i+1) % 64 == 0:
                print(precision, rate, f"{i+1}/{count}", flush=True)
        for row in steps:
            require(sha(take(pipe, KV_BYTES)) == row["kv_sha256"], "stale or overwritten KV")
        require(not pipe.read(1) and proc.wait(timeout=30) == 0, "failed run or trailing output")
    totals = {k+"_sha256": h.hexdigest() for k, h in hashes.items()}
    if count == 512:
        require(totals["checkpoints_sha256"] == host["checkpoints_sha256"] == old["checkpoints_sha256"]
                and totals["kv_sha256"] == old["kv_sha256"], "final digest mismatch")
    return dict(header=header, layout_sha256=layout, steps=steps, **totals)


def run(args):
    spec = norm.load_manifest(args.manifest, verify_image=True)
    precision = spec["precision"]
    require(precision in ("w8a8", "w4a8"), "unsupported image precision")
    host, prior, base_hash = base(precision, args.original, args.baseline)
    require(spec["image"]["sha256"] == host["image_sha256"], "wrong image")
    image = (args.manifest.parent/spec["image"]["file"]).resolve(strict=True)
    worker = args.engine.resolve(strict=True)
    engine_hash = sha(worker.read_bytes())
    output = args.output
    output.mkdir()
    results, intervals = {}, {}
    first = None
    for rate in RATES:
        data = capture(worker, image, precision, args.positions, rate, host, prior[rate])
        if first is not None:
            for a, b in zip(first["steps"], data["steps"], strict=True):
                for key in ("request_sha256", "reply_sha256", "sha256", "kv_sha256", "boundaries_sha256"):
                    require(a[key] == b[key], "rate changed "+key)
        else:
            first = data
        results[str(rate)] = write(output/f"{rate}.json", data)
        intervals[str(rate)] = norm.intervals(data["steps"], prior[rate]["steps"])
        print(precision, rate, results[str(rate)], intervals[str(rate)]["all"], flush=True)
    require(engine_hash == sha(worker.read_bytes()), "worker changed during run")
    index = dict(schema=SCHEMA, hardware_verified=False, mode="Full", positions=args.positions,
                 precision=precision, engine_sha256=engine_hash, image_sha256=host["image_sha256"],
                 baseline_sha256=norm.TIMING, original_index_sha256=base_hash,
                 result_sha256=results, intervals=intervals)
    print(write(output/"index.json", index), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("engine", "manifest", "baseline", "original", "output"):
        parser.add_argument("--"+field, required=True, type=Path)
    parser.add_argument("--positions", type=int, choices=(1, 16, 512), default=16)
    try:
        run(parser.parse_args())
    except (ValueError, OSError, KeyError, TypeError, IndexError, struct.error,
            subprocess.SubprocessError) as exc:
        parser.exit(1, f"wave: {exc}\n")
