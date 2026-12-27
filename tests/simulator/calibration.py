#!/usr/bin/env python3
"""Short controls and an independent reconstruction of latency ranks from raw position clocks."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/experiments"))
import board_sensitivity as subject


def check(ok, why):
    if not ok:
        raise ValueError(why)


def rejects(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError("accepted bad input")


def synthetic():
    for n in (-1, True, 0, 16.0, 17, 511, 513):
        rejects(lambda: subject.setup(n))
    for n in (16,512):
        cases = subject.setup(n)["parameters"]
        base = cases["baseline"]
        for name, spec in cases.items():
            diff = [k for k in spec if spec[k] != base[k]]
            if name == "baseline":
                continue
            check(len(diff) == 1, "mixed factor")
            k = diff[0]
            if k in ("gemv_ppm", "setup_ns"):
                check(4*spec[k] == 5*base[k], "bad increase")
            else:
                check(5*spec[k] == 4*base[k], "bad rate")
    # Exercise independent ordering, a tie and a negative delta. Use a huge
    # prefill to catch accidentally counting the first prediction twice.
    def trajectory(offset):
        end = 0
        rows = []
        for i in range(512):
            start = end
            end += 100_000-offset if i < 5 else i+offset
            rows.append(dict.fromkeys(subject.TIMES,0) | dict(start_ns=start,end_ns=end,
                                                             dma_turns=0, ddr_turns=0))
        return subject.metrics(rows)
    values = {k: trajectory(offset) for k,offset in
              zip(subject.CASES, (0,1,3,-1,2,3), strict=True)}
    ranks = subject.compare(values)
    check([r["name"] for r in ranks["ttft"]] == ["setup","command","ddr","gemv","payload"], "ttft rank")
    check([r["name"] for r in ranks["steady"]] == ["gemv","payload","ddr","command","setup"], "decode rank")
    check(ranks["steady"][-1]["delta_ns"] == -507 and
          ranks["block_0"][0]["delta_ns"] == 3*123 and
          ranks["block_3"][0]["delta_ns"] == 3*128 and
          values["baseline"]["edges_ns"]["511"] == 511, "wrong denominator")
    subject.serialize_range(4, 1, 300_000_000, 1, "ceiling")
    rejects(lambda: subject.serialize_range(3,1,300_000_000,1,"floor"))
    rejects(lambda: subject.serialize_range(5,1,300_000_000,1,"too large"))
    print("factor isolation, ordering, signs, boundaries and rounding passed")


def engine_inputs(engine):
    with tempfile.TemporaryDirectory(prefix="board session ") as work:
        cmd = [engine,"baseline",engine,"16"]
        raw = b"504\n3575\n282\n4649\n314\n"+12*b"1\n"
        invalid = [(cmd, data) for data in
                   (b"", raw[:-1], raw+b"1\n", raw.replace(b"504",b"505"),
                    raw.replace(b"314",b"0"), raw.replace(b"314",b"49152"), raw.replace(b"314",b"31\x004"))]
        invalid += [(cmd[:-1]+[p], raw) for p in ("0","511","513","-1")]
        invalid += [([engine,"custom",engine,"16"],raw), ([engine,"command","relative","16"],raw)]
        for call, data in invalid:
            res = subprocess.run(call, input=data, capture_output=True, cwd=work, timeout=10)
            check(res.returncode == 2 and not res.stdout and not list(Path(work).iterdir()), "bad CLI accepted")
    print(len(invalid),"invalid engine inputs rejected")


def locked(path, expected):
    with path.open("rb") as src:
        raw = src.read(2 << 20)
    check(len(raw) < (2 << 20) and sha256(raw).hexdigest() == expected, f"bad {path.name}")
    return json.loads(raw)


def reconstruct(root, trust):
    summary = locked(root/"summary.json", trust)
    length = summary["positions"]
    old = locked(root/"reference.json","5a42d79274d2f90a91d5f9b2e8b0ed439a50a58237dbfbf62f22052e8196f7ee")
    original = old["steps"][:length]
    check(length in (16,512) and summary["matched_positions"] == 6*length, "short run")
    segments = {"ttft":range(5), "steady":range(5,length)}
    for i in range(0,length,128):
        segments[f"block_{i//128}"] = range(max(i,5), min(i+128,length))
    clocks = {}
    data = {}
    for case in ("baseline","command","payload","setup","ddr","gemv"):
        item = locked(root/(case+".json"),summary["sha256"][case])
        data[case] = item
        last = 0
        deltas = []
        for row, prior in zip(item["steps"], original, strict=True):
            check(all(row[k] == prior[k] for k in ("position","input_id","phase","frames",
                  "request_sha256","reply_sha256","request_bytes","reply_bytes","macs","dma_commits",
                  "load_bytes","store_bytes")), "changed workload")
            check(last == row["start_ns"] < row["end_ns"], "time discontinuity")
            if case == "baseline":
                check(row["end_ns"] == prior["end_ns"], "baseline drift")
            deltas.append(row["end_ns"]-last)
            last = row["end_ns"]
        check(item["pages"] == old["pages"][:length//16], "wrong wire pages")
        clocks[case] = {tag:sum(deltas[p] for p in segment) for tag,segment in segments.items()}
        output = summary["cases"][case]
        check(output["ttft_ns"] == sum(deltas[:5]) and
              isclose(output["tokens_per_second"], (length-5)*1e9/sum(deltas[5:]), rel_tol=1e-14),
              "TTFT or decode")
        for tag, value in clocks[case].items():
            check(value == output["intervals"][tag]["duration_ns"], "segment duration")
    for tag, segment in segments.items():
        ref = clocks["baseline"][tag]
        rank = summary["latency_rankings"][tag]
        order = sorted(set(clocks)-{"baseline"}, key=lambda name:(-clocks[name][tag],name))
        check([r["name"] for r in rank] == order, "wrong rank")
        for row in rank:
            dt = clocks[row["name"]][tag]-ref
            check(row["delta_ns"] == dt and row["latency_fraction"] == dt/ref and
                  row["mean_delta_ns"] == dt/len(segment), "delta, fraction or interval mean")
    print("independent durations, wire identity and ordering passed",length*6,"positions")
    return data, old


def faults(data, old):
    base = data["baseline"]["steps"]
    i = len(base)-1
    z = "0"*64
    cases = [("command","input_id",0), ("payload","position",True),
             ("ddr","reply_sha256",z), ("setup","request_sha256",z),
             ("gemv","frames",False), ("command","start_ns",0), ("payload","dma_turns",-1),
             ("gemv","gemv_ppm",1), ("ddr","host_read_ns",614700),
             ("command","uart_busy_ns",base[i]["uart_busy_ns"]), ("baseline","end_ns",base[i]["end_ns"]+1),
             ("setup","dma_busy_ns",0), ("gemv","gemv_busy_ns",base[i]["gemv_busy_ns"]),
             ("gemv","gemv_cycles",base[i]["gemv_cycles"]), ("ddr","ddr_serial_ns",0)]
    for case,key,value in cases:
        damaged = dict(data[case]["steps"][i])
        damaged[key] = value
        rejects(lambda: subject.validate_step(case, damaged, old["steps"][i], base[i]["start_ns"]
                if case=="baseline" else data[case]["steps"][i]["start_ns"], base[i]))
    item = deepcopy(data["ddr"])
    item["parameters"]["baud"] = 2_400_000
    rejects(lambda: subject.validate(item,"ddr",old,len(base),base))
    item = deepcopy(data["ddr"])
    item["pages"][-1]["reply_sha256"] = z
    rejects(lambda: subject.validate(item,"ddr",old,len(base),base))
    print(len(cases)+2,"late-step, profile and wire corruptions rejected")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--check", type=Path)
    parser.add_argument("--sha256")
    args = parser.parse_args()
    if bool(args.check) != bool(args.sha256):
        parser.error("--check and --sha256 must be provided together")
    synthetic()
    if args.engine:
        engine_inputs(args.engine.resolve(strict=True))
    if args.check:
        faults(*reconstruct(args.check,args.sha256))


if __name__ == "__main__":
    main()
