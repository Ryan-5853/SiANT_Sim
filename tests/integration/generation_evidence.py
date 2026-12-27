#!/usr/bin/env python3
"""Keep the reviewed JSON transcripts together, without binary model inputs.

Use *after* review_generation.py. This reader checks the retained reports and
frame receipts. It never executes a planner, loads an ELF, opens a device, or
recertifies the large numerical and KV files omitted from the portable copy.
"""
from argparse import ArgumentParser
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_resume as segment
import check_steady as live
import generation_wire as wire
import resume_accounting as acc
import resume_reference as ref
import review_generation as review

need, equal = ref.need, acc.equal
SCOPE = dict(schema="siant-generation-evidence-v1", **review.SCOPE,
             raw_checkpoints_included=False, raw_kv_included=False, full_sha256=ref.INDEX)


def metadata(name, full, at, hashes):
    equal(sorted(hashes), sorted(ref.MATRICES), "KV matrices")
    for value in hashes.values():
        acc.check_sha(value)
    if at == 0:
        equal(hashes, dict.fromkeys(ref.MATRICES, live.EMPTY), "empty cache")
    if at == ref.LIMIT:
        return None
    packet = dict(schema="siant-kv-prefix-v1", name=name, past=at, input_id=full["input_ids"][at],
                  image_sha256=full["image_sha256"], sha256=hashes)
    return ref.digest(ref.encode(packet))


class Reports:
    """All filenames are derived from validated plan entries and local constants."""
    def __init__(self, cases, sessions, destination=None):
        self.cases, self.sessions = cases, sessions
        self.destination = destination
        self.files = {}
        self.caches = {}
        self.blocks = {}

    def read(self, kind, *parts):
        parent = self.cases if kind == "cases" else self.sessions
        need(parent.is_dir() and not parent.is_symlink(), "expected a direct data root")
        for part in parts[:-1]:
            parent = parent/part
            need(parent.is_dir() and not parent.is_symlink(), "expected direct report directory")
        path = parent/parts[-1]
        doc = acc.read_document(path)
        raw = ref.encode(doc)
        need(ref.exact_file(path, len(raw)) == raw, "noncanonical firmware record")
        tag = Path(kind, *parts).as_posix()
        digest = ref.digest(raw)
        if self.destination and tag not in self.files:
            target = self.destination/tag
            target.parent.mkdir(parents=True, exist_ok=True)
            equal(review.publish(target, doc), digest, "copy changed")
        equal(self.files.setdefault(tag, digest), digest, "inconsistent report")
        return doc, digest

    def check_block(self, doc, name, full, at, count):
        end = at+count
        block = doc["checkpoints_sha256"]
        acc.check_sha(block)
        equal(self.blocks.setdefault((name, at, count), block), block, "same readback across routes")
        if count == 1:
            equal(block, full["steps"][at]["sha256"], "one-step raw bytes")
        for side, pos in (("initial", at), ("final", end)):
            kv = doc[side+"_kv_sha256"]
            equal(self.caches.setdefault((name, pos), kv), kv, "cache seam across routes")
        prefix = metadata(name, full, at, doc["initial_kv_sha256"])
        successor = metadata(name, full, end, doc["final_kv_sha256"])
        equal(doc["next_metadata_sha256"], successor, "successor packet")
        return dict(input_sha256=prefix, next_sha256=successor, checkpoints_sha256=block,
                    steps=full["steps"][at:end])


