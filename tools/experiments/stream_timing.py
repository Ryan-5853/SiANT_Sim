#!/usr/bin/env python3
"""Replay recorded SmolLM2 positions with the simulation's Timing engine and stream-only norms."""
import argparse
import hashlib
from math import gcd
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

from ospi_sensitivity import archive, matches, sha, ROOT, PROMPT, DIGESTS, BASE, SCHEDULES
from siant_image import checked_open, require, canonical, read_json, load_manifest, REVISION

PRECISIONS = ("w4a8", "w8a8", "f32")
RATES = (BASE, 52_000_000)
LAB_HASH = "6c20fbdc6d26a86b2aa5a3d59bd09a228f8767b53fce49ebc55a755aadd2b6e3"
SCHEMA = "siant-decoder-stream-timing-1"
WINDOWS = 8
PAGE = 16
COUNT = 512
SHARED = ("ddr_busy_ns", "control_busy_ns", "window_total_ns")
BY_NODE = ("cpu_busy_ns", "uart_busy_ns", "dma_busy_ns", "compute_busy_ns",
           "dma_queue_ns", "wait_ns", "overlap_ns", "request_bytes", "reply_bytes")
COUNTS = ("frames", "request_bytes", "reply_bytes", "adjacent_start_reversals",
          "load_bytes", "store_bytes", "dma_commits", "dma_segments", "macs",
          "kv_read_bytes", "kv_write_bytes", "norm_read_bytes", "host_ddr_read_bytes",
          "host_read_ns", "ddr_wait_ns", "control_wait_ns", *SHARED)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(data):
    return canonical(data).encode("ascii")


def write(path, data):
    with path.open("xb") as output:
        output.write(encoded(data)+b"\n")


def read(path, expected=None, limit=4 << 20):
    with checked_open(path, limit=limit) as fd:
        raw = fd.read(limit+1)
    require(len(raw) <= limit and (expected is None or digest(raw) == expected), f"invalid {path}")
    return read_json(raw)


def checksum(path):
    state = hashlib.sha256()
    with checked_open(path, limit=128 << 20) as fd:
        while block := fd.read(1 << 20):
            state.update(block)
    return state.hexdigest()


