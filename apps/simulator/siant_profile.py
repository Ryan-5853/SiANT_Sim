"""Derive metrics and optional Chrome Trace Events from the native observation log."""

import struct
from collections import defaultdict

STARTS = {"request_start", "response_start", "instruction_start", "transfer_start"}
OPS = {4: "WAIT", 16: "LOAD", 17: "STORE", 20: "LOAD_ASYNC", 21: "STORE_ASYNC",
       33: "GEMV.I8", 43: "DEQUANTIZE.I32", 128: "PREFETCH", 129: "RESERVE", 130: "FLUSH"}


def intersection(first, second):
    """Linear intersection of two sorted, internally disjoint sets of intervals."""
    i = j = total = 0
    while i < len(first) and j < len(second):
        a, b = first[i]
        c, d = second[j]
        total += max(0, min(b, d) - max(a, c))
        if b <= d:
            i += 1
        else:
            j += 1
    return total


def throughput(count, duration):
    return count * 10**9 / duration if duration else None


def ratio(a, b):
    return a / b if b else None


def summarize(result, events, plan, repetition, trace):
    # The C++ queue's step number preserves same-time order across batches.
    events.sort(key=lambda e: e["step"])
    phases = plan["batches"]
    elapsed = result["sim_time_ns"]
    nodes = result["nodes"]
    chrome = []
    lanes = defaultdict(list)
    waiting = defaultdict(int)
    windows = {}
    window_time = 0
    for batch in result["batches"]:
        if batch["batch"]:
            batch["block"] = phases[batch["batch"] - 1]["block"]
        batch["node"] = batch["endpoint"] & 31
    for node in nodes:
        local = [batch for batch in result["batches"] if batch["node"] == node["node"]]
        for k in ("data_read_bytes", "data_write_bytes", "ddr_read_bytes", "ddr_write_bytes",
                  "macs", "instructions", "request_frames", "response_frames"):
            node[k] = sum(b[k] for b in local)
        node["end_ns"] = max((b["end_ns"] for b in local), default=0)
        node["wait_ns"] = node["gemv_calls"] = node["longest_dma_ns"] = 0

    def interval(pid, tid, label, begin, end, event, category):
        if trace and end > begin:
            args = {key: event[key] for key in ("node", "batch", "block", "instruction",
                    "window", "generation", "bytes", "reason", "attempt") if key in event}
            args.update({"repetition": repetition, "start_ns": begin, "end_ns": end})
            chrome.append({"ph": "X", "pid": pid, "tid": tid, "name": label,
                           "cat": category, "ts": begin / 1000, "dur": (end - begin) / 1000,
                           "args": args})

    for event in events:
        kind = event["type"]
        resource = event["resource"]
        node = event["endpoint"] & 31
        event["node"] = node
        record = None
        if event["batch"]:
            phase = phases[event["batch"] - 1]
            event["block"] = phase["block"]
            if event["instruction"] is not None:
                record = phase["records"][event["instruction"]]
                event["op"] = OPS[record["op"]]
        op = record["op"] if record else None
        if kind in STARTS:
            begin, end = event["start_ns"], min(event["end_ns"], elapsed)
            delay = begin - event["ready_ns"]
            global_lane = resource in ("control", "ddr")
            lane = (None if global_lane else node, resource)
            if lanes[lane] and lanes[lane][-1][1] > begin:
                raise RuntimeError(f"overlap on exclusive resource {lane}")
            lanes[lane].append((begin, end))
            waiting[lane] += delay
            if delay:
                event["reason"] = f"{resource}_busy"
            label = event.get("op", kind)
            interval(0 if global_lane else node + 1, resource, label, begin, end, event, "service")
            if resource == "data":
                nodes[node]["longest_dma_ns"] = max(nodes[node]["longest_dma_ns"], end - begin)
            if resource == "cpu" and op in (33, 43):
                lanes[(node, "compute")].append((begin, end))
                if op == 33:
                    nodes[node]["gemv_calls"] += 1
        if kind == "wait_end":
            event["reason"] = "waiting_for_dma"
            nodes[node]["wait_ns"] += event["end_ns"] - event["start_ns"]
            interval(node + 1, "wait", "WAIT", event["start_ns"], event["end_ns"], event, "wait")
        if "window" in event:
            ticket = (event["window"], event["generation"])
            if (op == 128 and kind == "transfer_start") or (op == 129 and kind == "instruction_end"):
                windows[ticket] = event["time_ns"]
            if op in (16, 20, 130) and kind == "transfer_end":
                start = windows.pop(ticket)
                window_time += event["time_ns"] - start
                interval(0, f"window-{ticket[0]}", f"generation {ticket[1]}", start,
                         event["time_ns"], event, "window")
    if result["status"] == "OK" and windows:
        raise RuntimeError("unreleased window at successful end")

    def busy(key):
        return sum(b - a for a, b in lanes[key])

    for row in nodes:
        node = row["node"]
        row["cpu_busy_ns"] = busy((node, "cpu"))
        row["compute_busy_ns"] = busy((node, "compute"))
        row["dma_busy_ns"] = busy((node, "data"))
        row["dma_queue_ns"] = waiting[(node, "data")]
        row["uart_busy_ns"] = busy((node, "uart_tx")) + busy((node, "uart_rx"))
        row["overlap_ns"] = intersection(lanes[(node, "compute")], lanes[(node, "data")])
        row["overlap_fraction"] = ratio(row["overlap_ns"], row["dma_busy_ns"])
        row["cpu_utilization"] = ratio(row["cpu_busy_ns"], elapsed)
        row["dma_utilization"] = ratio(row["dma_busy_ns"], elapsed)
    for key in ("gemv_calls", "cpu_busy_ns", "dma_busy_ns", "overlap_ns", "wait_ns"):
        result[key] = sum(n[key] for n in nodes)
    for name in ("ddr", "control"):
        key = (None, name)
        result[name + "_busy_ns"] = busy(key)
        result[name + "_wait_ns"] = waiting[key]
        result[name + "_utilization"] = ratio(busy(key), elapsed)
    result["window_occupancy_fraction"] = ratio(window_time, elapsed * result["window_count"])
    result["overlap_fraction"] = ratio(result["overlap_ns"], result["dma_busy_ns"])
    result["macs_per_second"] = throughput(result["macs"], elapsed)
    result["ddr_Bps"] = throughput(result["ddr_read_bytes"] + result["ddr_write_bytes"], elapsed)
    result["output_f32"] = None
    if result["numeric_checked"]:
        raw = bytes.fromhex(result["output_hex"])
        result["output_f32"] = list(struct.unpack(f"<{result['rows']}f", raw))
    return chrome
