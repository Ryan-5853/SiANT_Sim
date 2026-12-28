#!/usr/bin/env python3
"""Re-arbitrate locked paired plans with either an MCU post-ACK gap or slower UART."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from packed import RATES, require, sha, take, verified
from replay_studies import W4, W8

WAVE = {
    "w4a8": "9aae4d0edffb567b751295da2f6e4975b6b1c500a7c6648cf4cd2866e01921cb",
    "w8a8": "263ce206207f92fe4254ead138b13c45d903a441c07f3749d2a79280a58fb8f5"
}
BAUD, SLOW = 3_000_000, 2_400_000
# Coarse points chosen before the 512-position test. The two extra points
# per group resolve a local sign change seen in the first-position pilot.
# This is not a search for a unique or globally monotone crossover.
BRACKET_US = {("w4a8", RATES[0]): 281, ("w4a8", RATES[1]): 288,
              ("w8a8", RATES[0]): 358, ("w8a8", RATES[1]): 360}
COLUMNS = ("elapsed_ns", "uart_busy_ns", "ddr_busy_ns", "ddr_queue_ns",
           "path_mcu", "path_uart_ns", "path_body_ns", "path_fabric_ns", "body_ns",
           "path_control_ns", "path_control_queue_ns", "path_ddr_ns", "path_ddr_queue_ns")
META = ("position", "input_id", "frames", "mcu_frames", "request_bytes", "reply_bytes")
SIDES = ("base", "wave")


def cases(fmt, rate, n):
    gaps = [250, 300] if fmt == "w4a8" else [350, 400]
    if n == 16:
        i = BRACKET_US[fmt, rate]
        gaps = [100, 200, gaps[0], i, i+1, gaps[1], 500]
    return [(BAUD, 0), (SLOW, 0)] + [(BAUD, g*1000) for g in gaps]


def sources(args, fmt, rate):
    before = (args.packed, W4) if fmt == "w4a8" else (args.norm, W8)
    sources = [before, (args.wave/fmt, WAVE[fmt])]
    rows = []
    for root, trust in sources:
        header = verified(root/"index.json", trust)
        data = verified(root/f"{rate}.json", header["result_sha256"][str(rate)])
        require(header["positions"] == 512 and data["header"]["precision"] == fmt,
                "wrong reference precision or size")
        rows.append(data)
    for a, b in zip(rows[0]["steps"], rows[1]["steps"], strict=True):
        require(all(a[k] == b[k] for k in ("position", "input_id", "top1", "sha256")),
                "mismatched reference inputs or results")
    return rows


def capture(exe, fmt, side, rate, baud, gap, recorded, n):
    cmd = [exe, fmt, side, str(rate), str(baud), str(gap), str(n)]
    hashes = {k: hashlib.sha256() for k in ("request", "reply")}
    values = []
    with tempfile.TemporaryDirectory() as cwd, subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd) as proc:
        proc.stdin.write((" ".join(str(r["input_id"]) for r in recorded[:n])+"\n").encode("ascii"))
        proc.stdin.close()
        try:
            for i, ref in enumerate(recorded[:n]):
                line = proc.stdout.readline(2048)
                require(line.endswith(b"\n"), f"missing worker row {i}")
                row = json.loads(line)
                require(all(type(x) is int and x >= 0 for x in row.values()) and
                        all(row[k] == ref[k] for k in META), f"changed trial or frames at {i}")
                require(row["hold_ns"] == gap*ref["mcu_frames"] and
                        row["path_hold_ns"] == gap*row["path_mcu"] and
                        row["ddr_jobs"] == ref["dma_commits"]+1, f"miscounted services at {i}")
                for name, h in hashes.items():
                    raw = take(proc.stdout, ref[name+"_bytes"])
                    require(sha(raw) == ref[name+"_sha256"], f"{name} bytes changed at {i}")
                    h.update(raw)
                values.append([row[k] for k in COLUMNS])
            require(not proc.stdout.read(1) and proc.wait(timeout=30) == 0, "unexpected worker exit")
        finally:
            if proc.poll() is None:
                proc.kill()
    return {"values": values, "streams": {k: h.hexdigest() for k, h in hashes.items()}}


def validate(values, ref, baud, gap):
    require(len(values) == len(COLUMNS) and all(type(x) is int and x >= 0 for x in values),
            "invalid observation")
    elapsed, uart, ddr, queue, mcu, wire, body, fabric, cpu_dma, ctl, cq, service, dq = values
    require(body <= cpu_dma and fabric == ctl+cq+service+dq and service+614_700 <= ddr and
            dq <= queue and ctl % 3040 == 0, "fabric service or queue misattributed")
    require(0 < mcu <= ref["mcu_frames"] and wire <= uart and
            elapsed == wire + body + fabric + mcu*gap + 614_700, "critical path")
    require(0 < ddr <= elapsed and (ddr-ref["ddr_busy_ns"]) % 100 == 0, "DDR turnaround")
    if baud == BAUD:
        require(uart == ref["uart_busy_ns"], "post-ACK hold billed as UART")
        if gap == 0:
            require(elapsed == ref["end_ns"]-ref["start_ns"] and ddr == ref["ddr_busy_ns"],
                    "zero gap failed to reproduce Full")
            if "critical_uart_ns" in ref:
                require(ref["ddr_queue_ns"] == queue and wire == ref["critical_uart_ns"] and
                        [ctl, cq, service, dq] == [ref[k] for k in ("critical_control_ns",
                         "critical_control_queue_ns", "critical_ddr_ns", "critical_ddr_queue_ns")],
                        "zero gap changed arbitration")
    else:
        # Each UART leg rounded separately. The worker checks all per-frame
        # durations. These aggregate bounds are independent of frame lengths.
        bits = ref["uart_bytes"] * 10 * 1_000_000_000
        require(baud == SLOW and not gap and bits <= uart*baud < bits+2*ref["mcu_frames"]*baud,
                "mixed perturbations or double counted framing")


def summarize(point, refs, n):
    baud, gap = point["baud"], point["gap_ns"]
    sides = [point[k] for k in SIDES]
    for ref, data in zip(refs, sides, strict=True):
        require(len(data["values"]) == n, "changed position count")
        for v, row in zip(data["values"], ref["steps"][:n], strict=True):
            validate(v, row, baud, gap)
        if n == 512:
            for k in ("request", "reply"):
                require(data["streams"][k] == ref[k+"_sha256"], "total wire digest")
    old, new = [s["values"] for s in sides]
    saved = [b[0]-a[0] for b, a in zip(old, new, strict=True)]
    blocks = []
    for start, stop in [(0, 5), (5, 128), (128, 256), (256, 384), (384, 512)]:
        if start >= n:
            break
        end = min(stop, n)
        before, after = [sum(x[0] for x in vals[start:end]) for vals in (old, new)]
        blocks.append(dict(begin=start, end=end, base_ns=before, wave_ns=after,
                           saved_ns=before-after, min_saved_ns=min(saved[start:end]),
                           max_saved_ns=max(saved[start:end])))
    return dict(blocks=blocks, ttft_ns=[blocks[0]["base_ns"], blocks[0]["wave_ns"]],
                steady_ns=[sum(x[0] for x in vals[5:]) for vals in (old, new)],
                faster=sum(x > 0 for x in saved), slower=sum(x < 0 for x in saved),
                tied=saved.count(0), saved_range_ns=[min(saved), max(saved)])


def study(args, fmt, rate, n, existing=None):
    refs = sources(args, fmt, rate)
    rows = []
    for i, (baud, gap) in enumerate(cases(fmt, rate, n)):
        if existing is None:
            point = dict(baud=baud, gap_ns=gap)
            for side, ref in zip(SIDES, refs, strict=True):
                point[side] = capture(args.engine, fmt, side, rate, baud, gap, ref["steps"], n)
        else:
            point = existing[i]
            require((point["baud"], point["gap_ns"]) == (baud, gap), "unexpected trial")
        if rows:
            for k in SIDES:
                require(point[k]["streams"] == rows[0][k]["streams"], "wire drift")
                body = COLUMNS.index("body_ns")
                require(all(a[body] == b[body] for a, b in zip(
                    point[k]["values"], rows[0][k]["values"], strict=True)), "changed MCU body")
        summary = summarize(point, refs, n)
        if existing is not None:
            require(summary == point["summary"], "wrong decision summary")
        point["summary"] = summary
        rows.append(point)
        print(fmt, rate, baud, gap, summary["saved_range_ns"], flush=True)
    require(existing is None or len(rows) == len(existing), "extra trials")
    return rows


def self_test(engine):
    with tempfile.TemporaryDirectory() as cwd:
        subprocess.run([engine, "--fixture"], check=True, cwd=cwd, timeout=15)
        good = ["w4a8", "base", "52000000", "3000000", "0", "1"]
        for ix, value in [(0, "f32"), (1, "other"), (2, "53000000"), (3, "0"),
                          (4, "-1"), (4, "1000001"), (5, "17"), (5, "00")]:
            args = good.copy()
            args[ix] = value
            reject(engine, cwd, args)
        reject(engine, cwd, [*good[:3], "2400000", "1", "1"])
        for inputs in (b"", b"504 1\n", b"49152\n", b"true\n", b"0\n"):
            reject(engine, cwd, good, inputs)
    # A synthetic single transaction with a nominal residual. None of the
    # residual belongs to the serial service, nor may it be billed twice.
    ref = dict(mcu_frames=1, uart_busy_ns=346668, ddr_busy_ns=614700)
    values = [1261468, 346668, 614700, 0, 1, 346668, 100, 0, 100, 0, 0, 0, 0]
    validate(values, ref, BAUD, 300000)
    for index, delta in [(0, -300000), (0, 300000), (1, 300000), (2, 1), (3, -1), (4, 1), (8, -1), (12, 1)]:
        bad = values.copy()
        bad[index] += delta
        try:
            validate(bad, ref, BAUD, 300000)
        except ValueError:
            continue
        raise ValueError("accepted inconsistent gap ledger")


def reject(engine, cwd, args, payload=b"504\n"):
    result = subprocess.run([engine, *args], cwd=cwd, input=payload, capture_output=True, timeout=10)
    require(result.returncode == 1 and not result.stdout and b"wave_gap.cpp:" in result.stderr and
            b"Sanitizer" not in result.stderr and b"runtime error" not in result.stderr,
            "invalid launch not rejected cleanly")


def save(path, data):
    raw = (json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)+"\n").encode()
    with path.open("xb") as f:
        f.write(raw)
    return sha(raw)


def main(args):
    args.engine = args.engine.resolve(strict=True)
    self_test(args.engine)
    if args.self_test:
        print("post-ACK interval controls passed")
        return
    require(args.wave and args.norm and args.packed, "expected three frozen Full directories")
    n = args.positions
    out = args.output or args.check
    audit = args.check is not None
    require(audit == bool(args.sha256), "--check requires --sha256, fresh runs do not")
    index = dict(schema="siant-wave-gap-1", mode="Timing", source="synthetic",
                 hardware_verified=False, positions=n, engine_sha256=sha(args.engine.read_bytes()),
                 schedule="paired", norm_policy="stream", host_dispatch_ns=0,
                 residual="per_successful_mcu_ack_before_publication", columns=list(COLUMNS),
                 bases=dict(w8a8=W8, w4a8=W4), waves=WAVE, reports={})
    if audit:
        trusted = verified(out/"index.json", args.sha256)
    else:
        out.mkdir()
    for fmt in WAVE:
        for rate in RATES:
            name = f"{fmt}-{rate}.json"
            if audit:
                digest = trusted["reports"][name]
                study(args, fmt, rate, n, verified(out/name, digest))
            else:
                digest = save(out/name, study(args, fmt, rate, n))
            index["reports"][name] = digest
    require(index["engine_sha256"] == sha(args.engine.read_bytes()), "worker changed during run")
    if audit:
        require(index == trusted, "wrong worker, schema or inputs")
        print("verified", args.sha256)
    else:
        print("index", save(out/"index.json", index))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    for name in ("norm", "packed", "wave"):
        parser.add_argument("--"+name, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--output", type=Path)
    mode.add_argument("--check", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--positions", type=int, choices=(16, 512), default=16)
    try:
        main(parser.parse_args())
    except (ValueError, OSError, KeyError, IndexError, TypeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"wave-gap: {exc}\n")
