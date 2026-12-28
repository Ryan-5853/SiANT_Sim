"""Bounded-memory archive for external decoder images and native transaction streams."""

import hashlib
import heapq
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from statistics import median
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from pathlib import Path

from siant_image import load_manifest
from siant_language import compact, describe_access, host_events, norm_traffic
from siant_profile import (OPS, STARTS, SHARED, PRIMARY, PENDING, account, clip_service, intersection,
                           metrics as resource_totals, ratio, service, throughput, trace_writer)

FRAME_COUNTS = ("request_bytes", "response_bytes", "request_frames", "response_frames",
                "instructions")
COUNTS = (*FRAME_COUNTS, "data_read_bytes", "data_write_bytes", "ddr_read_bytes",
          "ddr_write_bytes", "macs")
NODE_TIMES = ("gemv_calls", "cpu_busy_ns", "compute_busy_ns", "dma_busy_ns", "dma_queue_ns",
              "longest_dma_ns", "uart_busy_ns", "overlap_ns", "wait_ns", "end_ns")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def check_layout(header, spec):
    """Fail closed on disagreement between the allocator and the converter."""
    model = header["model"]
    config = spec["architecture"]
    match = {"id": spec["model_id"], "precision": spec["precision"], "context": spec["context"],
             "image_bytes": spec["image"]["bytes"], "aliases": spec["aliases"],
             "theta": config["rope_theta"], "layers": config["num_hidden_layers"],
             "heads": config["num_attention_heads"], "kv_heads": config["num_key_value_heads"],
             "vocab_size": config["vocab_size"], "hidden_size": config["hidden_size"],
             "intermediate_size": config["intermediate_size"]}
    for key, value in match.items():
        if model[key] != value:
            raise RuntimeError(f"native model disagrees with manifest at {key}")
    weights = [obj for obj in header["allocations"] if obj.get("initial") == "image"]
    keys = (("id", "name"), ("dtype", "dtype"), ("shape", "shape"), ("address", "offset"),
            ("valid_bytes", "bytes"), ("alignment", "alignment"),
            ("allocated_bytes", "allocated_bytes"), ("scale", "scale"))
    if len(weights) != len(spec["tensors"]):
        raise RuntimeError("native weight count disagrees with manifest")
    for obj, asset in zip(weights, spec["tensors"], strict=True):
        if any(obj[a] != asset[b] for a, b in keys) or obj["access"] != "r":
            raise RuntimeError(f"native allocation disagrees with manifest at {asset['name']}")
    model.update({key: spec[key] for key in ("model_id", "revision", "image", "tokenizer",
                                            "converter", "quantization", "kv_dtype", "source_files")})
    for feature in ("channel_balance", "row_fit"):
        if feature in spec:
            model[feature] = spec[feature]


