#!/usr/bin/env python3
"""Publish a small, pinned view of the 12-point Timing study.

Publication always starts from six closed 512-position C sessions. A later
offline verification checks the retained reports and timing files against the
trusted view. It cannot repeat the original KV and numerical checks.
"""
from argparse import ArgumentParser, Namespace
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_stream_timing as bridge
import resume_accounting as acc
import resume_reference as ref
from review_generation import publish

REVISION = "f5277be95690e25094640a3f3a456d3558ae6075"
SCHEMA = "siant-stream-timing-view-v1"
ROUTES = tuple((f"canonical-{precision}", schedule)
               for precision in ("w4a8", "w8a8", "f32") for schedule in ("pipeline", "paired"))
COLUMNS = ("frames", "request_bytes", "reply_bytes")
need, equal = ref.need, acc.equal


def sessions(plan):
    equal(sorted(plan), ["schema", "sessions"], "plan fields")
    need(plan["schema"] == "siant-stream-plan-v1" and type(plan["sessions"]) is list, "plan format")
    selected = {}
    seen = set()
    for row in plan["sessions"]:
        equal(sorted(row), ["key", "origin_sha256", "schedule", "session"], "session keys")
        route = row["key"], row["schedule"]
        need(route in ROUTES and route not in selected, "unknown or repeated route")
        tag = row["session"]
        need(type(tag) is str and tag.isascii() and tag.isalnum() and len(tag) <= 64 and tag not in seen,
             "invalid or repeated session")
        seen.add(tag)
        acc.check_sha(row["origin_sha256"])
        selected[route] = row
    need(selected.keys() == set(ROUTES), "expected both schedules of the three base images")
    return selected


def project(name, host, report, digest, summary, rates):
    """Retain only labels, input IDs, work counts, durations and their bindings."""
    key = name, host["schedule"]
    need(key in ROUTES, "unsupported decoder")
    n = ref.LIMIT
    image = host["image_sha256"]
    bridge.expect(report, dict(schema="siant-stream-comparison-v1", timing_performs_sampling=False,
                  full_index_sha256=ref.INDEX, old_host_summary_sha256=acc.LONG, positions=n, pages=n//16,
                  hardware_verified=False, deployable=False, name=name, schedule=key[1], image_sha256=image,
                  timing_summary_sha256=summary, layout_sha256=host["layout_sha256"]), "comparison scope")
    live = report["session"]
    need(type(live) is dict, "comparison lacks the live C session")
    bridge.expect(live, dict(schema="siant-steady-review-v1", backend="c", full_context=True,
                  session_complete=True, restores=0, hardware_verified=False, timed=False, deployable=False,
                  full_index_sha256=ref.INDEX, name=name, image_sha256=image, schedule=key[1], interval=16,
                  positions=n, generated=n-4, verified_binary32=n*ref.ROW//4,
                  checkpoints_sha256=host["checkpoints_sha256"]), "continuous firmware scope")
    for doc, fields in ((live, ("report_sha256", "origin_sha256", "planner_sha256")),
                        (report, ("planner_sha256", "steps_sha256")),
                        (report["decode"], ("request_sha256", "replies_sha256"))):
        for field in fields:
            acc.check_sha(doc[field])
    equal([r[0] for r in rates], list(bridge.RATES), "expected both payload rates")
    expect_batches = [step["batches"] for step in host["steps"]]
    totals = report["decode"]
    equal(totals["frames"], sum(expect_batches), "work frames")
    need(len(expect_batches) == len(host["input_ids"]) == n, "expected 512 inputs and workloads")
    records = []
    for (rate, result_sha, trial, point), service in zip(rates, report["timing"], strict=True):
        bridge.expect(trial, dict(layout_sha256=host["layout_sha256"], request_sha256=totals["request_sha256"],
                      reply_sha256=totals["replies_sha256"]), "logical frame stream")
        bridge.expect(trial["header"], dict(data_Bps=rate, schedule=key[1], precision=host["precision"],
                      norm_policy="stream"), "replay header")
        rows = trial["steps"]
        equal([row["position"] for row in rows], list(range(n)), "position sequence")
        equal([row["input_id"] for row in rows], host["input_ids"], "stream inputs")
        equal([row["frames"] for row in rows], expect_batches, "per-step work")
        elapsed = []
        work = []
        start = 0
        for row in rows:
            equal(row["start_ns"], start, "noncontiguous replay")
            end = row["end_ns"]
            need(type(end) is int and start < end < 2**53, "time outside safe integer range")
            elapsed.append(end-start)
            work.append(dict(request_sha256=row["request_sha256"], reply_sha256=row["reply_sha256"],
                             **{k: row[k] for k in COLUMNS}))
            start = end
        equal(ref.digest(ref.encode(work)), report["steps_sha256"], "per-position wire record")
        for key_bytes in COLUMNS:
            equal(sum(step[key_bytes] for step in work), totals[key_bytes], key_bytes+" total")
        intervals = sorted(elapsed[5:])
        expected = dict(ttft_ns=sum(elapsed[:5]), replayed_selections=n-4,
                        tokens_per_second=507e9/sum(intervals), token_interval_median_ns=intervals[253],
                        token_interval_p95_ns=intervals[481])
        equal(trial["end"], dict(positions=n, ttft_ns=expected["ttft_ns"], sim_time_ns=start), "replay end")
        equal(service, dict(expected, result_sha256=result_sha, data_Bps=rate, sim_time_ns=start),
              "checked service")
        bridge.expect(point, expected, "summary metrics")
        records.append(dict(key=name, schedule=host["schedule"], data_Bps=rate, image_sha256=image,
                            request_sha256=trial["request_sha256"], reply_sha256=trial["reply_sha256"],
                            result_sha256=result_sha, comparison_sha256=digest, input_ids=host["input_ids"],
                            batches=expect_batches, elapsed_ns=elapsed))
    return records


