#!/usr/bin/env python3
"""Closed Full experiment. The worker gets the image and position count only.
The archived greedy results are read by this verifier, never by the worker.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "models"))
from siant_image import load_manifest, require  # noqa: E402

RATES = (52_000_000, 64_000_000)
IMAGE = "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c"
PREFIX = "canonical-w4a8-paired"
C_SOURCE = "0dbe579b4090634bff235a0e66b9f60cc833bf407adae66ae5d2841115b4c9dd"
TIMING = "5fe923ebec4aa32894b99b179ce4711f36e5ba0a550d692003d292faff9135b6"
PROMPT = [504,3575,282,4649,314]
HEADER = struct.Struct("<5sBHII")
RESULT = struct.Struct("<5sBHIIHHI24x")
CRC = struct.Struct("<I")
CHECKPOINT_BYTES = 147072*4
KV_BYTES = 180*256


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def verified(path, expected):
    require(path.stat().st_size < 4 << 20, f"oversize file: {path}")
    raw = path.read_bytes()
    require(sha(raw) == expected, f"digest mismatch: {path}")
    return json.loads(raw)


def references(root):
    summary = verified(root / "summary.json", TIMING)
    host = verified(root / "sources" / f"{PREFIX}.json", C_SOURCE)["host"]
    require(host["image_sha256"] == IMAGE and host["positions"] == 512 and
            host["input_ids"] == PROMPT + host["generated_ids"][:-1], "wrong greedy source")
    timed = {}
    for rate in RATES:
        name = f"{PREFIX}-{rate}.json"
        timed[rate] = verified(root/name, summary["result_sha256"][name])
    return host, timed


def wire(request, reply, seq, row):
    """Validate request framing and reconstruct each successful v0.1 reply."""
    idx = mcu = uart = records = peak = waits = 0
    for pos in range(0, len(reply), 52):
        tag, ep, count, epoch, number = HEADER.unpack_from(request, idx)
        require(tag == b"SA\x00\x01\x01" and epoch == 1 and seq.get(ep) == number and
                1 <= count <= (16 if ep < 128 else 1), "wrong endpoint, epoch, seq or count")
        seq[ep] += 1
        stop = idx + 16 + 32*count
        require(CRC.unpack_from(request, stop)[0] == zlib.crc32(request[idx:stop]), "bad request CRC")
        raw = RESULT.pack(b"SA\x00\x01\x81", ep, 1, 1, number, 0, 65535, count)
        require(reply[pos:pos+52] == raw + CRC.pack(zlib.crc32(raw)), "wrong device response")
        if ep < 128:
            mcu += 1
            records += count
            uart += 72 + 32*count
            peak = max(peak, count)
            waits += request[idx+16:stop:32].count(4)
        idx = stop + 4
    require(idx == len(request) and len(reply) == row["frames"]*52 and
            [mcu,records,uart,peak,waits] == [row[k] for k in
                ("mcu_frames","mcu_records","uart_bytes","record_peak","waits")], "wrong wire totals")


def take(stream, n):
    require(0 <= n <= 2 << 20, "invalid binary record size")
    raw = stream.read(n)
    require(len(raw) == n, "truncated binary record")
    return raw


def kv_rows(checkpoint):
    # 3264 F32/layer: Q, Q_rope, three K/V pairs, heads, H, X.
    return b"".join(checkpoint[i+4608:i+6144] for i in range(0,30*13056,13056))


def compare(row, prior, source, start, previous):
    p = row["position"]
    check = lambda valid, msg: require(valid, f"position {p}: {msg}")
    for key in ("position","input_id","sha256","logits_sha256","top1"):
        check(row[key] == source[key], f"ordered reference {key}")
    for key in ("position","input_id","load_bytes","store_bytes","kv_read_bytes","kv_write_bytes",
                "host_read_ns","macs","dma_segments"):
        check(row[key] == prior[key], f"unchanged resource {key}")
    check(row["input_id"] == (PROMPT[p] if p < 5 else previous), "bad feedback")
    check(row["kv_write_bytes"] == KV_BYTES and row["kv_read_bytes"] == KV_BYTES*(p+1), "bad KV extent")
    check(row["start_ns"] == start < row["end_ns"], "non-contiguous elapsed time")
    check(row["compute_busy_ns"] == sum(n["compute_busy_ns"] for n in prior["nodes"]), "compute delta")
    before = sum(n["request_bytes"]+n["reply_bytes"] for n in prior["nodes"])
    check(prior["frames"]-row["frames"] == 1200 and prior["dma_commits"]-row["dma_commits"] == 720
          and before-row["uart_bytes"] == 96128 and row["record_peak"] == 16
          and row["waits"] == 1016 and 0 <= row["blocked_waits"] <= row["waits"], "changed plan shape")
    check(row["reply_bytes"] == 52*row["frames"] and row["request_bytes"] ==
          row["uart_bytes"]+104*(row["frames"]-row["mcu_frames"])-row["reply_bytes"], "frame totals")
    check(0 <= row["overlap_ns"] <= min(row["compute_busy_ns"],row["dma_busy_ns"]), "invalid overlap")
    check(0 < row["ddr_busy_ns"] <= row["end_ns"]-start and
          0 < row["control_busy_ns"] <= row["end_ns"]-start, "shared server oversubscribed")


def capture(worker, image, count, rate, host, old):
    steps = []
    seq = {ep:1 for ep in (*range(4), *range(128,132))}
    hashes = {k: hashlib.sha256() for k in ("request","reply","checkpoints","kv")}
    with tempfile.TemporaryDirectory() as cwd, subprocess.Popen(
            [worker,str(rate),str(count),image], cwd=cwd, stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL) as proc:
        pipe = proc.stdout
        header = json.loads(pipe.readline(4096))
        layout = sha(Path(cwd,"layout.json").read_bytes())
        require(header == old["header"] and layout == old["layout_sha256"] == host["layout_sha256"],
                "layout or header mismatch")
        for i in range(count):
            t = json.loads(pipe.readline(4096))
            require(t["position"] == i, "reordered result")
            request = take(pipe,t["request_bytes"])
            reply = take(pipe,t["reply_bytes"])
            wire(request,reply,seq,t)
            raw = take(pipe,CHECKPOINT_BYTES)
            kv = kv_rows(raw)
            for key, data in (("request",request),("reply",reply),("checkpoints",raw),("kv",kv)):
                hashes[key].update(data)
            t.update(request_sha256=sha(request),reply_sha256=sha(reply),sha256=sha(raw),
                     kv_sha256=sha(kv),logits_sha256=sha(raw[-49152*4:]))
            compare(t, old["steps"][i], host["steps"][i], steps[-1]["end_ns"] if i else 0,
                    steps[-1]["top1"] if i else None)
            steps.append(t)
            if (i+1)%128 == 0:
                print(f"{rate} B/s  verified {i+1}/{count}", flush=True)
        for t in steps:
            require(sha(take(pipe,KV_BYTES)) == t["kv_sha256"], "old committed KV changed")
        require(not pipe.read(1) and proc.wait() == 0, "trailing bytes or simulator failed")
    totals = {k+"_sha256":v.hexdigest() for k,v in hashes.items()}
    if count == 512:
        require(totals["checkpoints_sha256"] == host["checkpoints_sha256"], "final checkpoint digest")
    return dict(header=header,layout_sha256=layout,steps=steps,**totals)


def write(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, sort_keys=True, allow_nan=False, separators=(",",":"))
        f.write("\n")
    return sha(path.read_bytes())


def run(args):
    host, prior = references(args.baseline)
    worker = args.engine.resolve(strict=True)
    spec = load_manifest(args.manifest, verify_image=True)
    require(spec["image"]["sha256"] == IMAGE,"wrong W4A8 image")
    image = (args.manifest.parent / spec["image"]["file"]).resolve(strict=True)
    root = args.output
    root.mkdir()
    reports = {}
    digests = {}
    for rate in RATES:
        data = capture(worker, image, args.positions, rate, host, prior[rate])
        if reports:
            first = reports[RATES[0]]["steps"]
            for a,b in zip(first,data["steps"],strict=True):
                for key in ("request_sha256","reply_sha256","sha256","kv_sha256"):
                    require(a[key] == b[key],f"link-dependent {key}")
        reports[rate] = data
        digests[str(rate)] = write(root / f"{rate}.json", data)
    report = dict(schema="siant-packed-w4-full-1",positions=args.positions,mode="Full",
                  hardware_verified=False,engine_sha256=sha(worker.read_bytes()),
                  image_sha256=IMAGE,source_sha256=C_SOURCE,baseline_sha256=TIMING,
                  result_sha256=digests)
    print(write(root/"index.json",report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("engine","manifest","baseline","output"):
        parser.add_argument("--"+field, type=Path, required=True)
    parser.add_argument("--positions", type=int, choices=(1,16,512), default=512)
    try:
        run(parser.parse_args())
    except (ValueError,OSError,struct.error,KeyError,TypeError) as exc:
        sys.exit(str(exc))
