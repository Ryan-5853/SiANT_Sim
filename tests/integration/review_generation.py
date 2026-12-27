#!/usr/bin/env python3
"""Turn an explicit acceptance plan into the optional, read-only HAL review.

All records are re-derived from live outputs, raw checkpoint and KV bytes,
the frozen Full stream, the old host archive, and two firmware paths. Never
discover coverage from whatever files happen to be present after a run.
"""
import argparse
from collections import defaultdict
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_resume as resume
import check_steady as steady
import resume_accounting as acc
import resume_reference as ref
import generation_wire as wire

REVISION = "d9387a005d8565e5448cb9ccab3fb05f0cec44b8"
SCHEMA = "siant-hal-segments-review-v1"
SCOPE = dict(hardware_verified=False, deployable=False, timed=False)
require = ref.need


def spans(items):
    """Validate literal coordinates before constructing any filenames."""
    require(type(items) is list and items, "empty schedule")
    result = []
    for pair in items:
        require(type(pair) is list and len(pair) == 2, "expected [past, count]")
        past, n = pair
        ref.interval(past, n)
        result.append((past, n))
    require(len(result) == len(set(result)), "duplicate interval")
    return sorted(result)


def plan(doc):
    require(type(doc) is dict and set(doc) == {"schema", "revision", "segments", "sessions"}
            and doc["schema"] == "siant-hal-review-plan-v1" and doc["revision"] == REVISION,
            "unexpected review plan")
    groups = defaultdict(list)
    seen = set()
    counts = defaultdict(int)
    for field, kind in (("segments", "segment"), ("sessions", "continuous")):
        require(type(doc[field]) is list, "expected a list of scheduled runs")
        for row in doc[field]:
            extra = {"spans"} if kind == "segment" else {"session", "origin_sha256", "peer", "peer_origin_sha256"}
            require(type(row) is dict, "expected a run object")
            if kind == "segment" and "mmio" in row:
                extra.add("mmio")
                require(row["mmio"] in ("hooks", "pages", "audit"), "unknown peripheral model")
            require(set(row) == {"key", "schedule", "rx"} | extra, "unexpected run")
            name, schedule, rx = row["key"], row["schedule"], row["rx"]
            require(name in ref.NAMES and schedule in ("paired", "pipeline")
                    and type(rx) is int and rx in (0, 2), "bad key, schedule or UART")
            route = name, schedule, rx, kind
            require(route not in seen, "repeated route")
            seen.add(route)
            if kind == "segment":
                selection = spans(row["spans"])
                counts[name] += len(selection)
                row = dict(row, spans=selection)
            else:
                for key in ("session", "peer"):
                    tag = row[key]
                    require(isinstance(tag, str) and tag.isascii() and tag.isalnum() and len(tag) <= 64, "bad folder")
                require(row["session"] != row["peer"], "C and M7 require different folders")
                acc.check_sha(row["origin_sha256"])
                acc.check_sha(row["peer_origin_sha256"])
                counts[name] += 1
            groups[name, schedule].append((kind, rx, row))
    require(seen and all(n <= 512 for n in counts.values()), "empty or oversized review")
    return groups


