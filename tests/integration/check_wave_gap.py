"""Verify the two pinned, synthetic ACK-gap studies or replay either using a fresh executable."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

# The two original indices bind the *original* worker and all eight reports.
PINS = {16: "be9f7655061b0ab4c5660b8a69fdf1c182e9a3fc492c5392c654efe4d6054088",
        512: "230ff4baf79531ce9212893c1565ca5e23261cd32ac9113332d1d121a672ffe1"}
ENGINE = "a04c69611a77d4861ad5db0a2854892b1151b6cbaece57fa35f5378038fe37ef"
RATES = (52_000_000, 64_000_000)
BRACKETS = {"w4a8": (281, 288), "w8a8": (358, 360)}
PATH_FRAMES = {"w4a8": (910, 958), "w8a8": (969, 1077)}
SIDES = ("base", "wave")
COLUMNS = ("elapsed_ns uart_busy_ns ddr_busy_ns ddr_queue_ns path_mcu path_uart_ns path_body_ns "
           "path_fabric_ns body_ns path_control_ns path_control_queue_ns path_ddr_ns path_ddr_queue_ns").split()
WORKER = Path(__file__).resolve().parents[1] / "simulator/wave_gap.py"


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(raw):
    return sha256(raw).hexdigest()


def load(path, expected):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size < (4 << 20),
         f"unexpected file {path}")
    raw = path.read_bytes()
    need(digest(raw) == expected, f"wrong SHA-256 for {path}")
    return json.loads(raw)


def index(folder, n):
    doc = load(folder/"index.json", PINS[n])
    names = {f"{fmt}-{hz}.json" for fmt in BRACKETS for hz in RATES}
    need(set(doc["reports"]) == names and {p.name for p in folder.iterdir()} == names | {"index.json"},
         f"incomplete or mixed reports in {folder}")
    need(doc["schema"] == "siant-wave-gap-1" and doc["engine_sha256"] == ENGINE
         and doc["positions"] == n and doc["columns"] == COLUMNS and doc["mode"] == "Timing"
         and doc["source"] == "synthetic" and doc["hardware_verified"] is False
         and doc["schedule"] == "paired" and doc["norm_policy"] == "stream"
         and doc["host_dispatch_ns"] == 0 and doc["residual"] == "per_successful_mcu_ack_before_publication",
         "wrong experiment identity")
    return doc


def reference(folder, sha, fmt, rate):
    idx = load(folder/"index.json", sha)
    src = load(folder/f"{rate}.json", idx["result_sha256"][str(rate)])
    need(idx["positions"] == len(src["steps"]) == 512 and idx["mode"] == "Full"
         and idx["hardware_verified"] is False and src["header"]["precision"] == fmt, "bad Full source")
    return src


def trials(fmt, rate, n):
    low, high = (250, 300) if fmt == "w4a8" else (350, 400)
    bracket = BRACKETS[fmt][RATES.index(rate)]
    extra = [100, 200, low, bracket, bracket+1, high, 500] if n == 16 else [low, high]
    return [(3_000_000, 0), (2_400_000, 0)] + [(3_000_000, k*1000) for k in extra]


def check_step(values, src, baud, gap, frames):
    need(len(values) == len(COLUMNS) and all(type(x) is int and x >= 0 for x in values),
         "invalid timing vector")
    wall, busy, ddr, queue, ack, wire, body, fabric, work, ctrl, ctrl_q, service, ddr_q = values
    need(ack == frames + 30*(src["position"]//128) and ack <= src["mcu_frames"], "path frame boundary")
    need(fabric == ctrl + ctrl_q + service + ddr_q and ctrl % 3040 == 0 and
         ddr_q <= queue and body <= work and wire <= busy, "service or queue ledger")
    need(src["host_read_ns"] == 614700 and service + src["host_read_ns"] <= ddr <= wall
         and (ddr-src["ddr_busy_ns"]) % 100 == 0, "DDR turnaround ledger")
    # Rebuild the critical path from its individual services. Only critical
    # MCU completions contribute the exclusive post-ACK residual.
    need(wall == wire + body + ctrl + ctrl_q + service + ddr_q + ack*gap + src["host_read_ns"],
         "elapsed time does not close")
    scaled = src["uart_bytes"] * 10 * 1_000_000_000
    need(scaled <= busy*baud < scaled + 2*src["mcu_frames"]*baud, "UART 8N1 rounding")
    if baud == 3_000_000:
        need(busy == src["uart_busy_ns"], "post-ACK residual charged to UART")
        if gap == 0:
            need((wall, ddr) == (src["end_ns"]-src["start_ns"], src["ddr_busy_ns"]), "Full baseline")
            if "critical_uart_ns" in src:
                need([queue, wire, ctrl, ctrl_q, service, ddr_q] ==
                     [src[k] for k in ("ddr_queue_ns", "critical_uart_ns", "critical_control_ns",
                                       "critical_control_queue_ns", "critical_ddr_ns", "critical_ddr_queue_ns")],
                     "Full critical path")
    else:
        need(baud == 2_400_000 and gap == 0, "mixed controls")


def check_totals(point, n):
    series = [[v[0] for v in point[k]["values"]] for k in SIDES]
    saved = [a-b for a, b in zip(*series, strict=True)]
    stat = point["summary"]
    need(stat["ttft_ns"] == [sum(x[:5]) for x in series] and
         stat["steady_ns"] == [sum(x[5:]) for x in series], "first token or steady window")
    need(stat["saved_range_ns"] == [min(saved), max(saved)] and
         stat["faster"] == sum(x > 0 for x in saved) and stat["slower"] == sum(x < 0 for x in saved)
         and stat["tied"] == saved.count(0), "outcome counts")
    starts = [0, 5, *range(128, n, 128)]
    for start, stop, block in zip(starts, starts[1:]+[n], stat["blocks"], strict=True):
        gains = saved[start:stop]
        need(block == dict(begin=start, end=stop, base_ns=sum(series[0][start:stop]),
                           wave_ns=sum(series[1][start:stop]), saved_ns=sum(gains),
                           min_saved_ns=min(gains), max_saved_ns=max(gains)), "wrong accounting window")
    return stat["faster"], stat["slower"]


def check_trials(points, refs, fmt, rate, n):
    counts = [0, 0]
    for point, (baud, gap) in zip(points, trials(fmt, rate, n), strict=True):
        need((point["baud"], point["gap_ns"]) == (baud, gap), "wrong control or trial order")
        for side, ref, count in zip(SIDES, refs, PATH_FRAMES[fmt], strict=True):
            data, control = point[side], points[0][side]
            need(data["streams"] == control["streams"], "changed request/reply stream")
            if n == 512:
                need(data["streams"] == {k: ref[k+"_sha256"] for k in ("request", "reply")}, "Full streams")
            for step, row, base in zip(ref["steps"][:n], data["values"], control["values"], strict=True):
                check_step(row, step, baud, gap, count)
                need(row[8] == base[8], "MCU work changed")
        for i, value in enumerate(check_totals(point, n)):
            counts[i] += value
    return counts


def check_prefix(short, long):
    for coarse in long:
        matches = [row for row in short if (row["baud"], row["gap_ns"]) == (coarse["baud"], coarse["gap_ns"])]
        need(len(matches) == 1 and all(matches[0][k]["values"] == coarse[k]["values"][:16] for k in SIDES),
             "inconsistent first 16 positions")


def check_archive(args):
    idx = {n: index(args.bundle/f"p{n}", n) for n in PINS}
    need(all(idx[16][k] == idx[512][k] for k in ("waves", "bases")), "changed Full sources")
    faster = slower = frames = traffic = 0
    for fmt in BRACKETS:
        for rate in RATES:
            base = args.packed if fmt == "w4a8" else args.norm
            refs = (reference(base, idx[512]["bases"][fmt], fmt, rate),
                    reference(args.wave/fmt, idx[512]["waves"][fmt], fmt, rate))
            name = f"{fmt}-{rate}.json"
            rows = {n: load(args.bundle/f"p{n}"/name, idx[n]["reports"][name]) for n in PINS}
            for i, (a, b) in enumerate(zip(*(r["steps"] for r in refs), strict=True)):
                need(a["position"] == b["position"] == i and all(a[k] == b[k] for k in
                     ("input_id", "top1", "sha256")), "unpaired Full steps")
                for r in (a, b):
                    frames += len(rows[512])*r["frames"]
                    traffic += len(rows[512])*(r["request_bytes"] + r["reply_bytes"])
            check_trials(rows[16], refs, fmt, rate, 16)
            win, loss = check_trials(rows[512], refs, fmt, rate, 512)
            check_prefix(rows[16], rows[512])
            faster += win
            slower += loss
    need((faster, slower, frames, traffic) == (6144, 2048, 155418624, 22083796992), "wrong 512-step coverage")
    print("synthetic Timing, hardware unverified, 512-step pairs, faster, slower, frames and bytes",
          faster+slower, faster, slower, frames, traffic, flush=True)


def compare_replay(original, fresh, n, engine_sha):
    locked = index(original, n)
    # A compiler can encode the checkout path in __FILE__. Each ELF is
    # authenticated against its own index. Never modify either index.
    header = (fresh/"index.json").read_bytes()
    need({p.name for p in fresh.iterdir()} == set(locked["reports"]) | {"index.json"}, "unexpected replay file")
    expected = dict(locked, engine_sha256=engine_sha)
    need(header == (json.dumps(expected, sort_keys=True, separators=(",", ":"))+"\n").encode(),
         "fresh index does not identify this worker and the original reports")
    for name, pin in locked["reports"].items():
        raw = (original/name).read_bytes()
        need(digest(raw) == pin and raw == (fresh/name).read_bytes(), f"replay drift in {name}")
    print("original index", PINS[n], "worker", locked["engine_sha256"])
    print("replayed index", digest(header), "worker", engine_sha)


def replay(args):
    n = args.replay
    worker = args.engine.resolve(strict=True)
    before = digest(worker.read_bytes())
    with TemporaryDirectory(prefix="siant-wave-gap-") as tmp:
        out = Path(tmp)/f"p{n}"
        subprocess.run([sys.executable, "-BSu", WORKER, "--engine", worker, "--packed", args.packed,
                        "--norm", args.norm, "--wave", args.wave, "--positions", str(n), "--output", out],
                       check=True)
        need(digest(worker.read_bytes()) == before, "worker changed during replay")
        compare_replay(args.bundle/f"p{n}", out, n, before)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("bundle", "packed", "norm", "wave"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--replay", type=int, choices=tuple(PINS))
    args = parser.parse_args()
    if bool(args.engine) != bool(args.replay):
        parser.error("use --engine and --replay together")
    try:
        check_archive(args)
        if args.replay:
            replay(args)
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"wave gap archive: {error}\n")


if __name__ == "__main__":
    main()