class Trace:
    """Merge individually serialized node streams in the native event queue's order."""

    def __init__(self, stack, folder):
        self.folder = folder
        self.files = {}
        self.serial = 0
        self.start = True
        self.raw = stack.enter_context((folder / "events.jsonl").open("x", encoding="utf-8"))
        self.chrome = stack.enter_context((folder / "trace.json").open("x", encoding="utf-8"))
        self.chrome.write('{"displayTimeUnit":"ns","traceEvents":[')
        stack.callback(self.chrome.write, "]}\n")

    def emit(self, event):
        if not self.start:
            self.chrome.write(",\n")
        self.start = False
        self.chrome.write(encode(event))

    def begin(self, stack, repetition, nodes):
        self.serial = 0
        self.repetition = repetition
        self.interval = trace_writer(repetition, nodes, self.emit)
        self.files = [stack.enter_context(tempfile.TemporaryFile(
            mode="w+t", encoding="utf-8", dir=self.folder)) for _ in range(nodes)]

    def service_interval(self, event, node):
        resource = event["resource"]
        if event["start_ns"] > event["ready_ns"]:
            event["reason"] = resource + "_busy"
        lane = 0 if resource in SHARED else node + 1
        self.interval(lane, resource, event.get("op", event["type"]), event["start_ns"],
                      event["end_ns"], event, "service")

    def batch(self, row, limit):
        for event in row.pop("events"):
            node = row["node"]
            event.update(node=node, repetition=self.repetition,
                         **{k: row[k] for k in ("block", "position", "layer", "stage", "kv_head")})
            event["step"] += self.serial
            if event["instruction"] is not None:
                rec = row["records"][event["instruction"]]
                event["op"] = {(33, 1): "GEMV.F32", (43, 2): "DEQUANTIZE.I8"}.get(
                    (rec["op"], rec["fmt"]), OPS[rec["op"]])
            if event["type"] in STARTS:
                clip_service(event, limit)
                self.service_interval(event, node)
            elif event["type"] == "wait_end":
                event["reason"] = "waiting_for_dma"
            self.files[node].write(f"{event['step']} {event['batch']} " + encode(event) + "\n")

    def finish_position(self, step, size):
        # Each node has a dependency chain covering both endpoints. The k-way
        # merge keeps only one line per node live even for a large LM head.
        for file in self.files:
            file.seek(0)
        # A single callback can emit several events at the same timestamp and
        # queue step. Preserve batch and insertion order for that tie.
        def key(line):
            number, batch, _ = line.split(" ", 2)
            return int(number), int(batch)

        for line in heapq.merge(*self.files, key=key):
            number, _, body = line.split(" ", 2)
            number = int(number)
            if number < self.serial:
                raise RuntimeError("nonmonotone native event sequence")
            self.serial = number
            self.raw.write(body)
        for file in self.files:
            file.seek(0)
            file.truncate()
        if step["host_start_ns"] is not None:
            for event in host_events(step, size, self.serial):
                event.update(repetition=self.repetition, node=0)
                self.raw.write(encode(event) + "\n")
                self.serial = event["step"]
            self.interval(0, "ddr", event["op"], event["start_ns"], event["end_ns"], event, "service")


