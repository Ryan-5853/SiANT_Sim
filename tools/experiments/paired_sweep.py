#!/usr/bin/env python3
"""Compare matched SmolLM2 W8A8 paired and pipeline runs, preserving the original 43 designs."""
import argparse
import concurrent.futures
import csv
from dataclasses import replace
import hashlib
import io
from pathlib import Path
import subprocess
import sys

from design_sweep import (Case, IDS, PROMPT, REVISION, aggregate, canonical, cases, execute,
                          ledger, require, small, summarize)
from siant_image import DIGESTS, MODEL, WEIGHTS, checked_open

ORIGINAL = {c.key: c for c in cases("extended")}
MODES = ("smoke", "core", "extended")
HEADLINE = "w8-n4-pipe"


def plan(scope):
    """Only the scheduling rule and experiment ID vary within each pair."""
    require(scope in MODES and len(ORIGINAL) == 43, "unexpected reference matrix")
    controls = [ORIGINAL[HEADLINE]]
    anchors = []
    if scope != "smoke":
        controls.extend(ORIGINAL[k] for k in
                        ("w8-n2-pipe", "w8-n4-dist", "w8-n4-res", "w8-n4-baud6000000"))
        controls.extend([
            Case("w8-n2-count4", "window", nodes=2, windows=4),
            Case("w8-n4-count16", "window", windows=16),
            Case("w8-n4-res6", "combined", baud=6000000, norm="resident"),
            Case("w8-n2-baud6000000", "transport", nodes=2, baud=6000000),
        ])
        anchors = [ORIGINAL[k] for k in ("w8-n8-one", "w8-n8-pipe")]
    if scope == "extended":
        controls.extend(ORIGINAL["w8-n4-" + suffix] for suffix in
                        ("window32", "window48", "data32", "data128", "data256",
                         "ddr80", "ddr160", "ddr640", "ddr1280", "wide"))
        # At two nodes each must hold 31 gains. A pair of 64 KiB weight
        # buffers plus these gains exceeds AXI. Compare all three policies
        # using a smaller, common window capacity.
        small_two = Case("w8-n2-window32", "window", window_bytes=32768, nodes=2)
        controls.extend([
            Case("w8-n2-count16", "window", nodes=2, windows=16),
            small_two,
            replace(small_two, key="w8-n2-win32-dist", group="residency", norm="distributed"),
            replace(small_two, key="w8-n2-win32-res", group="residency", norm="resident"),
            replace(small_two, key="w8-n2-win32-res6", group="combined", norm="resident", baud=6000000),
        ])
        anchors.extend(ORIGINAL[k] for k in ("w8-n8-res", "w8-n8-ddr640", "w8-n8-wide"))
    pairs = [(control, replace(control, schedule="paired", key=control.key + "-paired"))
             for control in controls]
    selected = [point for pair in pairs for point in pair] + anchors
    require(len({point.key for point in selected}) == len(selected), "duplicate design")
    for point in selected:
        require(point.precision == "w8a8" and point.windows >= point.nodes * point.per_node,
                "infeasible window assignment")
        if point.schedule == "paired":
            require(point.nodes in (2, 4) and point.per_node == 2, "unsupported paired ownership")
    return pairs, anchors, selected


def check_inputs(work, case, item, summary):
    """Bind retained inputs to the verified run, without following historical paths."""
    manifest, digest = small(work / "run/manifest.json")
    require(digest == item["manifest_sha256"], f"{case.key} manifest changed")
    for key in ("hardware", "experiment"):
        archived, _ = small(work / (key + ".json"))
        require(canonical(archived) == canonical(manifest[key]), f"{case.key} changed {key}")

    ex, model = manifest["experiment"], manifest["model"]
    # design_sweep records this relative to the *original* experiment. It is
    # provenance only. Resolving it from the moved archive could select a
    # different model or break offline checks when the weights are absent.
    ref = ex["model"]
    require(isinstance(ref, str) and ref and not Path(ref).is_absolute(), f"{case.key} model reference")
    precision = case.precision
    expected = dict(file="weights.bin", bytes=WEIGHTS[precision], sha256=DIGESTS[precision])
    require(model["model_id"] == MODEL and model["precision"] == precision
            and canonical(model["image"]) == canonical(expected), f"{case.key} image identity")

    plan, _ = small(work / "run/plan.json")
    expected = dict(model=model, workload=ex["workload"], hardware_id=manifest["hardware"]["id"],
                    isa_version=manifest["hardware"]["isa_version"], batches_file="batches.jsonl")
    for field in ("schedule", "norm_policy", "windows_per_node", "batch_count"):
        expected[field] = summary[field]
    require(summary["batches_file"] == expected["batches_file"] and
            canonical({k: plan[k] for k in expected}) == canonical(expected), f"{case.key} plan identity")
    # Compact evidence drops the batch ledger. Verify the stored partition
    # and token order without claiming to reconstruct the omitted frames.
    first = 1
    for pos, (slot, token) in enumerate(zip(plan["positions"], summary["input_ids"], strict=True)):
        last = slot["last_batch"]
        wanted = dict(position=pos, input_id=token, phase="prefill" if pos < len(PROMPT) else "decode",
                      after_position=pos-1 if pos else None, first_batch=first, last_batch=last)
        require(type(last) is int and first <= last and canonical(slot) == canonical(wanted),
                f"{case.key} plan position {pos}")
        first = last + 1
    require(first == summary["batch_count"] + 1, f"{case.key} plan extent")