def collect(args):
    create = args.output is not None
    destination = args.output if create else args.verify
    if create:
        need(args.view_sha256 is None and args.plan and args.sessions and args.build and args.seeds,
             "publication requires the plan, sessions, reference streams and locally trusted planner build")
        chosen = sessions(acc.read_document(args.plan))
        summary = args.summary_sha256
        acc.check_sha(summary)
        need(not os.path.lexists(destination), "choose a new review directory")
    else:
        need(not any((args.plan, args.sessions, args.build, args.seeds, args.summary_sha256)),
             "offline verification takes a pinned view and the two archives")
        acc.check_sha(args.view_sha256)
        need(destination.is_dir() and not destination.is_symlink(), "expected a retained review directory")
        published = acc.read_document(destination/"comparison.json", args.view_sha256)
        summary = published["timing_summary_sha256"]
        acc.check_sha(summary)
        need((destination/"checks").is_dir() and not (destination/"checks").is_symlink(), "comparison directory")

    runs, checks = [], {}
    planner = None
    old_planner = None
    for i, (name, schedule) in enumerate(ROUTES):
        host = acc.limits(args.runs, name, schedule)[1]
        filename = f"{name}-{schedule}.json"
        n, rates = bridge.timing_data(args.timing, summary, name, host)
        need(n == ref.LIMIT, "short experiment cannot be published")
        if create:
            row = chosen[name, schedule]
            info = bridge.execute(Namespace(case=name, schedule=schedule, runs=args.runs,
                 timing=args.timing, summary_sha256=summary, session=args.sessions/row["session"],
                 reference=args.seeds/name/"reference.bin", origin_sha256=row["origin_sha256"],
                 backend="c", suite=None, peer=None, peer_origin_sha256=None, build=args.build))
            stamp = ref.digest(ref.encode(info))
            checks[filename] = info
        else:
            stamp = published["runs"][2*i]["comparison_sha256"]
            acc.check_sha(stamp)
            info = acc.read_document(destination/"checks"/filename, stamp)
        records = project(name, host, info, stamp, summary, rates)
        if i == 0:
            planner, old_planner = info["planner_sha256"], info["session"]["planner_sha256"]
        equal([info["planner_sha256"], info["session"]["planner_sha256"]], [planner, old_planner],
              "mixed planner builds")
        runs.extend(records)
        print("checked", name, schedule, stamp, file=sys.stderr, flush=True)

    view = dict(schema=SCHEMA, revision=REVISION, full_sha256=ref.INDEX, timing_summary_sha256=summary,
                mode="timing", numeric=False, hardware_verified=False, deployable=False,
                norm_policy="stream", positions=ref.LIMIT, runs=runs)
    if not create:
        equal(view, published, "retained Timing view")
        return args.view_sha256
    folder = destination/"checks"
    destination.mkdir(parents=True)
    folder.mkdir()
    for name, info in checks.items():
        publish(folder/name, info)
    return publish(destination/"comparison.json", view)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for path in ("runs", "timing", "plan", "sessions", "seeds", "build"):
        parser.add_argument("--"+path, type=Path, required=path in ("runs", "timing"))
    parser.add_argument("--summary-sha256", help="approved summary.json from the independent Timing run")
    parser.add_argument("--view-sha256", help="approved digest of the retained comparison.json")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="full reconstruction, must be a new directory")
    mode.add_argument("--verify", type=Path, help="offline cross-check of an already approved view")
    args = parser.parse_args()
    try:
        print(collect(args))
    except (ValueError, OSError, KeyError, IndexError, TypeError) as error:
        parser.exit(1, f"Timing view failed: {error}\n")


if __name__ == "__main__":
    main()
