#!/usr/bin/env python3
"""Check two Full rates against each live, four-node C history.

Archive mode is independent of the emulator and model weights. Replay mode
also runs the C runtime on the first seven positions, regenerates both wire
streams for all 512 positions, and restores each older frame from the
candidate's records. Do not call a model timing a measured link rate.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent/"simulator")]
import wave_host as live
import wave as study
from check_packed_host import SOURCES as PACKED_SOURCES, same
from check_service_archive import digest, expect, need, read
from firmware_512 import file_hash

RATES = (52_000_000, 64_000_000)
SCOPE = dict(schema="siant-wave-review-v1", positions=512, generated=508, nodes=4,
             precisions=["w4a8", "w8a8"], rates=list(RATES), mode="Full", transport="host",
             synthetic_timing=True, hardware_verified=False, deployable=False)
PRIOR = {"w4a8": "c00bb81/packed-input", "w8a8": "8731d7d/full"}
MEMBERS = {f"{fmt}/{part}.json" for fmt in PRIOR for part in ("index", "host", *RATES)}
# Pins of the isolated runs. The live firmware and offline planner each saw
# the committed image. The latter ran again on a different branch.
LOCKED = {
    "w4a8": ("615c9aee3b65230c4a47151a387835afe4f6b98f18f0119ae8426f19a1439228",
             "9aae4d0edffb567b751295da2f6e4975b6b1c500a7c6648cf4cd2866e01921cb"),
    "w8a8": ("5f20b0063a8e286c83e313e5bb202a77360d5c492006d0082f347f8ed856009f",
             "263ce206207f92fe4254ead138b13c45d903a441c07f3749d2a79280a58fb8f5"),
}
# Hash the complete per-endpoint arrays in position order. These came from
# the *old* packed/norm planners as well as the independent C capture.
RECORDS = {
    "w4a8": "20b73a02ae9c418375b1195cdbd710aed6cb6970a711f79c149f5670c3d7fbc3",
    "w8a8": "56a306e251517de1a28542a051af020ea856053019cc19774d6b0d95ba7f97b2",
}
FULL = "5661c15cd9c8d82813ab88cea0e33edfff8d39d5733e35bbed577827be37346b"
FEEDBACK = "7b6654d6e6ddd45b6cfc0637254610fc2303f7a31a91c62131cf5c950e4b7a4f"
DRIVER = "8e43840a66f961d0836137009f8d5fb81c776dd5ac841b406740df521ae94b05"
PREVIOUS = {"w4a8": "97fe4c12dd7e4985e4a003a93bdf7a1b35bfcbcbfe3a82c17f275cf7fa1e877e",
            "w8a8": "ad565ec832be0d6ce7cc164c3e71efea18f1634008b3893882251d94921dd229"}
SOURCES = {**{k: v for k, v in PACKED_SOURCES.items() if k not in ("runner", "feedback")},
           "runner": "tests/integration/wave_host.py", "host": "tests/integration/firmware_512.py",
           "residuals": "tests/integration/norm_host.py", "recorder": "tests/integration/packed_host.py"}
# Base counts at p=0; each additional 128-position attention block adds
# 30 MCU frames, 150 MCU records and 60 Fabric frames on each KV owner.
COUNTS = {
    "w4a8": ((958, 654, 654, 503), (4037, 3399, 3399, 2888), (2006, 1398, 1398, 1007), 12),
    "w8a8": ((1077, 834, 834, 683), (3977, 3400, 3400, 2889), (2125, 1578, 1578, 1187), 8),
}
SAVED_NS = {"w4a8": (13966954, 14963048), "w8a8": (39112714, 40108808)}


def load_bundle(base, pin):
    need(base.is_dir() and not base.is_symlink(), "archive root")
    meta = json.loads(read(base/"index.json", pin))
    expect(meta, **SCOPE)
    files = meta["files"]
    need(set(meta) == set(SCOPE) | {"files"} and isinstance(files, dict)
         and set(files) == MEMBERS, "wrong inventory")
    items = list(base.rglob("*"))
    need(all(not f.is_symlink() for f in items) and
         {f.relative_to(base).as_posix() for f in items} == MEMBERS | set(PRIOR) | {"index.json"},
         "unexpected member")
    for fmt, pair in LOCKED.items():
        need((files[f"{fmt}/host.json"], files[f"{fmt}/index.json"]) == pair, "wrong source")
    contents = {k: json.loads(read(base/k, v)) for k, v in files.items()}
    for fmt in PRIOR:
        index = contents[f"{fmt}/index.json"]
        expect(index, result_sha256={str(r): files[f"{fmt}/{r}.json"] for r in RATES})
    return contents


def per_node(fmt, n):
    need(fmt in COUNTS and type(n) is int and 0 <= n < 512, "invalid position")
    m, records, fabric, peak = COUNTS[fmt]
    frames, words, uart = {}, {}, []
    for j in range(4):
        blocks = n//128 if j < 3 else 0
        ep, window = str(j), str(j+128)
        frames[ep] = m[j] + 30*blocks
        words[ep] = records[j] + 150*blocks
        frames[window] = words[window] = fabric[j] + 60*blocks
        uart.append(20*frames[ep] + 32*words[ep])
    return frames, words, uart, peak


def step(fmt, n, packet, numeric, row, old, prior, rate, start, last):
    frames, words, uart, peak = per_node(fmt, n)
    mcu = sum(frames[str(j)] for j in range(4))
    records = sum(words[str(j)] for j in range(4))
    batches = sum(frames.values())
    rx = sum(uart)
    need(all(type(v) is int for k, v in row.items() if not k.endswith("sha256")), "counter type")
    expect(row, position=n, frames=batches, mcu_frames=mcu, mcu_records=records,
           request_bytes=rx+52*(batches-mcu), reply_bytes=52*batches, record_peak=peak,
           uart_bytes=rx+52*mcu, saved_ns=SAVED_NS[fmt][RATES.index(rate)],
           base_request_sha256=old["request_sha256"], base_reply_sha256=old["reply_sha256"])
    expect(packet, position=n, by_endpoint=frames, frames=batches, mcu_frames=mcu,
           records=sum(words.values()), mcu_request_bytes=rx, peak=peak,
           requests_sha256=row["request_sha256"], replies_sha256=row["reply_sha256"],
           request_bytes=row["request_bytes"], reply_bytes=row["reply_bytes"], kv_sha256=row["kv_sha256"])
    endpoints = packet["endpoint_records"]
    need(set(endpoints) == set(words) and all(isinstance(v, list) and len(v) == 2 and
         type(v[0]) is int and v[0] == words[k] and isinstance(v[1], str) and len(v[1]) == 64
         for k, v in endpoints.items()), "endpoint records")
    expect(numeric, position=n, input_id=row["input_id"], batches=batches, sha256=row["sha256"],
           logits_sha256=row["logits_sha256"], top1=row["top1"], bytes=588288, checkpoints=333)
    checked = dict(row)
    study.compare(checked, old, prior, start, last, fmt == "w4a8")
    need(row == checked, "wrong saving or DDR attribution")
    return uart

def provenance(fmt, session, runs):
    original = runs/live.BASES[fmt][0]
    expect(session, schema="siant-wave-c-v1", timed=False, hardware_verified=False, deployable=False)
    required = {k+"_sha256": file_hash(ROOT/v) for k, v in SOURCES.items()}
    required.update(library_sha256=DRIVER, engine_sha256=FEEDBACK, previous_planner_sha256=PREVIOUS[fmt],
                    manifest_sha256=file_hash(original/"manifest.json"))
    need(same(required, session["provenance"]), "C build or source mismatch")


def totals(fmt, session, sim, old, rate):
    data, tx = session["host"], session["traffic"]
    work, packets, rows = tx["work"], tx["steps"], sim["steps"]
    fields = ("frames", "mcu_frames", "request_bytes", "mcu_request_bytes", "reply_bytes", "records")
    expect(work, **{k: sum(p[k] for p in packets) for k in fields})
    distribution = {ep: sum(p["by_endpoint"][ep] for p in packets) for ep in packets[0]["by_endpoint"]}
    expect(work, by_endpoint=distribution, peak=COUNTS[fmt][3],
           requests_sha256=sim["request_sha256"], replies_sha256=sim["reply_sha256"])
    expect(data, workload_by_endpoint=distribution, workload_batches=work["frames"],
           prefetch_bytes=data["load_bytes"], flush_bytes=data["store_bytes"],
           checkpoints=512*333, checkpoint_bytes=512*588288, frames=work["frames"]+16,
           **{k: sum(r[k] for r in rows) for k in ("load_bytes", "store_bytes", "dma_commits", "dma_segments")})
    expect(sim, header=old["header"], layout_sha256=data["layout_sha256"],
           checkpoints_sha256=data["checkpoints_sha256"], kv_sha256=tx["kv_sha256"])
    expect(sim["header"], precision=fmt, schedule="paired", data_Bps=rate, ddr_bytes=data["ddr_bytes"])
    expect(old, checkpoints_sha256=sim["checkpoints_sha256"], kv_sha256=sim["kv_sha256"])
    encoded = json.dumps([p["endpoint_records"] for p in packets], sort_keys=True, separators=(",", ":"))
    need(digest(encoded.encode("ascii")) == RECORDS[fmt], "endpoint order or digest")


def sources(runs, fmt):
    host, prior, source = study.base(fmt, runs/PRIOR[fmt], runs/"f5277be/timing")
    older = live.original(runs, fmt)
    return host, prior, source, older


def join(runs, fmt, session, index, sims, related):
    host, prior, source, older = related
    provenance(fmt, session, runs)
    expect(index, schema=study.SCHEMA, hardware_verified=False, mode="Full", precision=fmt,
           positions=512, engine_sha256=FULL, image_sha256=host["image_sha256"],
           original_index_sha256=source, baseline_sha256=study.norm.TIMING)
    expect(session["host"], precision=fmt, positions=512, image_sha256=index["image_sha256"])
    live.compare(session, older, 512)
    need(set(sims) == set(RATES) and set(index["intervals"]) == set(map(str, RATES)), "rate coverage")
    observed = None
    for rate in RATES:
        sim = sims[rate]
        need(len(sim["steps"]) == 512, "incomplete Full history")
        totals(fmt, session, sim, prior[rate], rate)
        combined = tuple(sim[k+"_sha256"] for k in study.OBSERVED)
        need(observed is None or observed == combined, "rate-dependent payload or numeric result")
        observed = combined
        by_node = [104]*4  # REPORT and RESET request on each MCU
        start, last = 0, None
        for n, row in enumerate(sim["steps"]):
            uart = step(fmt, n, session["traffic"]["steps"][n], session["host"]["steps"][n], row,
                        prior[rate]["steps"][n], host["steps"][n], rate, start, last)
            by_node = [total+part for total, part in zip(by_node, uart, strict=True)]
            start, last = row["end_ns"], row["top1"]
        expect(session["host"]["mcu_bytes"], received=sum(by_node), by_node=by_node,
               replies=session["traffic"]["work"]["mcu_frames"]+8, wraps=sum(n//2048 for n in by_node))
        need(same(index["intervals"][str(rate)], study.norm.intervals(sim["steps"], prior[rate]["steps"])),
             "bad TTFT, steady interval or block")
    return session["host"]["workload_batches"]


def frames(recorder, requests, replies):
    """Frame lengths are decoded from the work headers. No alignment padding."""
    offset = 0
    need(len(replies) % 52 == 0 and replies, "truncated replies")
    for i in range(0, len(replies), 52):
        need(len(requests)-offset >= 20, "short request")
        count = live.HEAD.unpack_from(requests, offset)[3]
        end = offset+20+32*count
        need(end <= len(requests), "short payload")
        recorder.pair(requests[offset:end], replies[i:i+52])
        offset = end
    need(offset == len(requests), "trailing requests")
    return recorder.finish()


def rebind(build, fmt, session, old, rate, sim):
    """Check a rebuilt planner by its emitted bytes, preserving the archived engine identity."""
    from wave_check import frames as stream
    checker = (build/"bin/siant-wave-check").resolve(strict=True)
    records = live.Records()
    seq = study.norm_check.sequence()
    hashes = {k: sha256() for k in ("request", "reply", "boundaries")}
    ids = session["host"]["input_ids"]
    for i, (row, part) in enumerate(zip(sim["steps"], stream(checker, fmt, rate, ids), strict=True)):
        req, rep, cuts = part
        rebuilt = frames(records, req, rep)
        need(same(rebuilt, session["traffic"]["steps"][i]["endpoint_records"]), "rebuilt endpoints")
        expect(row, **study.restore(req, cuts, seq, old["steps"][i], fmt == "w4a8"))
        for k, raw in zip(hashes, part, strict=True):
            need(row[k+"_sha256"] == digest(raw), f"rebuilt {k} at {i}")
            hashes[k].update(raw)
    for k, h in hashes.items():
        need(sim[k+"_sha256"] == h.hexdigest(), "rebuilt full "+k)


def smoke(build, fmt, measured, archived, old):
    live.compare(measured, old, 7)
    need(same(measured["host"]["steps"], archived["host"]["steps"][:7])
         and same(measured["traffic"]["steps"], archived["traffic"]["steps"][:7]),
         "fresh C prefix differs")
    # The old planners need at least 16 input IDs. They are offline witnesses
    # only. All seven live outputs have already been produced at this point.
    planner = build/"bin"/("siant-"+live.BASES[fmt][1]+"-check")
    live.crosscheck(planner, measured, old)

def controls(fmt, session, index, sims, related, runs):
    """Modify real, already decoded records, beyond the outer digest check."""
    _, prior, _, _ = related
    rows, packets = session["host"]["steps"], session["traffic"]["steps"]
    sim, other = sims.values()
    endpoint = packets[127]["endpoint_records"]
    interval = index["intervals"][str(RATES[1])]["steady"]
    trials = [
        (session, "timed", True), (session, "hardware_verified", True),
        (session["host"], "deployable", True), (session["host"], "precision", "f32"),
        (session["provenance"], "runner_sha256", "1"*64),
        (session["provenance"], "previous_planner_sha256", "2"*64),
        (session["host"]["mcu_bytes"], "wraps", 0), (session["host"], "dma_segments", 5),
        (session["traffic"]["work"], "request_bytes", 1),
        (session["traffic"]["work"], "replies_sha256", "0"*64),
        (rows[0], "position", False), (rows[4], "top1", -1), (rows[5], "input_id", -1),
        (rows[511], "sha256", "7"*64), (packets[200], "kv_sha256", "9"*64),
        (packets[5], "requests_sha256", "9"*64), (packets[129], "replies_sha256", "9"*64),
        (packets[1], "records", packets[1]["records"]+1),
        (packets[128], "by_endpoint", packets[127]["by_endpoint"]),
        (endpoint, "0", [endpoint["0"][0], endpoint["1"][1]]),
        (endpoint, "129", [endpoint["129"][0]+1, endpoint["129"][1]]),
        (index, "positions", 511), (index, "hardware_verified", True),
        (index, "original_index_sha256", "b"*64), (interval, "begin", 4),
        (sim, "steps", sim["steps"][:-1]), (sim, "layout_sha256", "0"*64),
        (sim["steps"][0], "start_ns", False), (sim["steps"][5], "end_ns", 1),
        (sim["steps"][16], "ddr_delta_ns", 13), (sim["steps"][31], "base_reply_sha256", "4"*64),
        (sim["steps"][128], "mcu_records", sim["steps"][127]["mcu_records"]),
        (sim["steps"][383], "uart_bytes", 1), (sim["steps"][511], "saved_ns", 0),
        (other["header"], "data_Bps", RATES[0]), (other, "boundaries_sha256", "8"*64),
        (other["steps"][6], "load_bytes", 2), (other["steps"][430], "request_sha256", "5"*64),
        (other["steps"][509], "critical_wait_ns", -1), (other["steps"][510], "top1", -1),
    ]
    if fmt == "w8a8":
        trials.extend([(packets[7], "independent_norms", 60), (packets[8], "source_sha256", "f"*64)])
    for target, key, changed in trials:
        actual = target[key]
        need(not same(actual, changed), "unchanged mutation "+key)
        target[key] = changed
        try:
            join(runs, fmt, session, index, sims, related)
        except ValueError:
            pass
        else:
            raise ValueError("accepted altered "+key)
        finally:
            target[key] = actual
    # Verify again after restoring the structures.
    join(runs, fmt, session, index, sims, related)
    return len(trials)


def main():
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("runs", "bundle"):
        cli.add_argument("--"+key, type=Path, required=True)
    cli.add_argument("--sha256", required=True)
    cli.add_argument("--negative", action="store_true")
    cli.add_argument("--build", type=Path)
    cli.add_argument("--models", type=Path)
    args = cli.parse_args()
    if bool(args.build) != bool(args.models):
        cli.error("--build and --models must be used together")
    measured = {}
    if args.build:
        for fmt in PRIOR:
            measured[fmt] = live.live(args.build, args.models/fmt/"manifest.json", 7)
    bundle = load_bundle(args.bundle, args.sha256)
    for fmt in PRIOR:
        session, index = (bundle[f"{fmt}/{x}.json"] for x in ("host", "index"))
        sims = {r: bundle[f"{fmt}/{r}.json"] for r in RATES}
        related = sources(args.runs, fmt)
        audit = (fmt, session, index, sims, related)
        count = join(args.runs, *audit)
        rejected = controls(*audit, args.runs) if args.negative else 0
        if args.build:
            smoke(args.build, fmt, measured[fmt], session, related[3])
            for rate in RATES:
                rebind(args.build, fmt, session, related[1][rate], rate, sims[rate])
        print(json.dumps(dict(archive_valid=True, precision=fmt, batches=count,
                              added_uart_bytes=4*72*512*live.BASES[fmt][2],
                              mutations_rejected=rejected, positions=512, rates=list(RATES),
                              replay=bool(args.build), new_c_positions=7 if args.build else 0,
                              hardware_verified=False, deployable=False)), flush=True)


if __name__ == "__main__":
    main()