def compact(directory, case):
    """Check image, ordered CPU evidence, session, plan and any retained ledger."""
    work = directory / case.key
    run = work / "run"
    for folder in (work, run):
        require(not folder.is_symlink() and folder.is_dir(), f"{case.key} expected local {folder.name} directory")
    item, _ = small(work / "verified.json")
    row = summarize(case, run, item["ledger_sha256"])
    require(canonical(item) == canonical(row[0]), f"{case.key} stale verification")
    summary, digest = small(run / "summary.json")
    require(digest == item["summary_sha256"], f"{case.key} summary changed")
    check_inputs(work, case, item, summary)
    batches = run / "batches.jsonl"
    require(not batches.is_symlink(), f"{case.key} linked ledger")
    if batches.exists():
        require(batches.is_file(), f"{case.key} expected a regular ledger")
        count, digest = ledger(batches)
        require(digest == item["ledger_sha256"] and count == summary["batch_count"], "ledger mismatch")
    return row, summary


def table(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def previous(directory):
    """Validate the original manifest against all 43 compact runs, without writing to it."""
    if directory is None:
        return None, {}
    document, fingerprint = small(directory / "design.json")
    rows = [compact(directory, case)[0] for case in ORIGINAL.values()]
    original, metrics = aggregate(rows)
    require(canonical(document) == canonical(original), "legacy design index mismatch")
    with checked_open(directory / "metrics.csv", limit=4 << 20) as stream:
        require(stream.read().replace(b"\r\n", b"\n") == table(metrics).encode("utf-8"),
                "legacy metrics differ from the 43 compact runs")
    return fingerprint, {row[0]["key"]: row for row in rows}


def compare(before, after):
    for key in ("precision", "nodes", "windows", "per_node", "window_bytes", "norm", "tile", "kv",
                "baud", "data_Bps", "ddr_peak_Bps", "clock_hz", "boost", "numeric_elements",
                "macs", "norm_read_bytes", "weight_read_bytes"):
        require(before[key] == after[key], f"unmatched comparison on {key}")
    require(before["schedule"] == "pipeline" and after["schedule"] == "paired", "wrong schedule pair")
    return dict(pipeline=before["key"], paired=after["key"], nodes=after["nodes"],
                windows=after["windows"], window_bytes=after["window_bytes"], norm=after["norm"],
                baud=after["baud"], data_Bps=after["data_Bps"], ddr_peak_Bps=after["ddr_peak_Bps"],
                pipeline_token_s=before["tokens_per_second"], paired_token_s=after["tokens_per_second"],
                rate_ratio=after["tokens_per_second"] / before["tokens_per_second"],
                ttft_ratio=after["ttft_ns"] / before["ttft_ns"],
                elapsed_reduction_ns=before["sim_time_ns"] - after["sim_time_ns"],
                batches_saved=before["batch_count"] - after["batch_count"],
                mcu_requests_saved=before["mcu_request_frames"] - after["mcu_request_frames"],
                command_bytes_saved=before["command_bytes"] - after["command_bytes"],
                ddr_reads_saved=before["ddr_read_bytes"] - after["ddr_read_bytes"],
                pipeline_busiest=before["busiest_resource"], paired_busiest=after["busiest_resource"])


def artifacts(output, scope, legacy):
    fingerprint, old = legacy
    pairs, anchors, selected = plan(scope)
    metrics, indexes, matched = {}, [], []
    build = None
    for case in selected:
        (index, stats, identity), summary = compact(output, case)
        if build is None:
            build = identity
        require(canonical(build) == canonical(identity), "mixed simulator builds")
        if case.key in old:
            prior, base, _ = old[case.key]
            require(prior["ledger_sha256"] == index["ledger_sha256"],
                    f"{case.key} diverged from legacy frames")
            require(all(base[k] == v for k, v in stats.items()), f"{case.key} changed legacy metrics")
            matched.append(case.key)
        require(summary["request_frames"] == summary["response_frames"] == stats["batch_count"] and
                0 < summary["mcu_request_frames"] < stats["batch_count"], "frame accounting")
        stats.update(mcu_request_frames=summary["mcu_request_frames"],
                     fabric_requests=stats["batch_count"] - summary["mcu_request_frames"],
                     control_bytes=summary["control_bytes"],
                     assigned_windows=case.nodes * case.per_node,
                     spare_windows=case.windows - case.nodes * case.per_node)
        indexes.append(index)
        metrics[case.key] = stats

    comparisons = [compare(metrics[a.key], metrics[b.key]) for a, b in pairs]
    csvs = {"metrics.csv": table(list(metrics.values())), "comparisons.csv": table(comparisons)}
    data = dict(schema_version=1, kind="decoder-paired-v1", revision=REVISION, build=build,
                scope=scope, measured_hardware=False, precision="w8a8", prompt_ids=PROMPT,
                generated_ids=IDS["w8a8"], max_new_tokens=4, baseline=HEADLINE,
                designs=len(selected), pairs=len(pairs), anchors=[a.key for a in anchors],
                legacy_design_sha256=fingerprint, legacy_verified=len(old), legacy_matched=matched,
                numeric_elements=sum(s["numeric_elements"] for s in metrics.values()),
                results=indexes, comparisons=comparisons,
                csv_sha256={k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in csvs.items()})
    return {**csvs, "paired.json": canonical(data) + "\n"}


def run(args):
    if args.audit:
        require(args.simulator is None and args.images is None and args.scope is None and not args.keep_ledgers,
                "--audit only needs --output and the original --baseline if one was used")
        args.output = args.output.resolve(strict=True)
        manifest, _ = small(args.output / "paired.json")
        args.scope = manifest["scope"]
    else:
        require(args.simulator is not None and args.images is not None, "use --simulator and --images to run the sweep")
        # The ordered reference is run by this interpreter. Fail before
        # launching long simulations if the required packages are absent.
        import numpy
        import tokenizers
        require(numpy.__version__ == "1.26.4" and tokenizers.__version__ == "0.21.4",
                "use a Python environment matching tools/reference/requirements.txt")
        args.simulator = args.simulator.resolve(strict=True)
        args.images = args.images.resolve(strict=True)
        args.scope = args.scope or "extended"
    pairs, anchors, selected = plan(args.scope)
    legacy = previous(args.baseline)
    if not args.audit:
        args.output.mkdir(parents=True)
        args.output = args.output.resolve(strict=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
            tasks = [pool.submit(execute, args, c) for c in selected]
            try:
                for task in concurrent.futures.as_completed(tasks):
                    task.result()
            except BaseException:
                for task in tasks:
                    task.cancel()
                raise
    for name, text in artifacts(args.output, args.scope, legacy).items():
        path = args.output / name
        if args.audit:
            with checked_open(path, size=len(text.encode("utf-8"))) as fd:
                require(fd.read() == text.encode("utf-8"), name + " differs from verified designs")
        else:
            with path.open("x", encoding="utf-8", newline="") as fd:
                fd.write(text)
    print(f"verified {len(pairs)} pairs and {len(anchors)} independent 8-node pipeline controls")


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--output", required=True, type=Path, help="new directory, or existing report for --audit")
    p.add_argument("--simulator", type=Path, help="path to bin/siant-sim")
    p.add_argument("--images", type=Path, help="parent directory of the locked w8a8 image")
    p.add_argument("--scope", choices=MODES, help="default extended, smoke runs one matched pair")
    p.add_argument("--jobs", type=int, choices=range(1, 5), default=1)
    p.add_argument("--baseline", type=Path, help="read-only original 43-design extended run")
    p.add_argument("--keep-ledgers", action="store_true", help="keep full output for all cases")
    p.add_argument("--audit", action="store_true", help="recheck summaries and hashes without simulation")
    try:
        run(p.parse_args())
    except (ValueError, OSError, ImportError, TypeError, KeyError, AttributeError, IndexError,
            ArithmeticError, RecursionError, subprocess.SubprocessError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
