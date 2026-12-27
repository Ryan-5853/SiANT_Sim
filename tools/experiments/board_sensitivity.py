#!/usr/bin/env python3
"""One-factor virtual calibration priorities for a frozen W4A8 paired trajectory."""
import argparse
import hashlib
import subprocess
import tempfile
from pathlib import Path

import stream_timing as stream
from stream_timing import canonical, checksum, digest, load_manifest, matches, read, require, write

SCHEMA = "siant-board-sensitivity-1"
NAME = "canonical-w4a8-paired"
POINT = NAME+"-52000000.json"
SUMMARY = "5fe923ebec4aa32894b99b179ce4711f36e5ba0a550d692003d292faff9135b6"
PLANS = "2797ba59470d69fab3128b5a2cb789984bd0b5ec00b663ed1a4c4dac9d323cd6"
REFERENCE = "5a42d79274d2f90a91d5f9b2e8b0ed439a50a58237dbfbf62f22052e8196f7ee"
FIRMWARE = "0dbe579b4090634bff235a0e66b9f60cc833bf407adae66ae5d2841115b4c9dd"
MODEL = "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c"
BASE = dict(baud=3_000_000, data_Bps=52_000_000, setup_ns=2_000, ddr_Bps=320_000_000,
            gemv_ppm=1_000_000)
# 25% more service per unit. Fixed, direction and queue costs are separate.
CASES = dict(baseline={}, command=dict(baud=2_400_000), payload=dict(data_Bps=41_600_000),
             setup=dict(setup_ns=2_500), ddr=dict(ddr_Bps=256_000_000), gemv=dict(gemv_ppm=1_250_000))
SAME = ("position", "input_id", "phase", "frames", "request_bytes", "reply_bytes",
        "request_sha256", "reply_sha256", "macs", "load_bytes", "store_bytes",
        "dma_commits", "control_busy_ns")
TIMES = ("uart_busy_ns", "dma_busy_ns", "ddr_busy_ns", "cpu_busy_ns", "gemv_busy_ns",
         "dma_serial_ns", "ddr_serial_ns", "control_busy_ns", "host_read_ns")
EXTRA = ("start_ns", "end_ns", "dma_turns", "ddr_turns", "gemv_calls", "gemv_cycles", "gemv_macs")
EDGES = (127,128,255,256,383,384,510,511)


def setup(positions):
    require(type(positions) is int and positions in (16,512), "expected 16 or 512 positions")
    return dict(schema=SCHEMA, precision="w4a8", schedule="paired", norm_policy="stream", mode="timing",
                measured_hardware=False, numeric=False, positions=positions, nodes=4,
                only_named_parameter_changes=True, service_ratio=[5,4], reference_sha256=REFERENCE,
                firmware_sha256=FIRMWARE, baseline_summary_sha256=SUMMARY, image_sha256=MODEL,
                parameters={key: BASE | change for key, change in CASES.items()})


def inputs(folder):
    original = read(folder/"reference.json", REFERENCE)
    host = read(folder/"firmware.json", FIRMWARE)["host"]
    tokens = stream.PROMPT+host["generated_ids"]
    require(len(tokens) == 513 and tokens[:-1] == host["input_ids"] ==
            [r["input_id"] for r in original["steps"]], "input history mismatch")
    return original, tokens


def certify(folder):
    """Verify the earlier archive without modifying, relaunching or trusting its paths."""
    previous = read(folder/"summary.json", SUMMARY, limit=8 << 20)
    require(previous["result_sha256"][POINT] == REFERENCE and
            canonical(stream.report(folder, PLANS)) == canonical(previous), "wrong stream baseline")
    read(folder/POINT, REFERENCE)
    read(folder/"sources"/(NAME+".json"), FIRMWARE)


def serialize_range(ns, units, rate, events, term):
    # Each service rounds independently, adding less than one ns per event.
    extra = ns*rate - units*1_000_000_000
    require(0 <= extra < events*rate, f"{term} serialization outside rounding bounds")


