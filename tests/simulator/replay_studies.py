#!/usr/bin/env python3
"""Reproduce two frozen test-only studies without modifying their workers.

The W8A8 experiment repeats Full for 16 positions. The W4A8 check binds only
the static graph and the encoded successful wire stream, with no inference.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zlib

import norm_check as gate
import norm_reuse as norm
import packed
from packed import require, sha, verified

W8 = "933480c590280ca634bb9e29bc9aa2d3f373cf80aebd180e0a23e475581043f3"
W4 = "0818ad751085fb28af2925bbb363c4f88057df2b2ff69a7a65de52349a19197f"
BINDING = "0d78cc82a657d8ff9d43a51f153687881f6f0415be45f71e3da279bb207d41b0"
# Canonicalized rows only. The ELF hashes in the first short run necessarily
# differ after adding these dedicated CMake targets and scope guards.
SHORT = {
    ("B", 52000000): "c5e2963f5dc8b19cdc651d73012f6bd136c79604601f00a02e36ceabb9919a9b",
    ("B", 64000000): "32fb02014787178d413f0cc312a66d4a9323872e25e9e98399b89d84b8c931d5",
    ("AB", 52000000): "0e374f6ddd5ce51b0503ffab48297d7c9fbdb960c7edc9598b8422578931519e",
    ("AB", 64000000): "f0d6a91397a0d4fb24d1618873afc690f7bdc454d95fc8ef163b848026b2f6c4",
}
LIMIT = 16


def crc_frame(payload):
    return payload + packed.CRC.pack(zlib.crc32(payload))


def undo_sync(request, before):
    """Restore the first DMA event and WAIT, including success response counts."""
    recovered = bytearray()
    replies = hashlib.sha256()
    changes = [0]*4
    offset = 0
    while offset < len(request):
        tag, ep, n, epoch, seq = packed.HEADER.unpack_from(request, offset)
        end = offset+16+32*n
        body = bytearray(request[offset+16:end])
        if n == 3 and body[::32] == bytes((0x10, 0x10, 0x2A)):
            require(ep < 4 and norm.U32.unpack_from(body, 52)[0] == 0, "unexpected LOAD")
            body[32] = 0x14
            norm.U32.pack_into(body, 52, 1)
            body.extend(norm.command(4, 1))
            n += 1
            changes[ep] += 1
        recovered.extend(crc_frame(packed.HEADER.pack(tag, ep, n, epoch, seq)+body))
        replies.update(crc_frame(packed.RESULT.pack(b"SA\x00\x01\x81", ep, 1, epoch, seq, 0, 65535, n)))
        offset = end+4
    require(changes == [121]*4 and offset == len(request), "wrong first transfer count")
    require(sha(recovered) == before["request_sha256"] and
            replies.hexdigest() == before["reply_sha256"], "recovered frames differ from starting plan")
    return recovered


def run_short(engine, image, rate, host, start, prior, variant):
    seq = gate.sequence()
    rows = []
    with tempfile.TemporaryDirectory() as cwd, subprocess.Popen(
            [engine, str(rate), str(LIMIT), image], cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE) as proc:
        stream = proc.stdout
        require(json.loads(stream.readline(4096)) == start["header"] and
                sha(Path(cwd, "layout.json").read_bytes()) == host["layout_sha256"], "changed layout")
        for p in range(LIMIT):
            row = json.loads(stream.readline(4096))
            ref, old = host["steps"][p], start["steps"][p]
            require(row["position"] == p and all(type(x) is int and x >= 0 for x in row.values()),
                    "invalid step counters")
            req = packed.take(stream, row["request_bytes"])
            rep = packed.take(stream, row["reply_bytes"])
            packed.wire(req, rep, seq, row)
            recovered = undo_sync(req, old)
            if variant == "AB":
                norm.restore(recovered, prior["steps"][p])
            values = packed.take(stream, packed.CHECKPOINT_BYTES)
            expected = packed.PROMPT[p] if p < len(packed.PROMPT) else rows[-1]["top1"]
            require(row["input_id"] == ref["input_id"] == expected and row["top1"] == ref["top1"],
                    "unexpected greedy feedback")
            require(sha(values) == ref["sha256"] and sha(values[-49152*4:]) == ref["logits_sha256"],
                    "numeric mismatch")
            require(row["start_ns"] == (rows[-1]["end_ns"] if rows else 0), "broken clock")
            for key in ("frames", "macs", "load_bytes", "store_bytes", "kv_read_bytes", "kv_write_bytes",
                        "host_read_ns", "dma_commits", "dma_segments", "reply_bytes"):
                require(row[key] == old[key], "changed "+key)
            require(old["request_bytes"]-row["request_bytes"] == 4*121*32 and row["waits"] == 2220-4*121,
                    "unexpected transfer savings")
            saved = (old["end_ns"]-old["start_ns"])-(row["end_ns"]-row["start_ns"])
            require(saved == 91*(106667-11177)+30*(106667-29639), "unexpected critical delta")
            row.update(request_sha256=sha(req), reply_sha256=sha(rep), sha256=sha(values),
                       kv_sha256=sha(packed.kv_rows(values)), saved_ns=saved)
            rows.append(row)
        for row in rows:
            require(sha(packed.take(stream, packed.KV_BYTES)) == row["kv_sha256"], "overwritten KV")
        require(not stream.read(1) and proc.wait(timeout=30) == 0, "trailing data or failed probe")
    digest = sha(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii"))
    require(digest == SHORT[variant, rate], "changed frozen short-run counters or digests")
    return rows


def check_packed(engine, rate, archive, host, binding):
    seq, frames = gate.sequence(), 0
    req_hash, reply_hash = hashlib.sha256(), hashlib.sha256()
    steps = archive["steps"]
    require(len(steps) == len(host["steps"]) == 512, "wrong packed length")
    pairs = gate.stream(engine, rate, host["input_ids"])
    for p, (row, (req, rep)) in enumerate(zip(steps, pairs, strict=True)):
        ref = host["steps"][p]
        require(row["position"] == p and all(row[k] == ref[k] for k in
                ("input_id", "top1", "sha256", "logits_sha256")), "changed W4A8 input or archive")
        packed.wire(req, rep, seq, row)
        require(len(req) == row["request_bytes"] and len(rep) == row["reply_bytes"] and
                sha(req) == row["request_sha256"] and sha(rep) == row["reply_sha256"],
                f"position {p} packed stream mismatch")
        frames += row["frames"]
        req_hash.update(req)
        reply_hash.update(rep)
    totals = dict(frames=frames, positions=len(steps), request_sha256=req_hash.hexdigest(),
                  expected_reply_sha256=reply_hash.hexdigest())
    require(totals == binding and req_hash.hexdigest() == archive["request_sha256"] and
            reply_hash.hexdigest() == archive["reply_sha256"], "bad W4A8 binding")
    return totals


def run(args):
    host, prior = norm.references(args.baseline)
    w4_host, _ = packed.references(args.baseline)
    spec = norm.load_manifest(args.manifest, verify_image=True)
    require(spec["image"]["sha256"] == norm.IMAGE, "wrong canonical W8A8 image")
    image = (args.manifest.parent / spec["image"]["file"]).resolve(strict=True)
    w8 = verified(args.norm_full/"index.json", W8)
    w4 = verified(args.packed_full/"index.json", W4)
    binding = verified(args.packed_full/"binding.json", BINDING)["binding"]["cases"]
    workers = {"A": "siant-norm-run", "B": "siant-sync-probe", "AB": "siant-norm-sync-probe",
               "preflight": "siant-packed-preflight"}
    binary = {key: (args.bin/value).resolve(strict=True) for key, value in workers.items()}
    hashes = {k: sha(v.read_bytes()) for k, v in binary.items()}
    out = args.output
    out.mkdir()
    results = {}
    for rate in packed.RATES:
        filename = f"{rate}.json"
        frozen = verified(args.norm_full/filename, w8["result_sha256"][str(rate)])
        original = prior[rate]
        a = norm.capture(binary["A"], image, LIMIT, rate, host, original)
        require(a["steps"] == frozen["steps"][:LIMIT], "changed 16-position A prefix")
        variants = {"A": a["steps"]}
        for variant, start in (("B", original), ("AB", a)):
            variants[variant] = run_short(binary[variant], image, rate, host, start, original, variant)
        print(rate, "W8A8 Full A, B and AB matched", flush=True)
        old = verified(args.packed_full/filename, w4["result_sha256"][str(rate)])
        graph = check_packed(binary["preflight"], rate, old, w4_host, binding[str(rate)])
        print(rate, "W4A8 preflight matched", graph["frames"], flush=True)
        intervals = {k: norm.intervals(rows, original["steps"]) for k, rows in variants.items()}
        results[filename] = packed.write(out/filename, dict(rate=rate, packed_static=graph,
            w8_full=variants, intervals_vs_original=intervals))
    require(hashes == {k: sha(v.read_bytes()) for k, v in binary.items()}, "changed executables")
    index = dict(schema="siant-replay-studies-1", hardware_verified=False, engines_sha256=hashes,
                 norm_index_sha256=W8, packed_index_sha256=W4, packed_binding_sha256=BINDING,
                 w8_image_sha256=norm.IMAGE, baseline_sha256=norm.TIMING, result_sha256=results)
    print(packed.write(out/"index.json", index))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("bin", "baseline", "manifest", "norm-full", "packed-full", "output"):
        parser.add_argument("--"+flag, required=True, type=Path)
    try:
        run(parser.parse_args())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"replay studies: {exc}\n")
