"""Derive metrics and optional Chrome Trace Events from the native observation log."""

import struct
from collections import defaultdict

STARTS = {"request_start", "response_start", "instruction_start", "transfer_start"}
OPS = {4: "WAIT", 16: "LOAD", 17: "STORE", 20: "LOAD_ASYNC", 21: "STORE_ASYNC",
       33: "GEMV.I8", 35: "ADD", 36: "MUL", 38: "RMSNORM", 40: "SILU", 41: "ROPE",
       42: "QUANTIZE", 43: "DEQUANTIZE.I32", 44: "ATT_STEP", 45: "ATT_END", 46: "UNPACK4",
       128: "PREFETCH", 129: "RESERVE", 130: "FLUSH"}


def describe_plan(plan, nodes):
    """Describe ownership and exact slices straight from the fixed W8A8 records."""
    spaces = defaultdict(list)
    for obj in plan["allocations"]:
        owner = obj["node"]
        scope = "" if owner is None else f"node.{owner}."
        obj["key"] = f"{scope}{obj['space']}.{obj['id']}"
        spaces[owner].append(obj)
    plan["partitions"] = [{k: n[k] for k in ("node", "first_row", "rows")} for n in nodes]
    order = defaultdict(int)
    for batch in plan["batches"]:
        endpoint = batch["endpoint"]
        node = endpoint & 31
        order[endpoint] += 1
        batch.update(node=node, endpoint_order=order[endpoint], reads=[], writes=[],
                     ranges=[], windows=[])
        block = batch["block"]
        if block is not None:
            start = block * plan["tile_rows"]
            batch["first_row"] = nodes[node]["first_row"] + start
            batch["rows"] = min(plan["tile_rows"], nodes[node]["rows"] - start)

        def access(direction, owner, address, size):
            for obj in spaces[owner]:
                offset = address - obj["address"]
                if 0 <= offset and offset + size <= obj["valid_bytes"]:
                    if obj["key"] not in batch[direction]:
                        batch[direction].append(obj["key"])
                    batch["ranges"].append({"instruction": i, "key": obj["key"],
                                            "access": direction, "offset": offset, "bytes": size})
                    return
            raise RuntimeError(f"batch {batch['batch']} record {i} outside allocation")

        def window(w, generation, size, before, after, write, slot=None):
            key = f"window.{w}.{generation}"
            batch["writes" if write else "reads"].append(key)
            batch["windows"].append({"instruction": i, "window": w, "generation": generation,
                                     "key": key, "bytes": size, "before": before, "after": after,
                                     "local_release_event": slot})

        for i, record in enumerate(batch["records"]):
            op, a = record["op"], record["args"]
            if op == 128:  # PREFETCH
                access("reads", None, a[2] + (a[3] << 32), a[4])
                window(a[0], a[1], a[4], "free", "input_ready", True)
            elif op == 129:  # RESERVE
                window(a[0], a[1], a[2], "free", "output_reserved", True)
            elif op == 130:  # FLUSH
                window(a[0], a[1], a[4], "output_ready", "free", False)
                access("writes", None, a[2] + (a[3] << 32), a[4])
            elif op in (16, 20):
                window(a[1], a[2], a[3], "input_ready", "free", False, a[4] or None)
                access("writes", node, a[0], a[3])
            elif op in (17, 21):
                access("reads", node, a[0], a[3])
                window(a[1], a[2], a[3], "output_reserved", "output_ready", True, a[4] or None)
            elif op == 33:  # GEMV.I8
                access("reads", node, a[1], a[3] * a[4])
                access("reads", node, a[2], a[4])
                access("writes", node, a[0], a[3] * 4)
            elif op == 43:  # DEQUANTIZE.I32
                access("reads", node, a[1], a[3] * a[4] * 4)
                access("reads", node, a[2], a[4] * 4)
                access("reads", node, a[5], a[3] * 4)
                access("writes", node, a[0], a[3] * a[4] * 4)
            elif op != 4:  # WAIT has no memory operands.
                raise RuntimeError(f"unknown W8A8 plan opcode {op}")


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