def source_record(full, old, images, rx, name, start, count, kind, report_digest, prefix, restore, batches, frames):
    rows = old["steps"][start:start+count]
    require(len(rows) == count and sum(v["batches"] for v in rows) == batches
            and type(frames) is int and 0 < frames < batches, "frame budget")
    acc.check_sha(report_digest)
    if kind == "continuous":
        require(start == 0 and count == ref.LIMIT and prefix is None, "incomplete live session")
    else:
        require(kind == "segment", "unknown run kind")
        ref.interval(start, count)
        acc.check_sha(prefix)
    acc.equal(restore, 900*((start+127)//128), "prefix transfer count")
    digest = sha256()
    for step in full["steps"][start:start+count]:
        digest.update(bytes.fromhex(step["sha256"]))
    return dict(key=name, schedule=old["schedule"], rx=rx, kind=kind, first=start, last=start+count-1,
                image_sha256=full["image_sha256"], elf_sha256=images[str(rx)]["elf_sha256"],
                report_sha256=report_digest, restore_sha256=prefix, restore_frames=restore,
                steps_sha256=digest.hexdigest(), workload_batches=batches, mcu_frames=frames)


def merged_history(intervals):
    """Connect adjacent endpoints only. Never convert a chain into a live session."""
    inputs, outputs = {}, {}
    for entry in intervals:
        first, end = entry["past"], entry["past"]+entry["count"]
        before = entry["metadata_sha256"], entry["initial_kv_sha256"]
        after = entry["next_metadata_sha256"], entry["final_kv_sha256"]
        acc.equal(before, inputs.setdefault(first, before), "conflicting starts")
        acc.equal(after, outputs.setdefault(end, after), "conflicting ends")
        require((after[0] is None) == (end == ref.LIMIT), "missing or overflowed next packet")
    for at in inputs.keys() & outputs.keys():
        acc.equal(inputs[at], outputs[at], f"packet seam at position {at}")


def path_for(cases, name, schedule, backend, mode):
    require(backend in ("c", "rx0", "rx2") and mode in ("hooks", "audit", "pages"), "transport or MMIO")
    require(mode == "hooks" or backend != "c", "C does not use emulated MMIO")
    suffix = "" if mode == "hooks" else "-"+mode
    return cases/f"{name}-{schedule}-{backend}{suffix}"


def segments(raw, name, schedule, rx, ctx, seeds, cases, suite, pairs, replay, mmio="hooks"):
    full, old, _, images = ctx
    records = []
    runtime = None
    for past, length in pairs:
        leaf = f"{past:03d}-{length:02d}"
        prefix = seeds/name/f"seed-{past}"
        peer = cases/f"{name}-{schedule}-c"/leaf
        target = path_for(cases, name, schedule, f"rx{rx}", mmio)/leaf
        doc = resume.check(raw, name, schedule, f"rx{rx}", past, length, prefix, target, ctx, suite, peer, mmio)
        expected, = replay.pages(old, name, past, length)
        wire.compare(expected, doc)
        identity = doc["runtime_sha256"], doc["planner_sha256"]
        if runtime is None:
            runtime = identity
        acc.equal(identity, runtime, "mixed firmware builds")
        traffic = doc["traffic"]
        report_digest = ref.digest(ref.encode(doc))
        records.append(doc)
        row = source_record(full, old, images, rx, name, past, length, "segment", report_digest,
                            doc["metadata_sha256"], traffic["restore"]["frames"],
                            traffic["decode"]["frames"], traffic["decode"]["mcu_frames"])
        yield dict(row, mmio=mmio)
    merged_history(records)


def continuous(raw, name, rx, ctx, folder, suite, row, replay):
    full, old, _, images = ctx
    info = steady.audit(raw, name, f"rx{rx}", ctx, folder/row["session"], row["origin_sha256"], suite,
                        folder/row["peer"], row["peer_origin_sha256"])
    require(info["session_complete"] and info["full_context"] and info["restores"] == 0, "open session")
    expected = replay.pages(old, name, 0, info["positions"], info["interval"])
    for page, snap in zip(expected, info["snapshots"], strict=True):
        path = folder/row["session"]/snap["folder"]/"report.json"
        wire.compare(page, acc.read_document(path, snap["report_sha256"]))
    running = info["cumulative"]
    item = source_record(full, old, images, rx, name, 0, info["positions"], "continuous",
                         info["report_sha256"], None, 0, running["batches"], running["observations"]["arm_frames"]-8)
    return dict(item, mmio=info["mmio"])


def review(document, runs, seeds, cases, sessions, suite, replay):
    selected = plan(document)
    verified = []
    for (name, schedule), routes in sorted(selected.items()):
        ctx = acc.limits(runs, name, schedule)
        with ref.reference(seeds/name/"reference.bin", ctx[0]) as raw:
            for kind, rx, row in sorted(routes):
                if kind == "continuous":
                    verified.append(continuous(raw, name, rx, ctx, sessions, suite, row, replay))
                else:
                    verified.extend(segments(raw, name, schedule, rx, ctx, seeds, cases, suite, row["spans"], replay,
                                             row.get("mmio", "hooks")))
    return dict(SCOPE, schema=SCHEMA, revision=REVISION, full_sha256=ref.INDEX, complete=True, runs=verified)


def publish(path, doc):
    data = ref.encode(doc)
    require(len(data) <= 8 << 20, "too large for the viewer")
    with TemporaryDirectory(dir=path.parent) as temp:
        target = Path(temp)/"review.json"
        with target.open("xb") as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.link(target, path)
    require(ref.exact_file(path, len(data)) == data, "publication changed")
    return ref.digest(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for x in ("runs", "seeds", "cases", "sessions", "suite", "plan", "output", "build"):
        parser.add_argument("--"+x, required=True, type=Path)
    parser.add_argument("--wire-output", type=Path, help="also save independently reconstructed frame digests")
    args = parser.parse_args()
    require(not os.path.lexists(args.output), "existing review")
    if args.wire_output:
        require(not os.path.lexists(args.wire_output) and args.wire_output.resolve() != args.output.resolve(),
                "expected distinct, new review and wire output files")
    replay = wire.Replay(args.build)
    doc = review(acc.read_document(args.plan), args.runs, args.seeds, args.cases, args.sessions, args.suite, replay)
    if args.wire_output:
        print(publish(args.wire_output, replay.receipt(doc)), len(replay.traces), args.wire_output)
    print(publish(args.output, doc), len(doc["runs"]), args.output)


if __name__ == "__main__":
    main()