class Metrics:
    """Calculate CPU/DMA overlap per transaction, bounded by its in-frame WAIT."""

    def __init__(self, nodes, trace, allocations, resident):
        self.objects = allocations
        self.accounted = [0] * len(nodes)
        self.trace = trace
        self.nodes = nodes
        self.weights = {o["id"]: o["valid_bytes"] for o in allocations if o["initial"] == "image"}
        self.resident = resident
        self.norms = {o["id"] for o in allocations if o.get("role") == "norm"}
        for n in nodes:
            n.update(dict.fromkeys((*COUNTS, *NODE_TIMES, "longest_window_ns"), 0))
            n["primary_ns"] = dict.fromkeys(PRIMARY, 0)
        self.live = {}
        self.occupied = 0
        self.count = Counter(dict.fromkeys((*COUNTS, "kv_read_bytes", "kv_write_bytes",
            "host_read_ns", "host_ddr_read_bytes", "host_sample_ns", "submitted_batches",
            "weight_read_bytes", "norm_read_bytes", "norm_reused_bytes",
            "host_dispatch_busy_ns", "host_dispatch_wait_ns", "host_dispatches",
            "ddr_busy_ns", "ddr_wait_ns", "control_busy_ns", "control_wait_ns"), 0))
        for tag in ("mcu_", "control_"):
            self.count.update({tag + k: 0 for k in FRAME_COUNTS})

    def frame(self, tx):
        n = self.nodes[tx["endpoint"] & 31]
        if n["end_ns"] > tx["start_ns"]:
            raise RuntimeError("overlapping transactions in a serialized node chain")
        n["end_ns"] = tx["end_ns"]
        self.count["submitted_batches"] += 1
        tag = "control_" if tx["endpoint"] & 128 else "mcu_"
        for key in COUNTS:
            self.count[key] += tx[key]
            n[key] += tx[key]
        for key in FRAME_COUNTS:
            self.count[tag + key] += tx[key]
        return n

    def startup(self, tx, events):
        # The first failed probe or RESET ends the run. No previous
        # handshakes enter its observation interval or its workload ledger.
        node = self.frame(tx)
        parts = []
        if not events:
            raise RuntimeError("missing failed handshake events")
        for event in events:
            if self.trace:
                event.update(node=node["node"], repetition=self.trace.repetition)
            if event["type"] in STARTS:
                clip_service(event, tx["end_ns"])
                lane = event["resource"]
                ready, begin, end = (event[k] for k in ("ready_ns", "start_ns", "end_ns"))
                service(parts, lane, ready, begin, end)
                if lane == "control":
                    self.count["control_busy_ns"] += end - begin
                    self.count["control_wait_ns"] += begin - ready
                elif lane in ("uart_tx", "uart_rx"):
                    node["uart_busy_ns"] += end - begin
                elif lane == "cpu":
                    node["cpu_busy_ns"] += end - begin
                else:
                    raise RuntimeError(f"unexpected handshake service {lane}")
                if self.trace:
                    self.trace.service_interval(event, node["node"])
            if self.trace:
                self.trace.raw.write(encode(event) + "\n")
        node["primary_ns"]["idle"] += tx["start_ns"]
        account(parts, tx["start_ns"], tx["end_ns"], node["primary_ns"], PENDING)
        self.accounted[node["node"]] = tx["end_ns"]

    def release(self, window, end, event):
        start, node = self.live.pop(window)
        n = self.nodes[node]
        n["longest_window_ns"] = max(n["longest_window_ns"], end - start)
        self.occupied += end - start
        if self.trace:
            i, gen = window
            self.trace.interval(0, f"window-{i}", f"generation {gen}", start, end,
                                dict(event, window=i, generation=gen), "window")

    def dispatch(self, row, limit):
        # Process the ready-to-wire prefix before testing for tx. A cutoff
        # can leave a queued or partly served batch with no physical frame.
        lane, ready, start, finish, _ = row["services"][0]
        node = row["node"]
        previous = self.accounted[node]
        wire = row["tx"]["start_ns"] if row["tx"] else limit
        end = min(finish, limit)
        if not previous <= ready <= start <= end <= wire <= limit:
            raise RuntimeError("invalid Host dispatch interval")
        if lane == "host_dispatch":
            self.count["host_dispatches"] += 1
            self.count["host_dispatch_busy_ns"] += end - start
            self.count["host_dispatch_wait_ns"] += start - ready
        else:
            self.count["host_dispatch_wait_ns"] += end - ready
        parts = self.nodes[node]["primary_ns"]
        gate = row["predecessors"] or row["position"]
        parts["barrier" if gate else "idle"] += ready - previous
        parts["barrier"] += end - ready
        parts["port_busy"] += wire - end
        self.accounted[node] = wire

    def record(self, row, limit):
        tx = row["tx"]
        if row["services"] and row["services"][0][0] in ("host_dispatch", "host_dispatch_wait"):
            self.dispatch(row, limit)
        if tx is None:
            return
        n = self.frame(tx)
        if row["tensor"] in self.weights:
            self.count["weight_read_bytes"] += tx["ddr_read_bytes"]
        loaded, reused = norm_traffic(row, tx, row["position"], self.resident, self.norms)
        self.count["norm_read_bytes"] += loaded
        self.count["norm_reused_bytes"] += reused
        if row["tensor"] in ("Kcache", "Vcache"):
            self.count["kv_read_bytes"] += tx["ddr_read_bytes"]
            self.count["kv_write_bytes"] += tx["ddr_write_bytes"]
        windows = {w["instruction"]: (w["window"], w["generation"]) for w in row["windows"]}
        compute, dma, parts = [], [], []
        node = row["node"]
        low = tx["start_ns"]
        high = min(tx["end_ns"], limit)
        previous = self.accounted[node]
        if low < previous:
            raise RuntimeError("overlapping decoder positions")
        when = min(low, max(previous, tx["ready_ns"]))
        gate = row["predecessors"] or row["position"]
        n["primary_ns"]["barrier" if gate else "idle"] += when - previous
        n["primary_ns"]["port_busy"] += low - when
        for lane, ready, start, finish, i in row["services"]:
            if lane == "host_dispatch":
                continue
            end = min(limit, finish)
            duration = end - start
            if duration < 0 or start < ready:
                raise RuntimeError("invalid native service interval")
            service(parts, lane, ready, start, end, low)
            if lane in ("control", "ddr"):
                op = row["records"][0]["op"]
                ticket = windows[0]
                self.count[lane + "_busy_ns"] += duration
                self.count[lane + "_wait_ns"] += start - ready
                if lane == "control" and op == 129 and tx["instructions"] and ticket not in self.live:
                    # RESERVE owns its output window when the request arrives.
                    self.live[ticket] = (end, node)
                elif lane == "ddr" and op == 128:
                    self.live[ticket] = (start, node)
                elif lane == "ddr" and op == 130 and finish <= limit:
                    self.release(ticket, end, row)
            elif lane == "data":
                dma.append((start, end))
                n["longest_dma_ns"] = max(n["longest_dma_ns"], duration)
                n["dma_busy_ns"] += duration
                n["dma_queue_ns"] += start - ready
                if row["records"][i]["op"] in (16, 20) and finish <= limit:
                    self.release(windows[i], end, row)
            elif lane == "cpu":
                code = row["records"][i]["op"]
                n["cpu_busy_ns"] += duration
                if 32 <= code <= 46:
                    compute.append((start, end))
                    n["compute_busy_ns"] += duration
                    n["gemv_calls"] += int(code == 33)
            elif lane == "wait":
                n["wait_ns"] += duration
                if self.trace:
                    self.trace.interval(row["node"] + 1, "wait", "WAIT", start, end,
                        dict(row, instruction=i, reason="waiting_for_dma"), "wait")
            elif lane in ("uart_tx", "uart_rx"):
                n["uart_busy_ns"] += duration
            else:
                raise RuntimeError(f"unknown service {lane}")
        n["overlap_ns"] += intersection(compute, dma)
        account(parts, low, high, n["primary_ns"], PENDING)
        self.accounted[node] = high

    def position(self, step, size):
        if step["host_start_ns"] is not None:
            duration = step["end_ns"] - step["host_start_ns"]
            self.count["ddr_busy_ns"] += duration
            self.count["host_read_ns"] += duration
            self.count["host_ddr_read_bytes"] += size
            for n in self.nodes:
                node = n["node"]
                last = self.accounted[node]
                if last > step["host_start_ns"]:
                    raise RuntimeError("Host read before all node chains drained")
                if last > step["start_ns"]:
                    n["primary_ns"]["barrier"] += step["end_ns"] - last
                else:
                    n["primary_ns"]["idle"] += step["host_start_ns"] - last
                    n["primary_ns"]["barrier"] += duration
                self.accounted[node] = step["end_ns"]
            self.count["ddr_read_bytes"] += size
        if self.trace:
            self.trace.finish_position(step, size)

    def finish(self, run, model):
        elapsed = run["sim_time_ns"]
        if self.live and run["status"] == "OK":
            raise RuntimeError("unreleased window in successful decoder run")
        for ticket in list(self.live):
            self.release(ticket, elapsed, {"incomplete": True})
        run.update(self.count)
        for n in self.nodes:
            remaining = elapsed - self.accounted[n["node"]]
            n["primary_ns"]["idle"] += remaining
            n["cpu_utilization"] = ratio(n["cpu_busy_ns"], elapsed)
            n["dma_utilization"] = ratio(n["dma_busy_ns"], elapsed)
            n["overlap_fraction"] = ratio(n["overlap_ns"], n["dma_busy_ns"])
        for key in ("gemv_calls", "cpu_busy_ns", "compute_busy_ns", "dma_busy_ns", "overlap_ns", "wait_ns"):
            run[key] = sum(n[key] for n in self.nodes)
        for name in ("ddr", "control"):
            run[name + "_utilization"] = ratio(run[name + "_busy_ns"], elapsed)
        run["window_occupancy_fraction"] = ratio(self.occupied, elapsed * run["window_count"])
        run["overlap_fraction"] = ratio(run["overlap_ns"], run["dma_busy_ns"])
        run["macs_per_second"] = throughput(run["macs"], elapsed)
        run["ddr_Bps"] = throughput(run["ddr_read_bytes"] + run["ddr_write_bytes"], elapsed)
        run["command_bytes"] = run["mcu_request_bytes"] + run["mcu_response_bytes"]
        run["control_bytes"] = run["control_request_bytes"] + run["control_response_bytes"]
        times = run["token_times_ns"]
        run["ttft_ns"] = times[0] if times else None
        run["tokens_per_second"] = (throughput(len(times) - 1, times[-1] - times[0])
                                    if len(times) > 1 else None)
        intervals = sorted(b - a for a, b in zip(times, times[1:]))
        run["token_interval_median_ns"] = median(intervals) if intervals else None
        run["token_interval_p95_ns"] = intervals[(95 * len(intervals)-1)//100] if intervals else None
        # A committed position includes the full shared embedding/LM matrix,
        # every projection, norm and per-row scale, even for prefill tokens.
        run["distinct_weight_bytes"] = sum(self.weights.values()) if run["past"] else None
        run["weight_read_factor"] = ratio(run["weight_read_bytes"], run["distinct_weight_bytes"])
        resource_totals(run, self.objects, model)


class BatchLedger:
    """Hash precisely the UTF-8 + LF bytes a full archive would have stored."""

    def __init__(self, stack, folder, suffix, mode):
        self.mode = mode
        self.file = None if mode == "digest" else f"batches{suffix}.jsonl"
        self.output = stack.enter_context((folder / self.file).open("xb")) if self.file else None
        self.total = hashlib.sha256()
        self.step = hashlib.sha256()
        self.size = self.step_size = 0

    def add(self, row):
        data = (encode(row) + "\n").encode("utf-8")
        if self.output is not None:
            self.output.write(data)
        if self.mode:
            self.total.update(data)
            self.step.update(data)
            self.size += len(data)
            self.step_size += len(data)

    def close_position(self, position, summary):
        if self.mode:
            first, last = position["first_batch"], position["last_batch"]
            digest = dict(first_batch=first, last_batch=last, batch_count=last - first + 1,
                          batches_bytes=self.step_size, batches_sha256=self.step.hexdigest())
            summary.update(digest)
            position.update(digest)
            self.step = hashlib.sha256()
            self.step_size = 0

    def metadata(self):
        if not self.mode:
            return {}
        return dict(ledger=self.mode, frame_replayable=self.file is not None,
                    batches_bytes=self.size, batches_sha256=self.total.hexdigest())


def consume(stream, folder, manifest, header, repetition, trace, save):
    """Consume a position plus its batches, retaining only one set of vectors."""
    ex, hw = manifest["experiment"], manifest["hardware"]
    model = header.pop("model")
    size = model["vocab_size"] * 4
    allocations = header.pop("allocations")
    local = defaultdict(list)
    for obj in allocations:
        scope = "" if obj["node"] is None else f"node.{obj['node']}."
        obj["key"] = f"{scope}{obj['space']}.{obj['id']}"
        if obj["node"] is not None:
            local[obj["node"]].append(obj)
    metrics = Metrics(header["nodes"], trace, allocations, header["norm_policy"] == "resident")
    order = Counter()
    suffix = "" if ex["repetitions"] == 1 else f"-{repetition}"
    report_file = "validation" + suffix + ".json"
    run = dict(header, mode=ex["mode"], id=ex["id"], repetition=repetition, positions=[],
               batch_count=0, validation_file=report_file,
               failed_batch=None, failed_index=None, detail=None, numeric_checked=False,
               numeric_valid=None)
    report = dict(schema_version="0.1", id=ex["id"], precision=ex["precision"], repetition=repetition,
                  numeric_checked=False, numeric_valid=None, max_abs_error=None, first_mismatch=None,
                  reference="External ordered binary32 comparison required")
    positions, steps = [], []
    producers = {}
    step = None

    def finish_step():
        if step is None:
            return
        metrics.position(step, size)
        for layer in step["layers"] or []:
            layer.update(producer_batch=producers[layer["layer"]], max_abs_error=None, valid=None)
        if steps:
            validation.write(",\n")
        validation.write(encode(step))
        summary = {k: v for k, v in step.items() if k not in ("logits", "layers")}
        run["positions"].append(summary)
        steps.append(dict(summary, layers=[dict(layer=i["layer"], valid=None, max_abs_error=None,
                          producer_batch=i["producer_batch"]) for i in step["layers"] or []]))
        positions[-1]["last_batch"] = run["batch_count"]
        ledger.close_position(positions[-1], summary)

    with ExitStack() as stack:
        ledger = BatchLedger(stack, folder, suffix, ex.get("ledger"))
        validation = stack.enter_context((folder / report_file).open("x", encoding="utf-8"))
        validation.write('{"steps":[')
        if trace:
            trace.begin(stack, repetition, hw["node_count"])
        for raw in stream:
            row = json.loads(raw)
            if "batch" in row:
                if step is None or row["position"] != step["position"] or row["batch"] != run["batch_count"] + 1:
                    raise RuntimeError("noncontiguous native transaction stream")
                run["batch_count"] += 1
                ep = row["endpoint"]
                order[ep] += 1
                row.update(node=ep & 31, endpoint_order=order[ep])
                describe_access(row, local)
                if trace:
                    trace.batch(row, step["end_ns"])
                metrics.record(row, step["end_ns"])
                if row["batch"] == run["failed_batch"] and row["tx"]:
                    run.update(failed_index=row["tx"]["failed_index"], detail=row["tx"]["detail"])
                if row["records"][0]["op"] == 130 and row["tensor"].endswith(".x"):
                    producers[row["layer"]] = row["batch"]
                ledger.add(row)
            elif "position" in row:
                finish_step()
                step = row
                producers.clear()
                run["failed_batch"] = row["failed_batch"]
                p = row["position"]
                positions.append(dict(position=p, phase=row["phase"], input_id=row["input_id"],
                    after_position=p-1 if p else None, first_batch=run["batch_count"] + 1))
            elif "status" in row:
                finish_step()
                run.update(row)
                break
            else:
                raise RuntimeError("unrecognized decoder stream entry")
        else:
            return None
        run["executed_numeric"] = ex["mode"] != "timing" and run["past"] > 0
        run.update(session_id=f"{ex['id']}/{repetition}", kv_valid_range=[0, run["past"]],
                   tentative_position_discarded=run["status"] != "OK" and step is not None)
        report["executed_numeric"] = run["executed_numeric"]
        validation.write("]," + encode(report)[1:] + "\n")
    run.update(batches_file=ledger.file, **ledger.metadata())
    if run["startup"] is not None:
        startup = run["startup"]
        metrics.startup(startup, run.pop("startup_events"))
        run.update(failed_index=startup["failed_index"], detail=startup["detail"])
    metrics.finish(run, model)
    if repetition == 1:
        plan = dict(schema_version="0.1", workload=ex["workload"], model=model,
                    schedule=run["schedule"], windows_per_node=run["windows_per_node"],
                    norm_policy=run["norm_policy"],
                    hardware_id=hw["id"], isa_version=hw["isa_version"], allocations=allocations,
                    positions=positions, batches_file=ledger.file, batch_count=run["batch_count"],
                    **ledger.metadata(),
                    services=["resource", "ready_ns", "start_ns", "end_ns", "instruction_or_65535"])
        save(folder / "plan.json", plan)
    report["steps"] = steps
    return run, report


@contextmanager
def decoder_processes():
    """Defer normal POSIX termination through child creation and cleanup."""
    requested = reading = False

    def checkpoint():
        if requested:
            raise SystemExit(128 + signal.SIGTERM)

    def on_term(_signum, _frame):
        nonlocal requested
        if not requested:
            requested = True
            if reading:
                checkpoint()

    @contextmanager
    def launch(argv, errors):
        nonlocal reading
        checkpoint()
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=errors,
                              text=True, encoding="utf-8") as proc:
            try:
                reading = True
                checkpoint()
                yield proc
            except BaseException:
                reading = False
                if proc.poll() is None:
                    proc.terminate()
                raise  # Popen.__exit__ waits for this child before unwinding.
            finally:
                reading = False

    # Leave an inherited ignore policy or an embedding application's custom
    # signal handler alone. Never address a process group or a saved PID.
    handle = (os.name == "posix" and threading.current_thread() is threading.main_thread()
              and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL)
    if handle:
        signal.signal(signal.SIGTERM, on_term)
    try:
        yield launch, checkpoint
    finally:
        if handle:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            if requested:
                signal.raise_signal(signal.SIGTERM)


