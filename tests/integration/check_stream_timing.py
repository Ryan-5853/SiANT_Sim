#!/usr/bin/env python3
"""Compare an archived Timing replay with an independently executed live cluster.

Only the planner runs during this readback. The command does not issue packets to
the numerical process. Every ID supplied to the planner is from a prior C run.
"""
from argparse import ArgumentParser
from pathlib import Path
import os
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_steady as steady
import generation_wire as wire
import resume_accounting as acc
import resume_reference as ref

need, equal = ref.need, acc.equal
RATES = (64_000_000, 52_000_000)
STEP_FIELDS = ("request_bytes", "reply_bytes", "frames")
MODEL = "siant-decoder-stream-timing-1"


def pair(ledger):
    return dict(request_sha256=ledger.tx.hexdigest(), reply_sha256=ledger.rx.hexdigest())


class DecodeTrace:
    """Hash only the work frames, without the sixteen endpoint startup frames."""
    def __init__(self):
        self.step = wire.Ledger()
        self.total = wire.Ledger()
        self.steps = []

    def add(self, request, reply):
        self.step.add(request, reply)
        self.total.add(request, reply)

    def close_step(self, position):
        need(position == len(self.steps) and self.step.frames, "bad decode boundary")
        self.steps.append(dict(pair(self.step), frames=self.step.frames, request_bytes=self.step.size,
                               reply_bytes=52*self.step.frames))
        self.step = wire.Ledger()


def expect(doc, fields, where):
    equal({k: doc[k] for k in fields}, fields, where)


def check_step(row, predicted, issued, counts, previous):
    at = predicted["position"]
    label = f"position {at}"
    expect(row, {k: predicted[k] for k in ("position", "phase", "input_id")}, label+" input")
    expect(row, issued, label+" planner traffic")
    equal(row["frames"], predicted["batches"], label+" live batches")
    expect(row, {k: counts[k] for k in acc.TOTALS}, label+" device transfers")
    expect(row, dict(start_ns=previous, kv_read_bytes=(at+1)*46_080, kv_write_bytes=46_080,
                     norm_read_bytes=61*576*4, host_ddr_read_bytes=ref.LOGITS,
                     control_busy_ns=counts["control_frames"]*3040), label+" services")
    need(type(row["end_ns"]) is int and row["end_ns"] > previous, label+" elapsed time")
    need(type(row["nodes"]) is list and len(row["nodes"]) == 4, label+" nodes")
    for i, node in enumerate(row["nodes"]):
        expected = counts["by_endpoint"][str(i)]
        expect(node, {k: expected[k] for k in ("request_bytes", "reply_bytes")}, label+f" node {i}")
    return row["end_ns"]


