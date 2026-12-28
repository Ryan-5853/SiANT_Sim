"""Convert native Llama segments to the experiment ledger, without recomputing service times."""

from collections import defaultdict


def describe_access(batch, local):
    """Attach allocation and window names to the actual encoded operations."""
    node = batch["node"]
    reads, writes, windows = [], [], []

    def touch(name, write=False):
        target = writes if write else reads
        if name not in target:
            target.append(name)

    def tensor(address, write=False):
        for obj in local[node]:
            if obj["address"] <= address < obj["address"] + obj["valid_bytes"]:
                touch(obj["key"], write)
                return
        raise RuntimeError(f"unallocated local operand in batch {batch['batch']}")

    for i, record in enumerate(batch["records"]):
        op, a = record["op"], record["args"]
        if op == 4:
            continue
        if op in (16, 17, 20, 21, 128, 129, 130):
            dma = op in (16, 17, 20, 21)
            w, g = (a[1], a[2]) if dma else (a[0], a[1])
            length = a[3] if dma else a[2] if op == 129 else a[4]
            ticket = f"window.{w}.{g}"
            touch(ticket, op in (17, 21, 128, 129))
            before, after = {
                128: ("free", "input_ready"), 16: ("input_ready", "free"),
                129: ("free", "output_reserved"), 17: ("output_reserved", "output_ready"),
                20: ("input_ready", "free"), 21: ("output_reserved", "output_ready"),
                130: ("output_ready", "free")}[op]
            windows.append({"instruction": i, "window": w, "generation": g, "bytes": length,
                            "key": ticket, "before": before, "after": after})
            if dma:
                tensor(a[0], op in (16, 20))
                if op in (20, 21):
                    windows[-1]["local_release_event"] = a[4]
            elif op != 129:
                touch("DDR." + batch["tensor"], op == 130)
            continue
        tensor(a[0], True)
        tensor(a[1])
        if op in (33, 35, 36, 38, 41, 43, 44):
            tensor(a[2])
        if op == 42:
            tensor(a[2], True)
        if op == 43 and record["fmt"] == 3:
            tensor(a[5])
        if op == 44:
            if not record["flags"]:
                tensor(a[0])
            tensor(a[3])
    batch.update(reads=reads, writes=writes, windows=windows)


def host_events(token, size, serial):
    """Host collects logits after draining all device requests for this position."""
    begin, end = token["host_start_ns"], token["end_ns"]
    common = dict(resource="ddr", ready_ns=begin, start_ns=begin, end_ns=end, attempt=1,
                  endpoint=128, epoch=1, seq=0, batch=0, instruction=None, cycles=0,
                  valid_bytes=0, reason="", bytes=size, op="HOST_READ_LOGITS",
                  position=token["position"], stage="host_read", origin="host")
    return (dict(common, time_ns=begin, type="transfer_start", step=serial + 1),
            dict(common, time_ns=end, type="transfer_end", step=serial + 2))


def norm_traffic(batch, tx, position, resident, norms):
    loaded = tx["ddr_read_bytes"] if batch["tensor"] in norms else 0
    reused = 0
    if position and resident and tx["status"] == "OK":
        reused = sum(4 * r["args"][3] * r["args"][4] for r in batch["records"] if r["op"] == 38)
    return loaded, reused


def unpack(run):
    model = run.pop("model")
    events, steps, batches = [], [], []
    plan = dict(schema_version="0.1", workload=model["id"], model=model,
                schedule=run["schedule"], windows_per_node=run["windows_per_node"],
                norm_policy=run["norm_policy"],
                allocations=run.pop("allocations"), batches=[], positions=[])
    local = defaultdict(list)
    for obj in plan["allocations"]:
        scope = "" if obj["node"] is None else f"node.{obj['node']}."
        obj["key"] = f"{scope}{obj['space']}.{obj['id']}"
        if obj["node"] is not None:
            local[obj["node"]].append(obj)
    norms = {o["id"] for o in plan["allocations"] if o.get("role") == "norm"}
    sequence = defaultdict(int)
    serial = 0
    run.update(numeric_checked=False, numeric_valid=None, output_hex=None,
               host_ddr_read_bytes=0, host_read_ns=0, host_sample_ns=0,
               kv_read_bytes=0, kv_write_bytes=0, failed_batch=None,
               norm_read_bytes=0, norm_reused_bytes=0)
    startup = run.pop("startup")
    if startup is not None:
        batches.append(startup)
        events.extend(run.pop("startup_events"))
    for step in run.pop("segments"):
        run["failed_batch"] = step.pop("failed_batch")
        position = step["position"]
        start = len(plan["batches"]) + 1
        latest = serial
        for entry in step.pop("batches"):
            tx = entry.pop("tx")
            if tx is not None:
                loaded, reused = norm_traffic(entry, tx, position, run["norm_policy"] == "resident", norms)
                run["norm_read_bytes"] += loaded
                run["norm_reused_bytes"] += reused
                if entry["tensor"] in ("Kcache", "Vcache"):
                    run["kv_read_bytes"] += tx["ddr_read_bytes"]
                    run["kv_write_bytes"] += tx["ddr_write_bytes"]
                tx.update(position=position, layer=entry["layer"], stage=entry["stage"])
                batches.append(tx)
            for e in entry.pop("events"):
                e.update(position=position, layer=entry["layer"], stage=entry["stage"],
                         kv_head=entry["kv_head"])
                e["step"] += serial
                latest = max(latest, e["step"])
                events.append(e)
            ep = entry["endpoint"]
            sequence[ep] += 1
            entry.update(position=position, node=ep & 31, endpoint_order=sequence[ep])
            describe_access(entry, local)
            plan["batches"].append(entry)
        serial = latest
        if step["host_start_ns"] is not None:
            n = model["vocab_size"] * 4
            run["host_ddr_read_bytes"] += n
            run["host_read_ns"] += step["end_ns"] - step["host_start_ns"]
            events.extend(host_events(step, n, serial))
            serial += 2
        plan["positions"].append(dict(position=position, input_id=step["input_id"],
            phase=step["phase"], after_position=position - 1 if position else None,
            first_batch=start, last_batch=len(plan["batches"])))
        steps.append(step)
    times = run["token_times_ns"]
    run["ttft_ns"] = times[0] if times else None
    run["tokens_per_second"] = ((len(times) - 1) * 10**9 / (times[-1] - times[0])
                                if len(times) > 1 else None)
    run["positions"] = [{k: v for k, v in step.items() if k not in ("layers", "logits")}
                        for step in steps]
    run.update(plan=plan, events=events, batches=batches)
    return model, steps


def compact(run):
    return {k: v for k, v in run.items()
            if k not in ("batches", "repetitions", "output_hex", "output_f32", "partial_i32")}


def compact_validation(report):
    summary = {k: v for k, v in report.items() if k not in ("steps", "repetitions")}
    summary["steps"] = []
    for step in report["steps"]:
        row = {k: v for k, v in step.items() if k not in ("layers", "logits")}
        row["layers"] = [{k: v for k, v in layer.items()
                          if k in ("layer", "max_abs_error", "valid", "producer_batch")}
                         for layer in step["layers"] or []]
        summary["steps"].append(row)
    return summary
