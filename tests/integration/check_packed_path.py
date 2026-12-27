"""Audit the recorded critical chain separately from the 512-step resource totals."""
from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"simulator"))
import packed
import packed_check
import packed_path as path

PHASES = set(("embedding input_norm qkv rotate_kv attention o_proj attention_residual "
              "post_norm gate_up swiglu down_proj ffn_residual final_norm lm_head").split())


def expect(ok, name):
    if not ok:
        raise ValueError("critical path: " + name)


def trace(trace_rows, ref):
    expect(len(trace_rows) == 16, "prefix")
    for i, row in enumerate(trace_rows):
        phases = row["phases"]
        expect(row["position"] == i and set(phases) == PHASES, "phase attribution")
        for group in phases.values():
            expect(set(group) == set(path.FIELDS) and all(type(v) is int and v >= 0 for v in group.values()),
                   "unsigned counter")
            path.verify(group)
            expect(group["reply_bytes"] == group["batches"]*52 and group["ties"] <= group["batches"]
                   and group["request_bytes"] >= group["reply_bytes"]
                   and (group["request_bytes"]-group["reply_bytes"])%32 == 0, "packets or ties")
        total = {k:sum(v[k] for v in phases.values()) for k in path.FIELDS}
        expect(row["total"] == total and row["host_read_ns"] == ref[i]["host_read_ns"]
               and total["elapsed_ns"]+row["host_read_ns"] == ref[i]["end_ns"]-ref[i]["start_ns"],
               "step clock")


def verify(report, pin, original, full, slow):
    expect(report["schema"] == "siant-packed-path-1" and report["hardware_verified"] is False
           and report["mode"] == "Timing" and report["trace_positions"] == 16
           and report["counters_checked"] == 512 and report["full_index_sha256"] == pin
           and report["image_sha256"] == packed.IMAGE and report["baseline_sha256"] == packed.TIMING
           and report["command_sha256"] == path.CALIBRATION and
           set(report["cases"]) == {str(k) for k in packed.RATES}, "source or scope")
    for rate in packed.RATES:
        case = report["cases"][str(rate)]
        old, new = original[rate]["steps"], full[rate]["steps"]
        trace(case["baseline"],old)
        trace(case["packed"],new)
        change = path.difference(case["baseline"],case["packed"])
        expect(change == case["delta"] and
               case["recorded_delta"] == path.resource_check(old,new,change["total"]) and
               case["recorded_latency"] == packed_check.stats(old,new), "512 position replay")
        delta = change["total"]
        saved = -delta["elapsed_ns"]
        expect(saved > 0 and delta["compute_ns"] == delta["load_bytes"] == delta["store_bytes"] == 0
               and delta["uart_ns"] < 0 and delta["ddr_queue_ns"] > 0 and delta["overlap_ns"] < 0,
               "traffic, compute or slack")
        expect(saved == {52000000:32530530, 64000000:42948240}[rate], "per-position saving")
        if rate == 52000000:
            trace(case["command"],slow)
            expect(case["command_delta"] == path.difference(case["baseline"],case["command"]) and
                   case["recorded_command_latency"] == packed_check.stats(old,slow), "slower UART control")
            for x, y in zip(slow,old,strict=True):
                expect(all(x[k] == y[k] for k in ("input_id","position","request_sha256","reply_sha256")),
                       "control trace traffic")
        else:
            expect(not any("command" in k for k in case), "unexpected control rate")


def controls(report, pin, original, full, slow):
    count = 0

    def change(target, keys, value=None):
        nonlocal count
        payload = deepcopy(target)
        obj = payload
        for key in keys[:-1]:
            obj = obj[key]
        obj[keys[-1]] = obj[keys[-1]]+1 if value is None else value
        args = [payload if x is target else x for x in (report,pin,original,full,slow)]
        try:
            verify(*args)
        except ValueError:
            count += 1
            return
        raise AssertionError("invalid path evidence accepted: "+str(keys))

    change(report,["trace_positions"],512)
    change(report,["hardware_verified"],True)
    change(report,["command_sha256"],"")
    change(slow,[511,"input_id"])
    for rate in packed.RATES:
        scope = ["cases",str(rate)]
        for branch in ("baseline","packed"):
            change(report,scope+[branch,15,"phases","down_proj","overlap_ns"])
            change(report,scope+[branch,0,"total","elapsed_ns"])
        change(report,scope+["delta","total","ddr_queue_ns"])
        change(report,scope+["recorded_latency","steady","count"])
        for k in ("end_ns","wait_ns","uart_busy_ns","control_busy_ns","dma_busy_ns","ddr_busy_ns",
                  "compute_busy_ns","overlap_ns"):
            change(full,[rate,"steps",511,k])
    return count
