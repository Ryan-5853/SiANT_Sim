#!/usr/bin/env python3
"""Explain the first 16 Timing positions, then cross-check recorded counters over 512."""
import argparse
from pathlib import Path
import subprocess
import sys

import packed

CALIBRATION = "6068d013e98ff5122434cc8db3e5913137725a16b890daeb2e15467403473073"
FIELDS = ("elapsed_ns uart_ns control_ns control_queue_ns ddr_ns ddr_queue_ns compute_ns "
          "issue_ns sync_weight_ns sync_other_ns wait_ns async_ns dma_ns overlap_ns "
          "issue_overlap_ns request_bytes reply_bytes batches load_bytes store_bytes "
          "node_0 node_1 node_2 node_3 ties").split()


def trace(engine, rate, baud, image, original):
    """The command emits no future decisions. This replays a fixed, already validated prefix."""
    steps = []
    ids = [r["input_id"] for r in original[:16]]
    with subprocess.Popen([engine, str(rate), str(baud), image], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as proc:
        proc.stdin.write((" ".join(map(str, ids))+"\n").encode())
        proc.stdin.close()
        for i, ref in enumerate(original[:16]):
            head = proc.stdout.readline(192).split()
            packed.require(head and head[0] == b"@" and list(map(int, head[1:])) ==
                           [i, ref["start_ns"], ref["end_ns"], ref["host_read_ns"]], "replay time")
            phases = {}
            while True:
                record = proc.stdout.readline(2048).decode("ascii")
                if record == "-\n":
                    break
                name, *fields = record.split()
                packed.require(name not in phases and len(phases) < 32, "repeated phase")
                values = dict(zip(FIELDS, map(int, fields), strict=True))
                verify(values)
                phases[name] = values
            total = {k: sum(v[k] for v in phases.values()) for k in FIELDS}
            packed.require(total["elapsed_ns"]+ref["host_read_ns"] == ref["end_ns"]-ref["start_ns"],
                           "unexplained time at position boundary")
            for side in ("request", "reply"):
                raw = packed.take(proc.stdout, ref[side+"_bytes"])
                packed.require(packed.sha(raw) == ref[side+"_sha256"], f"{side} digest at {i}")
            steps.append(dict(position=i, host_read_ns=ref["host_read_ns"], total=total, phases=phases))
        packed.require(not proc.stdout.read(1) and proc.wait() == 0, "bad path replay end")
    return steps


def verify(row):
    packed.require(all(v >= 0 for v in row.values()), "negative interval")
    billed = sum(row[k] for k in FIELDS[1:11])  # UART through WAIT, inclusive
    packed.require(billed == row["elapsed_ns"], "elapsed accounting")
    packed.require(row["async_ns"] == row["wait_ns"]+row["overlap_ns"]+row["issue_overlap_ns"],
                   "missing or double-counted overlap")
    packed.require(row["dma_ns"] == row["sync_weight_ns"]+row["sync_other_ns"]+row["async_ns"],
                   "missing DMA")
    packed.require(row["batches"] == sum(row[f"node_{i}"] for i in range(4)), "chain length")


def difference(old, new):
    """Signed changes apply to each of the 16 observed positions, not a forecast."""
    def delta(a, b):
        return {k: b[k]-a[k] for k in FIELDS}
    result = None
    for a, b in zip(old, new, strict=True):
        packed.require(a["phases"].keys() == b["phases"].keys() and
                       a["host_read_ns"] == b["host_read_ns"], "phase or sampling change")
        phases = {k: delta(v, b["phases"][k]) for k, v in a["phases"].items()}
        sample = dict(total=delta(a["total"], b["total"]),
                      phases={k: v for k, v in phases.items() if any(v.values())})
        packed.require(result is None or sample == result, "nonuniform prefix deltas")
        result = sample
    return result


def resource_check(baseline, full, sampled):
    """The Full archive does not store all arbitration events. Only test available counters."""
    packed.require(len(baseline) == len(full) == 512, "wrong comparison length")
    fields = {"uart_busy_ns":"uart_ns", "dma_busy_ns":"dma_ns", "wait_ns":"wait_ns",
              "compute_busy_ns":"compute_ns", "overlap_ns":"overlap_ns"}
    result = None
    for a, b in zip(baseline, full, strict=True):
        same = ("position", "input_id", "macs", "load_bytes", "store_bytes", "host_read_ns")
        packed.require(all(a[k] == b[k] for k in same), "different workload")
        cost = {k: b[k]-sum(n[k] for n in a["nodes"]) for k in fields}
        cost.update({k: b[k]-a[k] for k in ("control_busy_ns","ddr_busy_ns")})
        # Four equal projection shards yield four identical differences in
        # resource occupation. Elapsed time uses one critical chain.
        for field, path in (fields | {"control_busy_ns":"control_ns", "ddr_busy_ns":"ddr_ns"}).items():
            packed.require(cost[field] == 4*sampled[path], f"changed {field} at {b['position']}")
        cost["elapsed_ns"] = (b["end_ns"]-b["start_ns"])-(a["end_ns"]-a["start_ns"])
        packed.require(cost["elapsed_ns"] == sampled["elapsed_ns"] and
                       (result is None or cost == result), "clock mismatch")
        result = cost
    return result


def run(args):
    from packed_check import stats
    packed.require(not args.output.exists(), "output already exists")
    original = (args.bin/"siant-paired-path").resolve(strict=True)
    candidate = (args.bin/"siant-packed-path").resolve(strict=True)
    index = packed.verified(args.full/"index.json", args.trust)
    packed.require(index["mode"] == "Full" and index["positions"] == 512 and
                   index["image_sha256"] == packed.IMAGE and index["baseline_sha256"] == packed.TIMING
                   and index["source_sha256"] == packed.C_SOURCE, "unexpected Full source")
    model = packed.load_manifest(args.manifest, verify_image=True)
    packed.require(model["image"]["sha256"] == packed.IMAGE, "wrong weight image")
    image = (args.manifest.parent / model["image"]["file"]).resolve(strict=True)
    _, controls = packed.references(args.baseline)
    command = packed.verified(args.command, CALIBRATION)["steps"]
    result = dict(schema="siant-packed-path-1", hardware_verified=False, mode="Timing",
                  trace_positions=16, counters_checked=512, cases={},
                  full_index_sha256=args.trust, baseline_sha256=packed.TIMING,
                  command_sha256=CALIBRATION, image_sha256=packed.IMAGE)
    for rate in packed.RATES:
        name = str(rate)
        base = controls[rate]["steps"]
        full = packed.verified(args.full/(name+".json"), index["result_sha256"][name])["steps"]
        before = trace(original, rate, 3_000_000, image, base)
        after = trace(candidate, rate, 3_000_000, image, full)
        change = difference(before, after)
        current = result["cases"][name] = dict(
            baseline=before, packed=after, delta=change,
            recorded_delta=resource_check(base, full, change["total"]),
            recorded_latency=stats(base, full))
        if rate == 52_000_000:
            for a, b in zip(base, command, strict=True):
                for key in ("position","input_id","request_sha256","reply_sha256"):
                    packed.require(a[key] == b[key], f"command comparison changed {key}")
            slow = trace(original, rate, 2_400_000, image, command)
            current.update(command=slow, command_delta=difference(before, slow),
                           recorded_command_latency=stats(base, command))
    print(packed.write(args.output, result))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for option in ("bin", "full", "manifest", "command", "baseline", "output"):
        cli.add_argument("--"+option, required=True, type=Path)
    cli.add_argument("--trust", required=True)
    try:
        run(cli.parse_args())
    except (ValueError, KeyError, OSError, TypeError) as exc:
        sys.exit(str(exc))