class Receipts:
    def __init__(self, receipt, stamp):
        self.traces = receipt["traces"]
        self.planners = receipt["planners"]
        self.seen = set()
        self.used = set()
        equal(receipt, dict(schema="siant-hal-wire-review-v1", review_sha256=stamp, **review.SCOPE,
                            full_sha256=ref.INDEX, numerical_run=False, planners=self.planners,
                            traces=self.traces), "wire receipt")

    def match(self, old, name, start, count, interval=0):
        kind = "steady" if interval else "resume"
        key = f"{name}/{old['schedule']}/{kind}/{start}/{count}/{interval}"
        acc.check_sha(self.planners[kind])
        self.used.add(kind)
        self.seen.add(key)
        record = self.traces[key]
        pages = record["pages"]
        expected = dict(image_sha256=old["image_sha256"], layout_sha256=old["layout_sha256"], pages=pages,
                        inputs_sha256=ref.digest(ref.encode(old["input_ids"][start:start+count])))
        equal(record, expected, "wire inputs")
        need(type(pages) is list and len(pages) == (count//interval if interval else 1), "wire page count")
        expected_fields = {"past", "count", "traffic", "sequences", "requests_sha256", "replies_sha256"}
        for i, page in enumerate(pages):
            need(type(page) is dict and set(page) == expected_fields, "wire page fields")
            equal([page["past"], page["count"]], [start+i*interval, interval or count], "wire boundaries")
        return pages

    def finish(self):
        need(self.seen == set(self.traces) and self.used == set(self.planners), "extra wire records")


def bounded(book, receipts, name, plan, ctx, suite):
    full, old, _, images = ctx
    schedule, rx = old["schedule"], plan["rx"]
    mode = plan.get("mmio", "hooks")
    previous = {}
    for at, count in plan["spans"]:
        page, = receipts.match(old, name, at, count)
        pair = []
        for backend, method in (("c", "hooks"), (f"rx{rx}", mode)):
            folder = review.path_for(book.cases, name, schedule, backend, method)
            doc, stamp = book.read("cases", folder.name, f"{at:03d}-{count:02d}", "report.json")
            details = book.check_block(doc, name, full, at, count)
            segment.verify(doc, name, schedule, backend, at, count, suite, ctx, details,
                           doc["initial_kv_sha256"], doc["final_kv_sha256"], method)
            wire.compare(page, doc)
            identity = doc["runtime_sha256"], doc["planner_sha256"]
            equal(previous.setdefault(backend, identity), identity, "mixed builds")
            pair.append(doc)
        segment.compare(*pair)
        traffic = doc["traffic"]
        seq = {str(i): sum(traffic[k]["by_endpoint"][str(i)].get("frames", 0) for k in ("restore", "decode"))
               for i in wire.ROUTES}
        equal(page["sequences"], seq, "restored endpoint sequence")
        item = review.source_record(full, old, images, rx, name, at, count, "segment", stamp,
                                    doc["metadata_sha256"], traffic["restore"]["frames"],
                                    traffic["decode"]["frames"], traffic["decode"]["mcu_frames"])
        yield dict(item, mmio=mode)


def session(book, receipts, name, ctx, backend, tag, origin_pin, suite):
    full, old, short, _ = ctx
    _, origin_stamp = book.read("sessions", tag, "origin.json")
    equal(origin_stamp, origin_pin, "session origin")
    cfg, origin, base = live.origin(book.sessions/tag, origin_pin, ctx, backend, name)
    n, interval = cfg["positions"], cfg["interval"]
    need(n == ref.LIMIT, "incomplete continuous session")
    pages = receipts.match(old, name, 0, n, interval)
    rows, traces, previous = [], [], None
    first = dict.fromkeys(ref.MATRICES, live.EMPTY)
    for i, page in zip(range(0, n, interval), pages, strict=True):
        end = i+interval
        folder = f"through-{end-1:03d}"
        snap, stamp = book.read("sessions", tag, folder, "report.json")
        info = book.check_block(snap, name, full, i, interval)
        stats = snap["cumulative"]
        checks = stats["checkpoints_sha256"]
        if i == 0:
            equal(checks, info["checkpoints_sha256"], "initial readback")
        acc.confirmation(snap["traffic"], old, short, i, interval, steady=True)
        previous = live.cumulative(stats, end, ctx, base, origin, suite, checks, previous)
        final = snap["final_kv_sha256"]
        emitted = [s["top1"] for s in info["steps"] if s["position"] >= len(ref.PROMPT)-1]
        live.snapshot(snap, base, ctx, i, interval, first, final, info["next_sha256"], emitted,
                      info["checkpoints_sha256"])
        wire.compare(page, snap)
        traces.append(dict(traffic=snap["traffic"], cumulative=checks, readback=info["checkpoints_sha256"]))
        rows.append(dict(folder=folder, past=i, count=interval, report_sha256=stamp))
        first = final
    report, stamp = book.read("sessions", tag, "report.json")
    live.closed_report(report, base, origin, cfg, full, n, full["generated_ids"], old["steps"], rows, stats,
                       first, full["checkpoints_sha256"])
    return report, stamp, (origin["planner_sha256"], traces)


def replay(document, record, receipt, book, runs, suite):
    stamp = ref.digest(ref.encode(record))
    receipts = Receipts(receipt, stamp)
    verified = []
    for (name, schedule), routes in sorted(review.plan(document).items()):
        ctx = acc.limits(runs, name, schedule)
        full, old, _, images = ctx
        for kind, rx, row in sorted(routes):
            if kind == "segment":
                verified.extend(bounded(book, receipts, name, row, ctx, suite))
                continue
            _, _, host = session(book, receipts, name, ctx, "c", row["peer"], row["peer_origin_sha256"], None)
            arm, pin, trace = session(book, receipts, name, ctx, f"rx{rx}", row["session"],
                                      row["origin_sha256"], suite)
            equal(host, trace, "continuous C vs M7")
            total = arm["cumulative"]
            item = review.source_record(full, old, images, rx, name, 0, ref.LIMIT, kind, pin, None, 0,
                                        total["batches"], total["observations"]["arm_frames"]-8)
            verified.append(dict(item, mmio=arm["mmio"]))
    receipts.finish()
    equal(record, dict(**review.SCOPE, schema=review.SCHEMA, revision=review.REVISION, complete=True,
                       full_sha256=ref.INDEX, runs=verified), "review content")
    return dict(SCOPE, review_sha256=stamp, wire_sha256=ref.digest(ref.encode(receipt)),
                plan=document, files=book.files)


def verify(folder, pin, runs, suite):
    acc.check_sha(pin)
    need(folder.is_dir() and not folder.is_symlink(), "direct archive directory")
    index = acc.read_document(folder/"index.json", pin)
    record = acc.read_document(folder/"review.json", index["review_sha256"])
    receipt = acc.read_document(folder/"wire.json", index["wire_sha256"])
    book = Reports(folder/"cases", folder/"sessions")
    expected = replay(index["plan"], record, receipt, book, runs, suite)
    equal(index, expected, "portable inventory")
    names = set()
    for path in folder.rglob("*"):
        need(not path.is_symlink() and (path.is_dir() or path.is_file()), "nonregular archive member")
        if path.is_file():
            names.add(path.relative_to(folder).as_posix())
    need(names == {"index.json", "review.json", "wire.json", *book.files}, "extra or missing archive member")
    return len(book.files), len(record["runs"])


def main():
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("runs", "suite", "source", "cases", "sessions"):
        cli.add_argument("--"+field, required=field in ("runs", "suite"), type=Path)
    for field in ("review", "wire", "index"):
        cli.add_argument("--"+field+"-sha256")
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--verify", type=Path)
    args = cli.parse_args()
    output, pin = args.verify, args.index_sha256
    inputs = [args.source, args.cases, args.sessions, args.review_sha256, args.wire_sha256]
    if args.output:
        need(all(inputs) and pin is None, "expected source folder with pinned review and wire, cases and sessions")
        output = args.output
        acc.check_sha(args.review_sha256)
        acc.check_sha(args.wire_sha256)
        record = acc.read_document(args.source/"review.json", args.review_sha256)
        receipt = acc.read_document(args.source/"wire.json", args.wire_sha256)
        plan = acc.read_document(args.source/"plan.json")
        output.mkdir()
        book = Reports(args.cases, args.sessions, output)
        index = replay(plan, record, receipt, book, args.runs, args.suite)
        equal(review.publish(output/"review.json", record), args.review_sha256, "review file changed")
        equal(review.publish(output/"wire.json", receipt), args.wire_sha256, "wire file changed")
        pin = review.publish(output/"index.json", index)
    else:
        need(not any(x is not None for x in inputs), "unexpected archive option")
    count, samples = verify(output, pin, args.runs, args.suite)
    print(f"{pin}  {count} transcripts, {samples} reviewed runs, JSON evidence only")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, IndexError, KeyError, OSError) as exc:
        sys.exit("generation evidence: "+str(exc))