def run_once(folder, manifest, spec, argv, repetition, trace, save, launch):
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", dir=folder) as errors:
        with launch(argv, errors) as proc:
            result = None
            first = proc.stdout.readline()
            if first:
                header = json.loads(first)
                check_layout(header, spec)
                if repetition == 1:
                    manifest.update(model=header["model"], measurement=(
                        "loaded model and token IDs through DDR logits read, "
                        "synthetic host sampling 0 ns, excluding tokenization"))
                    save(folder / "manifest.json", manifest)
                result = consume(proc.stdout, folder, manifest, header, repetition, trace, save)
                if proc.stdout.readline():
                    raise RuntimeError("unexpected data after native footer")
            code = proc.wait()
        errors.seek(0)
        message = errors.read().strip()
    if code == 2:
        raise ValueError(message)
    if code not in (0, 3, 4) or result is None:
        raise RuntimeError(message or f"incomplete native decoder stream (exit {code})")
    return code, *result


@contextmanager
def pending_outputs(folder):
    """Keep incomplete streams private and publish the result marker last."""
    with tempfile.TemporaryDirectory(dir=folder, prefix=".decoder-") as pending:
        stage = Path(pending)
        yield stage
        # The preflight avoids partial publication for known conflicts.
        # Exclusive links also protect files created after this check,
        # without making another copy of a potentially large batch log.
        files = sorted(stage.iterdir(), key=lambda p: (p.name == "result.json", p.name))
        for item in files:
            target = folder / item.name
            if target.exists() or target.is_symlink():
                raise FileExistsError(target)
        for item in files:
            (folder / item.name).hardlink_to(item)