def validate_step(case, row, old, previous, baseline):
    p = old["position"]
    tag = f"{case} position {p}"
    params = BASE | CASES[case]
    matches(row, tag, **{k:old[k] for k in SAME})
    require(set(row) == set(SAME+TIMES+EXTRA) and
            all(type(row[k]) is int and row[k] >= 0 for k in TIMES+EXTRA), f"{tag} malformed timing")
    require(previous == row["start_ns"] < row["end_ns"], f"{tag} noncontinuous clock")
    dt = row["end_ns"]-previous
    require(row["control_busy_ns"] <= dt and row["ddr_busy_ns"] <= dt and
            row["gemv_busy_ns"] <= row["cpu_busy_ns"] <= 4*dt and
            row["uart_busy_ns"] <= 4*dt and row["dma_busy_ns"] <= 4*dt, f"{tag} impossible service")
    nodes = old["nodes"]
    rx = sum(n["reply_bytes"] for n in nodes)
    tx = sum(n["request_bytes"] for n in nodes)
    serialize_range(row["uart_busy_ns"], (tx+rx)*10, params["baud"], 2*(rx//52), tag+" UART")
    payload = row["load_bytes"]+row["store_bytes"]
    commits = row["dma_commits"]
    serialize_range(row["dma_serial_ns"], payload, params["data_Bps"], commits, tag+" OSPI")
    serialize_range(row["ddr_serial_ns"], payload+196608, params["ddr_Bps"], commits+1, tag+" DDR")
    require(row["dma_turns"] <= commits and row["ddr_turns"] <= commits+1 and
            row["dma_busy_ns"] == row["dma_serial_ns"] + params["setup_ns"]*commits+500*row["dma_turns"]
            and row["ddr_busy_ns"] == row["ddr_serial_ns"]+200*(commits+1)+100*row["ddr_turns"] and
            row["host_read_ns"] == (768300 if case == "ddr" else 614700), f"{tag} setup/turnaround")
    require(row["gemv_calls"] == 2368 and row["gemv_macs"] == 134_479_872 and
            row["gemv_cycles"] == 52*row["gemv_calls"] + 2*row["gemv_macs"]*params["gemv_ppm"]//1_000_000,
            f"{tag} GEMV cycles")
    serialize_range(row["gemv_busy_ns"], row["gemv_cycles"], 520_000_000, row["gemv_calls"], tag+" GEMV")
    if case == "baseline":
        matches(row, tag, start_ns=old["start_ns"], end_ns=old["end_ns"], ddr_busy_ns=old["ddr_busy_ns"],
                **{k:sum(node[k] for node in nodes) for k in ("uart_busy_ns", "cpu_busy_ns", "dma_busy_ns")})
    else:
        require(row["cpu_busy_ns"]-row["gemv_busy_ns"] ==
                baseline["cpu_busy_ns"]-baseline["gemv_busy_ns"], f"{tag} other CPU work changed")
        for factor, k in (("command","uart_busy_ns"), ("payload","dma_serial_ns"),
                          ("gemv","gemv_busy_ns"), ("ddr","ddr_serial_ns")):
            if factor == case:
                require(row[k] > baseline[k], f"{tag} no cost change")
            else:
                require(row[k] == baseline[k], f"{tag} unintended service change {k}")
    return row["end_ns"]


def validate(data, case, ref, positions, baseline):
    matches(data, "case", name=case, parameters=BASE | CASES[case], layout_sha256=ref["layout_sha256"])
    rows = data["steps"]
    require(len(rows) == positions and data["pages"] == ref["pages"][:positions//16], "page mismatch")
    source = ref if positions == 512 else ref["pages"][0]
    matches(data, "complete wire stream", request_sha256=source["request_sha256"],
            reply_sha256=source["reply_sha256"])
    prior = 0
    for i, row in enumerate(rows):
        prior = validate_step(case, row, ref["steps"][i], prior, baseline[i] if baseline else None)
    matches(data["end"], "end of trajectory", positions=positions, end_ns=prior, ttft_ns=rows[4]["end_ns"])


def measure(engine, image, name, tokens, ref, baseline, work):
    count = len(tokens)-1
    rows, pages = [], []
    q, r, page_q, page_r = (hashlib.sha256() for _ in range(4))
    with subprocess.Popen(["timeout", "900", engine, name, image, str(count)], cwd=work,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            proc.stdin.write("".join(f"{t}\n" for t in tokens).encode("ascii"))
            proc.stdin.close()
            params = stream.read_line(proc.stdout)
            require(canonical(params) == canonical(BASE | CASES[name]), f"wrong parameters for {name}")
            for i in range(count):
                row = stream.read_line(proc.stdout)
                old = ref["steps"][i]
                for key, whole, page in (("request",q,page_q), ("reply",r,page_r)):
                    length = old[key+"_bytes"]
                    require(row[key+"_bytes"] == length, f"{name}: wrong {key} length at {i}")
                    raw = proc.stdout.read(length)
                    require(len(raw) == length, f"{name}: short {key} stream at {i}")
                    row[key+"_sha256"] = digest(raw)
                    whole.update(raw)
                    page.update(raw)
                validate_step(name, row, old, rows[-1]["end_ns"] if rows else 0,
                              baseline[i] if baseline else None)
                rows.append(row)
                if (i+1) % 16 == 0:
                    pages.append(dict(past=i-15, count=16, request_sha256=page_q.hexdigest(),
                                      reply_sha256=page_r.hexdigest()))
                    page_q, page_r = hashlib.sha256(), hashlib.sha256()
            end = stream.read_line(proc.stdout)
            require(not proc.stdout.read(1) and proc.wait(timeout=30) == 0, "bad final marker")
        finally:
            if proc.poll() is None:
                proc.kill()
    result = dict(name=name, parameters=params, steps=rows, pages=pages, end=end,
                  layout_sha256=checksum(Path(work)/"layout.json"),
                  request_sha256=q.hexdigest(), reply_sha256=r.hexdigest())
    validate(result, name, ref, count, baseline)
    return result


def metrics(rows):
    """First output is the fifth completed position. The rest are decode intervals."""
    def group(lo, hi):
        elapsed = rows[hi-1]["end_ns"]-rows[lo]["start_ns"]
        return dict(first=lo, last=hi-1, duration_ns=elapsed, mean_ns=elapsed/(hi-lo))
    n = len(rows)
    intervals = dict(ttft=group(0,5), steady=group(5,n))
    for i in range(0,n,128):
        intervals[f"block_{i//128}"] = group(max(i,5), min(i+128,n))
    return dict(intervals=intervals, ttft_ns=intervals["ttft"]["duration_ns"],
                tokens_per_second=1e9/intervals["steady"]["mean_ns"],
                edges_ns={str(i):rows[i]["end_ns"]-rows[i]["start_ns"] for i in EDGES if i < n},
                service_ns={k:sum(r[k] for r in rows) for k in TIMES},
                dma_turns=sum(r["dma_turns"] for r in rows), ddr_turns=sum(r["ddr_turns"] for r in rows))


def compare(results):
    ref = results["baseline"]
    order = {}
    for seg, base in ref["intervals"].items():
        changes = []
        for name in CASES:
            if name == "baseline":
                continue
            actual = results[name]["intervals"][seg]
            delta = actual["duration_ns"]-base["duration_ns"]
            changes.append(dict(name=name, delta_ns=delta, mean_delta_ns=delta/(base["last"]-base["first"]+1),
                                latency_fraction=delta/base["duration_ns"]))
        order[seg] = sorted(changes, key=lambda x:(-x["delta_ns"], x["name"]))
    return order


def report(path):
    info = read(path/"experiment.json")
    count = info["positions"]
    expected = setup(count)
    for field in ("engine_sha256","tool_sha256"):
        expected[field] = stream.sha(info[field])
    require(canonical(info) == canonical(expected), "setup changed")
    original, _ = inputs(path)
    results, hashes = {}, {}
    base = None
    for name in CASES:
        file = path/(name+".json")
        one = read(file)
        validate(one, name, original, count, base)
        if name == "baseline":
            base = one["steps"]
        hashes[name] = checksum(file)
        results[name] = metrics(one["steps"])
    return dict(schema=SCHEMA, positions=count, experiment_sha256=checksum(path/"experiment.json"),
                measured_hardware=False, numeric=False, matched_cases=len(results),
                matched_positions=count*len(results), matched_pages=(count//16)*len(results),
                request_sha256=one["request_sha256"], reply_sha256=one["reply_sha256"],
                frames_per_case=sum(r["frames"] for r in base), cases=results,
                sha256=hashes, latency_rankings=compare(results))


def run(args):
    root = args.output
    require(not root.exists(), "use a new result directory")
    engine = args.engine.resolve(strict=True)
    image = args.image.resolve(strict=True)
    certify(args.baseline)
    require(load_manifest(image,verify_image=True)["image"]["sha256"] == MODEL, "wrong W4A8 image")
    settings = setup(args.positions)
    settings.update(engine_sha256=checksum(engine), tool_sha256=checksum(Path(__file__)))
    root.mkdir(parents=True)
    for source, target in ((args.baseline/POINT,"reference.json"),
                           (args.baseline/"sources"/(NAME+".json"),"firmware.json")):
        with (root/target).open("xb") as out:
            out.write(source.read_bytes())
    original, tokens = inputs(root)
    write(root/"experiment.json", settings)
    base = None
    for name in CASES:
        print("start", name, flush=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            one = measure(engine, image.parent/"weights.bin", name, tokens[:args.positions+1], original, base, tmp)
        if name == "baseline":
            base = one["steps"]
        write(root/(name+".json"), one)
        values = metrics(one["steps"])
        print("verified", name, values["ttft_ns"], values["tokens_per_second"], end=" ")
        print(one["request_sha256"], one["reply_sha256"], flush=True)
    require(checksum(engine) == settings["engine_sha256"] and
            checksum(Path(__file__)) == settings["tool_sha256"], "driver changed while running")
    write(root/"summary.json", report(root))
    print("summary", checksum(root/"summary.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path, help="new folder for a bounded six-case run")
    action.add_argument("--check", type=Path, help="recompute an archived summary without the model")
    parser.add_argument("--sha256", help="trusted summary SHA-256 for --check")
    parser.add_argument("--baseline", type=Path, help="frozen twelve-case stream timing archive")
    parser.add_argument("--image", type=Path, help="canonical W4A8 manifest.json")
    parser.add_argument("--engine", type=Path, help="test-only board-sensitivity executable")
    parser.add_argument("--positions", type=int, choices=(16,512), help="default 512, 16 for regression")
    args = parser.parse_args()
    params = args.baseline, args.engine, args.image
    if args.check:
        if any(params) or args.positions is not None or not args.sha256:
            parser.error("--check requires only the folder and its --sha256")
        expected = read(args.check/"summary.json", stream.sha(args.sha256))
        require(canonical(report(args.check)) == canonical(expected), "changed sensitivity report")
        print("verified", expected["matched_cases"], "cases", expected["matched_positions"], "positions")
    else:
        if not all(params) or args.sha256 is not None:
            parser.error("--output requires --engine, --baseline and --image")
        args.positions = args.positions or 512
        run(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f"board sensitivity: {error}") from error