def trajectory(host, precision, schedule, plan):
    """Use only already recorded IDs. Neither branch performs sampling here."""
    matches(host, "recorded execution", ok=True, positions=COUNT, precision=precision,
            schedule=schedule, image_sha256=DIGESTS[precision], hardware_verified=False)
    ids, chosen = host["input_ids"], host["generated_ids"]
    require(type(ids) is list and type(chosen) is list and len(ids) == COUNT and len(chosen) == COUNT-4
            and ids == PROMPT + chosen[:-1] and all(type(i) is int and 0 < i < 49152 for i in ids+chosen),
            "expected 512 inputs and 508 non-EOS selections")
    require(len(host["steps"]) == COUNT, "short host history")
    for i, row in enumerate(host["steps"]):
        matches(row, "host step", position=i, phase="prefill" if i < 5 else "decode", input_id=ids[i])
        require(type(row["batches"]) is int and 0 < row["batches"] <= 65536, "bad host batch count")
        if i >= 4:
            matches(row, "recorded argmax", top1=chosen[i-4])
    matches(plan, "plan provenance", image_sha256=host["image_sha256"],
            checkpoints_sha256=host["checkpoints_sha256"])
    steady = plan["steady"]
    matches(steady, "whole plan", past=0, count=COUNT, input_ids_sha256=digest(encoded(ids)),
            exact_stdout_equal=True)
    matches(steady["layout"], "DDR layout", layout_sha256=host["layout_sha256"])
    require(len(steady["pages"]) == COUNT//PAGE, "expected 32 continuous pages")
    for i, p in enumerate(steady["pages"]):
        matches(p, "continuous page", past=i*PAGE, count=PAGE)
        sha(p["decode"]["request_sha256"])
    return ids, chosen


def command_profile(folder):
    hw = read(folder/"lab-4.json", LAB_HASH)
    require(hw["id"] == "lab-4", "bad hardware")
    return hw["command"]


def check_uart(node, command, label):
    """Bound serialized time for one MCU. Each request has one 52-byte reply."""
    baud, bits, limit = (command[k] for k in ("baud", "bits_per_byte", "max_records"))
    require(all(type(v) is int and v > 0 for v in (baud, bits, limit)) and limit <= 16,
            "invalid command link")
    tx, rx, busy = (node[k] for k in ("request_bytes", "reply_bytes", "uart_busy_ns"))
    require(all(type(v) is int and v >= 0 for v in (tx, rx, busy)), label+" UART counters")
    frames, tail = divmod(rx, 52)
    records, partial = divmod(tx - frames*20, 32)
    require(not tail and not partial and frames <= records <= frames*limit, label+" UART frame sizes")

    unit = bits*1_000_000_000
    def serial(size):
        return (size*unit + baud-1)//baud

    # Replies round separately at a known size. Each request rounds up
    # independently by at most (baud-gcd(unit, baud))/baud nanoseconds.
    request_ns = busy - frames*serial(52)
    slack = request_ns*baud - tx*unit
    require(0 <= slack <= frames*(baud-gcd(unit, baud)), label+" UART serialization")

    # A one-record change costs floor or ceil of the 32-byte duration.
    # Bound the unknown frame mix from both all-short and all-long frames.
    for n in (1, limit):
        delta = records - n*frames
        span = request_ns - frames*serial(20+32*n)
        lower, upper = delta*(32*unit//baud), delta*serial(32)
        require(min(lower, upper) <= span <= max(lower, upper), label+" UART record mix")


def check_step(row, host, i, previous, command):
    matches(row, "simulation position", position=i, input_id=host["input_ids"][i],
            phase="prefill" if i < 5 else "decode", start_ns=previous,
            frames=host["steps"][i]["batches"], host_ddr_read_bytes=49152*4, host_read_ns=614700,
            kv_read_bytes=(i+1)*46080, kv_write_bytes=46080, norm_read_bytes=61*576*4)
    require(all(type(row[k]) is int and row[k] >= 0 for k in (*COUNTS, "end_ns")), "position counters")
    dt = row["end_ns"]-row["start_ns"]
    require(0 < row["host_read_ns"] <= row["ddr_busy_ns"] <= dt and
            0 < row["control_busy_ns"] <= dt and 0 < row["window_total_ns"] <= WINDOWS*dt and
            52*row["frames"] <= row["request_bytes"] <= 532*row["frames"] and
            row["reply_bytes"] == 52*row["frames"] and len(row["nodes"]) == 4 and
            row["adjacent_start_reversals"] < row["frames"],
            "service time or frame size")
    for endpoint, node in enumerate(row["nodes"]):
        check_uart(node, command, f"position {i} endpoint {endpoint}")
        require(all(type(node[k]) is int and node[k] >= 0 for k in BY_NODE), "node counters")
        require(node["overlap_ns"] <= node["compute_busy_ns"] <= node["cpu_busy_ns"] <= dt and
                node["overlap_ns"] <= node["dma_busy_ns"] <= dt and node["uart_busy_ns"] <= dt,
                "node duration")
    mcu = sum(n["request_bytes"] for n in row["nodes"])
    replies = sum(n["reply_bytes"] for n in row["nodes"])
    require(row["request_bytes"]-mcu == row["reply_bytes"]-replies > 0 and
            row["control_busy_ns"] == (row["reply_bytes"]-replies)//52 * 3040,
            "shared control frames")
    return row["end_ns"]


def check_page(page, previous, rows, expected):
    frames = sum(s["frames"] for s in rows)
    matches(page, "page", past=rows[0]["position"], count=PAGE)
    require(len(rows) == PAGE and page["request_sha256"] == expected["decode"]["request_sha256"],
            "raw request hash differs from the continuous planner")
    sha(page["reply_sha256"])
    matches(expected["decode"], "frame volume", frames=frames, request_bytes=sum(s["request_bytes"] for s in rows))
    counters = expected["counters"]
    for k in ("dma_commits", "dma_segments", "load_bytes", "store_bytes"):
        matches(counters, "wire counter", **{k: sum(s[k] for s in rows)})
    matches(counters, "per-node bytes",
            mcu_bytes=[sum(s["nodes"][i]["request_bytes"] for s in rows) for i in range(4)])
    require(previous is None or previous["past"] + PAGE == page["past"], "noncontiguous page")


def read_line(stream):
    row = stream.readline(65537)
    require(row.endswith(b"\n") and len(row) <= 65536, "invalid or missing marker")
    return read_json(row)


def execute(engine, model, precision, schedule, rate, image, prompt, selections, folder, on_step):
    """Each JSON marker delimits two contiguous binary streams, in logical plan order."""
    args = [engine, model, precision, schedule, str(rate), image, str(len(selections))]
    with subprocess.Popen(args, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        alarm = threading.Timer(3600, proc.kill)
        alarm.start()
        try:
            proc.stdin.write("".join(f"{x}\n" for x in prompt+selections).encode("ascii"))
            proc.stdin.close()
            header = read_line(proc.stdout)
            matches(header, "timing engine", precision=precision, schedule=schedule,
                    norm_policy="stream", data_Bps=rate)
            for i in range(len(prompt)+len(selections)-1):
                row = read_line(proc.stdout)
                chunks = []
                for k in ("request_bytes","reply_bytes"):
                    size = row[k]
                    require(type(size) is int and 52 <= size <= 65536*532, "frame block size")
                    raw = proc.stdout.read(size)
                    require(len(raw) == size, "truncated frame block")
                    chunks.append(raw)
                on_step(i, row, *chunks)
            end = read_line(proc.stdout)
            require(not proc.stdout.read(1) and proc.wait(timeout=30) == 0, "bad engine termination")
            return header, end
        finally:
            alarm.cancel()
            if proc.poll() is None:
                proc.kill()


def measure(engine, image, host, steady, positions, rate, folder, command):
    steps, pages = [], []
    rq, rp, whole_req, whole_rep = [hashlib.sha256() for _ in range(4)]

    def collect(i, row, request, reply):
        nonlocal rq, rp
        check_step(row, host, i, steps[-1]["end_ns"] if i else 0, command)
        whole_req.update(request)
        whole_rep.update(reply)
        rq.update(request)
        rp.update(reply)
        row.update(request_sha256=digest(request), reply_sha256=digest(reply))
        steps.append(row)
        if (i+1) % PAGE == 0:
            page = dict(past=i+1-PAGE, count=PAGE, request_sha256=rq.hexdigest(), reply_sha256=rp.hexdigest())
            check_page(page, pages[-1] if pages else None, steps[-PAGE:], steady["pages"][len(pages)])
            pages.append(page)
            rq, rp = hashlib.sha256(), hashlib.sha256()

    header, end = execute(engine, "smollm2", host["precision"], host["schedule"], rate, image, PROMPT,
                          host["generated_ids"][:positions-4], folder, collect)
    matches(end, "completed playback", positions=positions, sim_time_ns=steps[-1]["end_ns"],
            ttft_ns=steps[4]["end_ns"])
    return dict(header=header, end=end, steps=steps, pages=pages,
                request_sha256=whole_req.hexdigest(), reply_sha256=whole_rep.hexdigest())

def validate(run, host, plan, rate, positions, command):
    steady, header = plan["steady"], run["header"]
    rows, pages = run["steps"], run["pages"]
    matches(header, "layout", precision=host["precision"], schedule=host["schedule"], norm_policy="stream",
            ddr_bytes=host["ddr_bytes"], data_Bps=rate)
    matches(steady["layout"], "allocation", locals_sha256=digest(encoded(header["locals"])),
            layout_sha256=run["layout_sha256"])
    require(0 < header["peak_axi"] <= 262144 and 0 < header["peak_dtcm"] <= 98304 and
            len(rows) == positions and len(pages) == positions//PAGE, "bad capacity")
    previous = 0
    for i, row in enumerate(rows):
        previous = check_step(row, host, i, previous, command)
        sha(row["request_sha256"])
        sha(row["reply_sha256"])
    matches(run["end"], "times", positions=positions, sim_time_ns=previous, ttft_ns=rows[4]["end_ns"])
    for i, page in enumerate(pages):
        check_page(page, pages[i-1] if i else None, rows[i*PAGE:(i+1)*PAGE], steady["pages"][i])
    sha(run["reply_sha256"])
    sha(run["request_sha256"])
    if positions == PAGE:
        matches(pages[0], "whole first page", request_sha256=run["request_sha256"], reply_sha256=run["reply_sha256"])
    if positions == COUNT:
        matches(steady["planner"], "whole requests", request_sha256=run["request_sha256"],
                frames=sum(s["frames"] for s in rows), request_bytes=sum(s["request_bytes"] for s in rows))
        for key in ("dma_segments", "dma_commits", "load_bytes", "store_bytes"):
            matches(host, "complete host workload", **{key: sum(s[key] for s in rows)})


def summarize(rows):
    n = len(rows)
    duration = rows[-1]["end_ns"] - rows[0]["start_ns"]
    result = {k: sum(s[k] for s in rows) for k in COUNTS}
    nodes = []
    for i in range(4):
        node = {k: sum(s["nodes"][i][k] for s in rows) for k in BY_NODE}
        for lane in ("cpu", "dma", "uart"):
            busy = node[lane+"_busy_ns"]
            node[lane+"_idle_ns"] = duration-busy
            node[lane+"_utilization"] = busy/duration
        nodes.append(node)
    for lane in ("ddr","control"):
        busy = result[lane+"_busy_ns"]
        result[lane+"_idle_ns"] = duration-busy
        result[lane+"_utilization"] = busy/duration
    result.update(first_position=rows[0]["position"], last_position=rows[-1]["position"], positions=n,
                  duration_ns=duration, mean_position_ns=duration/n, nodes=nodes,
                  ddr_read_bytes=result["load_bytes"]+result["host_ddr_read_bytes"],
                  ddr_write_bytes=result["store_bytes"],
                  window_occupancy_fraction=result["window_total_ns"]/(duration*WINDOWS))
    for lane in ("cpu", "dma", "uart"):
        key = lane+"_utilization"
        # Frozen reports add the four binary64 ratios from node 0 to 3.
        # Python 3.12+ sum() can round differently via compensated summation.
        total = 0.0
        for node in nodes:
            total += node[key]
        result[key+"_mean"] = total/4
        result[key+"_peak"] = max(node[key] for node in nodes)
    return result


def analyze(run):
    """Selection zero follows position four. Only later intervals are steady decode."""
    rows = run["steps"]
    intervals = sorted(s["end_ns"]-s["start_ns"] for s in rows[5:])
    require(len(intervals) % 2 == 1, "expected a whole number of 16-step pages")
    decode = summarize(rows[5:])
    groups = []
    for first in range(0, len(rows), 128):
        part = summarize(rows[max(5,first):first+128])
        part["tokens_per_second"] = 1e9/part["mean_position_ns"]
        groups.append(part)
    indices = [i for i in (0,4,5,127,128,255,256,383,384,510,511) if i < len(rows)]
    return dict(ttft_ns=rows[4]["end_ns"], replayed_selections=len(rows)-4,
                tokens_per_second=len(intervals)*1e9/decode["duration_ns"],
                token_interval_median_ns=intervals[len(intervals)//2],
                token_interval_p95_ns=intervals[(95*len(intervals)-1)//100],
                all_positions=summarize(rows), prefill=summarize(rows[:5]), steady=decode,
                steady_by_128=groups, selected_positions=[summarize([rows[i]]) for i in indices],
                request_sha256=run["request_sha256"], reply_sha256=run["reply_sha256"])


def evidence(root, key, source):
    # Never regenerate a reference from a timing result.
    expected = source["cases"][key]
    old = read(root/(key+".json"), expected["vintage_host_sha256"])
    matches(old, "recorded firmware", norm_policy="stream", transport="host", timed=False)
    host = old["host"]
    _, precision, schedule = key.split("-")
    trajectory(host, precision, schedule, expected)
    return host


def point(key, rate):
    return f"{key}-{rate}.json"


def names(precisions):
    return [f"canonical-{p}-{s}" for p in precisions for s in SCHEDULES]


def compare(results, precisions, rates):
    diffs = []
    for rate in rates:
        for prec in precisions:
            a,b = (results[point("canonical-"+prec+"-"+s, rate)] for s in SCHEDULES)
            diffs.append(dict(precision=prec, data_Bps=rate,
                              paired_over_pipeline=b["tokens_per_second"]/a["tokens_per_second"],
                              ttft_saved_ns=a["ttft_ns"]-b["ttft_ns"],
                              frames_saved=a["all_positions"]["frames"]-b["all_positions"]["frames"]))
    if len(rates) == 2:
        for key in names(precisions):
            a,b = (results[point(key, rate)] for rate in rates)
            for k in ("request_sha256","reply_sha256"):
                require(a[k] == b[k], f"data rate altered {key} {k}")
            for k in ("frames", "request_bytes", "reply_bytes", "load_bytes", "store_bytes",
                      "kv_read_bytes", "kv_write_bytes", "norm_read_bytes", "macs"):
                require(a["all_positions"][k] == b["all_positions"][k], f"workload changed: {key} {k}")
    return diffs


def report(folder, trusted):
    cfg = read(folder/"experiment.json")
    match_setup(cfg, trusted)
    sources = folder/"sources"
    plans = read(sources/"plans.json", trusted)
    command = command_profile(sources)
    verified = archive(sources/"acceptance.json", sources/"verify-clocks.json")
    require(canonical(verified) == canonical(cfg["clock_source"]) and
            verified["data_phase_upper_Bps"]*80//100 == RATES[1], "OSPI provenance")
    results, hashes = {}, {}
    for key in names(cfg["precisions"]):
        host = evidence(sources, key, plans)
        for rate in cfg["rates"]:
            path = point(key,rate)
            run = read(folder/path)
            validate(run,host,plans["cases"][key],rate,cfg["positions"],command)
            results[path] = analyze(run)
            hashes[path] = checksum(folder/path)
    return dict(schema=SCHEMA, experiment_sha256=checksum(folder/"experiment.json"),
                points=results, result_sha256=hashes, comparison=compare(results,cfg["precisions"],cfg["rates"]))


def match_setup(cfg, trusted):
    matches(cfg, "setup", schema=SCHEMA, planner_sha256=sha(trusted), hardware_sha256=LAB_HASH,
            host_sample_ns=0,
            mode="timing", revision=REVISION, numeric=False, hardware_verified=False,
            norms="stream", kv_block=128, tile_rows=128, windows_per_node=2, nodes=4)
    require(type(cfg["positions"]) is int and cfg["positions"] in (16,512), "bad trajectory length")
    for key, choices in (("precisions", PRECISIONS), ("rates", RATES)):
        values = cfg[key]
        require(type(values) is list and values and canonical(values) == canonical([x for x in choices if x in values]),
                f"invalid or duplicate {key}")
    sha(cfg["engine_sha256"])
    sha(cfg["adapter_sha256"])
    require(cfg["image_sha256"] == {p:DIGESTS[p] for p in cfg["precisions"]}, "image hashes")


def prepare(args):
    root = args.output
    require(not root.exists(), "output must be a new directory")
    engine = args.engine.resolve(strict=True)
    require(engine.is_file() and os.access(engine,os.X_OK), "expected timing test engine")
    plans = read(args.plans,sha(args.plans_sha256))
    matches(plans, "plan comparison", schema="siant-planner-pair-audit-1")
    hw = ROOT/"configs/hardware/lab-4.json"
    require(checksum(hw) == LAB_HASH, "lab-4 changed")
    cfg = dict(schema=SCHEMA, mode="timing", revision=REVISION, numeric=False, hardware_verified=False,
               norms="stream", kv_block=128, tile_rows=128, windows_per_node=2, nodes=4,
               positions=args.positions, precisions=args.precisions, rates=args.rates,
               planner_sha256=args.plans_sha256, engine_sha256=checksum(engine),
               adapter_sha256=checksum(Path(__file__)), hardware_sha256=LAB_HASH,
               image_sha256={p:DIGESTS[p] for p in args.precisions}, host_sample_ns=0,
               assumptions="lab-4 synthetic costs. Data payload 64000000 or 80% of nominal SDR ceiling.",
               boundary="Loaded model through DDR logits read. Excludes startup, tokenization and validation reads.",
               order="Hashes concatenate complete frames by logical batch. Events use simulated concurrent arbitration.")
    match_setup(cfg,args.plans_sha256)
    for p in cfg["precisions"]:
        info = load_manifest(args.images/p/"manifest.json")
        matches(info["image"], "image", sha256=DIGESTS[p])
    for key in names(cfg["precisions"]):
        evidence(args.long,key,plans)
    clock = archive(args.acceptance,args.clocks)
    require(clock["data_phase_upper_Bps"]*80//100 == RATES[1], "unexpected SDR source")
    root.mkdir(parents=True)
    source = root/"sources"
    source.mkdir()
    cfg["clock_source"] = archive(args.acceptance,args.clocks,source)
    shutil.copyfile(hw,source/"lab-4.json")
    shutil.copyfile(args.plans,source/"plans.json")
    for key in names(cfg["precisions"]):
        shutil.copyfile(args.long/(key+".json"), source/(key+".json"))
    write(root/"experiment.json",cfg)
    return cfg, plans, engine


def run(args):
    cfg,plans,engine = prepare(args)
    command = command_profile(args.output/"sources")
    for rate in cfg["rates"]:
        for key in names(cfg["precisions"]):
            host = evidence(args.output/"sources",key,plans)
            plan = plans["cases"][key]
            image = (args.images/host["precision"]/"weights.bin").absolute()
            path = args.output/point(key,rate)
            print("start",path.name,flush=True)
            with tempfile.TemporaryDirectory(dir=args.output) as tmp:
                data = measure(engine,image,host,plan["steady"],cfg["positions"],rate,Path(tmp),command)
                data["layout_sha256"] = checksum(Path(tmp)/"layout.json")
            validate(data,host,plan,rate,cfg["positions"],command)
            write(path,data)
            result = analyze(data)
            print("verified", path.name, result["ttft_ns"], result["tokens_per_second"],
                  result["request_sha256"], flush=True)
    require(checksum(engine) == cfg["engine_sha256"], "changed timing engine")
    result = report(args.output,args.plans_sha256)
    write(args.output/"summary.json",result)
    print("summary", checksum(args.output/"summary.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plans-sha256", required=True, help="trusted two-planner summary digest")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output",type=Path,help="fresh result directory")
    action.add_argument("--check",type=Path,help="recompute a report using its frozen local sources")
    for k in ("engine","images","long","plans","acceptance","clocks"):
        parser.add_argument("--"+k,type=Path)
    parser.add_argument("--positions",type=int,choices=(16,512))
    parser.add_argument("--precisions",nargs="+",choices=PRECISIONS)
    parser.add_argument("--rates",nargs="+",type=int,choices=RATES)
    args = parser.parse_args()
    inputs = (args.engine,args.images,args.long,args.plans,args.acceptance,args.clocks)
    if args.check:
        if any(inputs) or args.positions is not None or args.precisions is not None or args.rates is not None:
            parser.error("--check uses its archived inputs")
        output = report(args.check,args.plans_sha256)
        require(canonical(output) == canonical(read(args.check/"summary.json",limit=8<<20)), "changed summary")
        print("verified",len(output["points"]),"points")
    else:
        if not all(inputs):
            parser.error("generation needs --engine --images --long --plans --acceptance --clocks")
        args.positions = args.positions or COUNT
        args.precisions = args.precisions or list(PRECISIONS)
        args.rates = args.rates or list(RATES)
        run(args)


if __name__=="__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as error:
        print("stream timing:",error,file=sys.stderr)
        raise SystemExit(2)