def run_decoder(folder, path, manifest, native_arguments, save):
    ex = manifest["experiment"]
    try:
        spec = load_manifest(path, verify_image=True)
    except (ValueError, OSError) as error:
        raise ValueError(f"model: {error}") from error
    if ex["precision"] != spec["precision"]:
        raise ValueError("experiment.precision differs from model precision")
    argv = native_arguments(ex, manifest["hardware"], path.parent / spec["image"]["file"])
    # A native configuration failure can occur after the header, or even
    # after earlier positions were streamed. Only publish closed reports
    # once the footer and process status have both been accepted.
    with decoder_processes() as (launch, checkpoint), pending_outputs(folder) as stage:
        try:
            code, run = archive_decoder(stage, manifest, spec, argv, save, launch)
            checkpoint()
        except (RuntimeError, json.JSONDecodeError, UnicodeError) as error:
            save(folder / "manifest.json", manifest)
            save(folder / "result.json", dict(status="INTERNAL", error=str(error)))
            raise RuntimeError(str(error)) from error
    print(f"{ex['id']} {ex['mode']} {run['status']} {run['sim_time_ns']} ns")
    return code


def archive_decoder(folder, manifest, spec, argv, save, launch):
    ex = manifest["experiment"]
    runs = []
    with ExitStack() as stack:
        trace = Trace(stack, folder) if ex["trace"] else None
        for index in range(1, ex["repetitions"] + 1):
            code, run, report = run_once(folder, manifest, spec, argv, index, trace, save, launch)
            runs.append(run)
            if code:
                print(f"{ex['id']}: {run['stage']} {run['status']}", file=sys.stderr)
                break
    if ex["repetitions"] > 1:
        # Keep the conventional validation entry point for the last repetition.
        # Raw reports are separate so a long replay never needs all vectors in RAM.
        with (folder / run["validation_file"]).open("rb") as source, \
             (folder / "validation.json").open("xb") as target:
            shutil.copyfileobj(source, target)
        run = dict(run, repetitions=runs)
    save(folder / "result.json", run)
    save(folder / "summary.json", compact(run))
    save(folder / "validation-summary.json", report)
    return code, run