def match_run(run, host, counts, pages, trace, rate, point):
    """Bind model inputs, each burst and the complete decode-only byte stream."""
    n = len(trace.steps)
    need(n in (16, 512) and len(pages)*16 == n, "requires complete 16-position snapshots")
    equal(run["layout_sha256"], host["layout_sha256"], "decoder layout")
    expect(run["header"], dict(precision=host["precision"], schedule=host["schedule"],
                               ddr_bytes=host["ddr_bytes"], norm_policy="stream", data_Bps=rate), "header")
    need(type(run["steps"]) is list and len(run["steps"]) == n, "trajectory length")
    elapsed = 0
    ends = []
    for step, prediction, issued, traffic in zip(run["steps"], host["steps"][:n], trace.steps, counts, strict=True):
        elapsed = check_step(step, prediction, issued, traffic, elapsed)
        ends.append(elapsed)
    equal(run["end"], dict(positions=n, sim_time_ns=elapsed, ttft_ns=ends[4]), "end of replay")
    intervals = sorted(b-a for a, b in zip(ends[4:-1], ends[5:], strict=True))
    service = dict(replayed_selections=n-4, ttft_ns=ends[4], tokens_per_second=(n-5)*1e9/(elapsed-ends[4]),
                   token_interval_median_ns=intervals[len(intervals)//2],
                   token_interval_p95_ns=intervals[(95*len(intervals)-1)//100])
    expect(point, service, "throughput after fifth input")
    expected = []
    for j, doc in enumerate(pages):
        phase = doc["traffic"]["decode"]
        expected.append(dict(past=16*j, count=16, request_sha256=phase["request_sha256"],
                             reply_sha256=phase["replies_sha256"]))
    equal(run["pages"], expected, "per-page work requests and replies")
    totals = trace.total.phase()
    expect(point["all_positions"], {k: totals[k] for k in STEP_FIELDS}, "whole volume")
    expect(point, pair(trace.total), "summary fingerprints")
    expect(run, pair(trace.total), "whole work requests and replies")
    return dict(data_Bps=rate, sim_time_ns=elapsed, **service)


def timing_data(root, stamp, name, host):
    acc.check_sha(stamp)
    summary = acc.read_document(root/"summary.json", stamp)
    acc.check_sha(summary["experiment_sha256"])
    config = acc.read_document(root/"experiment.json", summary["experiment_sha256"])
    equal(summary["schema"], MODEL, "summary type")
    expect(config, dict(mode="timing", numeric=False, hardware_verified=False, schema=MODEL,
                        norms="stream", nodes=4, kv_block=128, tile_rows=128, windows_per_node=2,
                        host_sample_ns=0), "Timing scope")
    equal(config["image_sha256"][host["precision"]], host["image_sha256"], "Timing image")
    n = config["positions"]
    need(type(n) is int and n in (16, 512), "expected a 16- or 512-position timing run")
    rates = config["rates"]
    need(type(rates) is list and rates, "expected at least one payload rate")
    equal([rate for rate in RATES if rate in rates], rates, "unexpected or repeated rate")
    pairs = []
    for rate in rates:
        key = f"{name}-{host['schedule']}-{rate}.json"
        sha = summary["result_sha256"][key]
        acc.check_sha(sha)
        pairs.append((rate, sha, acc.read_document(root/key, sha), summary["points"][key]))
    return n, pairs


def session(args, ctx, n):
    opts = (args.reference, args.origin_sha256, args.suite, args.peer, args.peer_origin_sha256, args.backend)
    if args.session is None:
        need(all(v is None for v in opts), "incomplete firmware session")
        return None
    need(args.backend and args.reference and args.origin_sha256, "require backend, reference and origin")
    # A short replay can only attest to a prefix, including when requested
    # after a longer recording has been closed.
    with ref.reference(args.reference, ctx[0]) as raw:
        info = steady.audit(raw, args.case, args.backend, ctx, args.session, args.origin_sha256,
                            args.suite, args.peer, args.peer_origin_sha256, None if n == ref.LIMIT else n)
    need(info["interval"] == 16 and info["positions"] == n and info["full_context"] == (n == ref.LIMIT),
         "continuous firmware session scope")
    return info


def execute(args):
    ctx = acc.limits(args.runs, args.case, args.schedule)
    _, host, short, _ = ctx
    n, rates = timing_data(args.timing, args.summary_sha256, args.case, host)
    live = session(args, ctx, n)
    planner = (args.build/"bin/siant-fw-steady-plan").absolute()
    need(planner.is_file() and not planner.is_symlink() and os.access(planner, os.X_OK), "planner executable")
    binary = ref.digest(planner.read_bytes())
    trace = DecodeTrace()
    pages = wire.reconstruct(planner, host, 0, n, interval=16, trace=trace)
    equal(ref.digest(planner.read_bytes()), binary, "planner changed")
    counts = [acc.totals(acc.decoding(host, short, i, 1)) for i in range(n)]
    if live is not None:
        for page, snap in zip(pages, live["snapshots"], strict=True):
            actual = acc.read_document(args.session/snap["folder"]/"report.json", snap["report_sha256"])
            wire.compare(page, actual)
    points = [dict(result_sha256=stamp, **match_run(run, host, counts, pages, trace, rate, point))
              for rate, stamp, run, point in rates]
    return dict(schema="siant-stream-comparison-v1", name=args.case, schedule=args.schedule,
                positions=n, image_sha256=host["image_sha256"], layout_sha256=host["layout_sha256"],
                timing_summary_sha256=args.summary_sha256, planner_sha256=binary,
                full_index_sha256=ref.INDEX, old_host_summary_sha256=acc.LONG,
                decode=trace.total.phase(), steps_sha256=ref.digest(ref.encode(trace.steps)),
                pages=len(pages), timing=points, session=live,
                hardware_verified=False, deployable=False, timing_performs_sampling=False)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("runs", "build", "timing", "session", "reference", "suite", "peer"):
        parser.add_argument("--"+key, type=Path, required=key in ("runs", "build", "timing"))
    parser.add_argument("--summary-sha256", required=True, help="trusted digest of the validated Timing summary")
    parser.add_argument("--case", choices=tuple(k for k in ref.NAMES if k.startswith("canonical-")), required=True)
    parser.add_argument("--schedule", choices=("pipeline", "paired"), required=True)
    parser.add_argument("--origin-sha256")
    parser.add_argument("--peer-origin-sha256")
    parser.add_argument("--backend", choices=("c", "rx0", "rx2"))
    try:
        result = execute(parser.parse_args())
    except (KeyError, ValueError, TypeError, IndexError, OSError, TimeoutError) as error:
        parser.exit(1, f"comparison failed: {error}\n")
    sys.stdout.buffer.write(ref.encode(result))


if __name__ == "__main__":
    main()