def trace_writer(repetition, count, emit):
    """Build a Chrome interval sink shared by in-memory and streamed ledgers."""
    process_ids = set()
    thread_ids = {}

    def interval(group, resource, label, begin, end, event, category):
        if emit and end > begin:
            # Chrome and Perfetto expect integer identities. Repetitions
            # share a zero origin, but never share processes or threads.
            pid = (repetition - 1) * (count + 1) + group + 1
            if pid not in process_ids:
                process_ids.add(pid)
                name = "shared" if group == 0 else f"node {group - 1}"
                emit({"ph": "M", "cat": "__metadata", "pid": pid, "tid": 0,
                               "ts": 0, "name": "process_name",
                               "args": {"name": f"run {repetition} / {name}"}})
            key = (pid, resource)
            if key not in thread_ids:
                # The fixed plans use at most 16 windows plus 2 shared lanes
                # or 5 lanes on a single MCU.
                tid = 64 * pid + 1 + sum(other == pid for other, _ in thread_ids)
                thread_ids[key] = tid
                emit({"ph": "M", "cat": "__metadata", "pid": pid, "tid": tid,
                               "ts": 0, "name": "thread_name", "args": {"name": resource}})
            args = {key: event[key] for key in ("node", "batch", "block", "instruction",
                    "window", "generation", "bytes", "reason", "attempt", "incomplete",
                    "position", "layer", "kv_head", "stage", "origin", "cost") if key in event}
            args.update({"repetition": repetition, "start_ns": begin, "end_ns": end,
                         "resource": resource})
            emit({"ph": "X", "pid": pid, "tid": thread_ids[key], "name": label,
                           "cat": category, "ts": begin / 1000, "dur": (end - begin) / 1000,
                           "args": args})

    return interval


def summarize(result, events, plan, repetition, trace):
    # The C++ queue's step number preserves same-time order across batches.
    events.sort(key=lambda e: e["step"])
    phases = plan["batches"]
    elapsed = result["sim_time_ns"]
    nodes = result["nodes"]
    chrome = []
    interval = trace_writer(repetition, len(nodes), chrome.append if trace else None)
    lanes = defaultdict(list)
    waiting = defaultdict(int)
    windows = {}
    blocked = {}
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
                if record["op"] == 33 and record["fmt"] == 1:
                    event["op"] = "GEMV.F32"
                if record["op"] == 43 and record["fmt"] == 2:
                    event["op"] = "DEQUANTIZE.I8"
        op = record["op"] if record else None
        if kind in STARTS:
            if event["end_ns"] > elapsed:
                event["scheduled_end_ns"] = event["end_ns"]
                event["end_ns"] = elapsed
                event["incomplete"] = True
            begin, end = event["start_ns"], event["end_ns"]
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
            if resource == "cpu" and op is not None and 32 <= op <= 46:
                lanes[(node, "compute")].append((begin, end))
                if op == 33:
                    nodes[node]["gemv_calls"] += 1
        if kind == "wait_start":
            blocked[node] = event
        if kind == "wait_end":
            blocked.pop(node)
            event["reason"] = "waiting_for_dma"
            nodes[node]["wait_ns"] += event["end_ns"] - event["start_ns"]
            interval(node + 1, "wait", "WAIT", event["start_ns"], event["end_ns"], event, "wait")
        if "window" in event:
            ticket = (event["window"], event["generation"])
            if (op == 128 and kind == "transfer_start") or (op == 129 and kind == "instruction_end"):
                windows[ticket] = event
            if op in (16, 20, 130) and kind == "transfer_end":
                start = windows.pop(ticket)["time_ns"]
                window_time += event["time_ns"] - start
                interval(0, f"window-{ticket[0]}", f"generation {ticket[1]}", start,
                         event["time_ns"], event, "window")
    if result["status"] == "OK" and (windows or blocked):
        raise RuntimeError("unreleased window or WAIT at successful end")
    # On an aborted run report only the part of live intervals that was
    # actually observed. Closing an interval here never publishes DMA data.
    for (window, generation), event in windows.items():
        window_time += elapsed - event["time_ns"]
        interval(0, f"window-{window}", f"generation {generation}", event["time_ns"],
                 elapsed, dict(event, incomplete=True), "window")
    for node, event in blocked.items():
        nodes[node]["wait_ns"] += elapsed - event["time_ns"]
        interval(node + 1, "wait", "WAIT", event["time_ns"], elapsed,
                 dict(event, incomplete=True, reason="waiting_for_dma"), "wait")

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
