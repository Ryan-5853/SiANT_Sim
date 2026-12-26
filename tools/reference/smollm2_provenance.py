#!/usr/bin/env python3
"""Locate eager F32 differences in an existing row-sharded, full-ledger decoder run."""
import argparse
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"models"))
from siant_image import canonical, checked_open, read_json, require

STAGES = {"x": "ffn_residual", "h": "attention_residual", "logits": "lm_head"}
IDS = [504, 3575, 282, 4649, 314, 7042, 30]


def wire(kind, ep, epoch, seq, body):
    data = struct.pack("<2s4BHII", b"SA", 0, 1, kind, ep, 1, epoch, seq)+body
    return (data+struct.pack("<I", zlib.crc32(data))).hex()


def transaction(batch, ep, op, fmt):
    number = batch["batch"]
    tx = batch["tx"]
    require(tx["status"] == "OK" and tx["failed_index"] is None and tx["detail"] == 0
            and tx["endpoint"] == batch["endpoint"] == ep and tx["batch"] == number
            and tx["instructions"] == len(batch["records"]) == 1
            and tx["request_frames"] == tx["response_frames"] == 1
            and tx["request_bytes"] == tx["response_bytes"] == 52
            and tx["seq"] == batch["endpoint_order"] and tx["epoch"] > 0
            and tx["ready_ns"] <= tx["start_ns"] <= tx["end_ns"], f"batch {number} metadata")
    ins = batch["records"][0]
    args = ins["args"]
    require(ins["op"] == op and ins["fmt"] == fmt and ins["flags"] == 0 and len(args) == 7
            and all(type(a) is int and 0 <= a < 2**32 for a in args), f"batch {number} instruction")
    request = struct.pack("<BBH7I", op, fmt, 0, *args)
    success = struct.pack("<HHII", 0, 65535, 1, 0)+bytes(20)
    for key, kind, body in [("request_hex", 1, request), ("response_hex", 129, success)]:
        require(tx[key] == wire(kind, ep, tx["epoch"], tx["seq"], body), f"batch {number} {key}")
    return args


def producer(chain, alloc, diff, tensor):
    """The fixed baseline commits one vector or one output tile per window."""
    require(len(chain) == 4, "truncated producer chain")
    compute, reserve, store, flush = chain
    node, field = flush["node"], diff["field"]
    logits = field == "logits"
    key = f"node.{node}.AXI."
    first, rows = (flush["first_row"], flush["rows"]) if logits else (0, 576)
    length, size = (49152 if logits else 576), 4*rows
    ddr = alloc["DDR."+tensor]
    require(ddr["id"] == tensor and ddr["space"] == "DDR" and ddr["dtype"] == "f32"
            and ddr["shape"] == [length] and ddr["valid_bytes"] == 4*length
            and 0 <= first <= diff["index"] < first+rows <= length, "output allocation or tile")
    base = ddr["address"]+4*first

    def local(name, nbytes):
        a = alloc[key+name]
        require(a["node"] == node and a["space"] == "AXI" and a["valid_bytes"] >= nbytes,
                "invalid local allocation")
        return a["address"]

    dest, x = local("Y", size), local("X", 2304)
    prev = 0
    for i, b in enumerate(chain):
        require(b["batch"] == compute["batch"]+i and b["predecessors"] == [b["batch"]-1]
                and b["position"] == diff["position"] and b["node"] == node
                and b["stage"] == STAGES[field] and b["layer"] == diff["layer"]
                and b["first_row"] == (first if logits else None) and b["rows"] == (rows if logits else 0)
                and b["tensor"] == (tensor if i else "") and b["tx"]["start_ns"] >= prev,
                "producer sequence or position")
        prev = b["tx"]["end_ns"]
    y = transaction(compute, node, 33 if logits else 35, 1)
    r = transaction(reserve, 128+node, 129, 0)
    s = transaction(store, node, 17, 0)
    f = transaction(flush, 128+node, 130, 0)
    window, gen = r[:2]
    require(0 <= node < 4 and window == node and gen > 0 and
            len({b["tx"]["epoch"] for b in chain}) == 1, "window ownership or epoch")
    name = f"window.{window}.{gen}"
    operands = ([local("W", rows*2304), x, rows, 576] if logits else [x, local("G", 2304), 576, 0])
    inputs = ["W", "X"] if logits else ["X", "G"]
    require(y == [dest, *operands, 0, 0] and r == [window, gen, size, 0, 0, 0, 0]
            and s == [dest, window, gen, size, 0, 0, 0] and f == [window, gen, base, 0, size, 0, 0]
            and store["tx"]["data_write_bytes"] == flush["tx"]["ddr_write_bytes"] == size
            and compute["reads"] == [key+i for i in inputs] and compute["windows"] == []
            and compute["writes"] == store["reads"] == [key+"Y"] and reserve["reads"] == []
            and reserve["writes"] == store["writes"] == flush["reads"] == [name]
            and flush["writes"] == ["DDR."+tensor], "inconsistent address, generation or transfer")
    for a, b in ((compute, store), (reserve, flush)):
        require(a["tx"]["epoch"] == b["tx"]["epoch"] and a["tx"]["seq"]+1 == b["tx"]["seq"],
                "endpoint sequence")
    states = ["free", "output_reserved", "output_ready", "free"]
    for i, b in enumerate([reserve, store, flush]):
        require(b["windows"] == [dict(instruction=0, window=window, generation=gen, bytes=size, key=name,
                                      before=states[i], after=states[i+1])], "window transition")
    offset = (diff["index"]-first)*4
    return dict(tensor=tensor, stage=flush["stage"], node=node, operation="GEMV" if logits else "ADD",
                compute_batch=compute["batch"], reserve_batch=reserve["batch"], store_batch=store["batch"],
                flush_batch=flush["batch"], local_address=dest+offset, ddr_address=base+offset,
                first_index=first, count=rows, window=window, generation=gen, offset_bytes=offset,
                compute_end_ns=compute["tx"]["end_ns"], visible_ns=flush["tx"]["end_ns"],
                transactions=[{k: b["tx"][k] for k in ("batch", "endpoint", "epoch", "seq", "request_hex",
                                                       "response_hex")} for b in chain])


def trace(stream, plan, steps, differences):
    """Read the complete ledger once. Only retain producers for coordinates outside tolerance."""
    targets = defaultdict(list)
    alloc = {a["key"]: a for a in plan["allocations"]}
    require(len(alloc) == len(plan["allocations"]), "allocation keys")
    for d in differences:
        layer, field = d["layer"], d["field"]
        require(field in STAGES and ((layer is None) == (field == "logits")), "unsupported difference")
        tensor = "logits" if layer is None else f"model.layers.{layer}.{field}"
        targets[d["position"], tensor].append(d)
    digest, tail = hashlib.sha256(), deque(maxlen=4)
    n = 0
    for line in iter(lambda: stream.readline(1 << 20), b""):
        n += 1
        require(line.endswith(b"\n") and n <= plan["batch_count"], "truncated or oversized ledger")
        digest.update(line)
        b = read_json(line)
        p = b["position"]
        section = plan["positions"][p]
        require(b["batch"] == b["tx"]["batch"] == n and section["position"] == p
                and section["first_batch"] <= n <= section["last_batch"], f"batch order at {n}")
        tail.append(b)
        for write in b["writes"]:
            if not write.startswith("DDR.") or (p, write[4:]) not in targets:
                continue
            tensor = write[4:]
            for d in targets[p, tensor]:
                first, count = (b["first_row"], b["rows"]) if tensor == "logits" else (0, 576)
                if first <= d["index"] < first+count:
                    require("producer" not in d, "multiple producers")
                    d["producer"] = producer(tail, alloc, d, tensor)
                    if d["field"] == "x":
                        require(n == steps[p]["layers"][d["layer"]]["producer_batch"], "layer producer")
    require(n == plan["batch_count"] and all("producer" in d for d in differences), "missing producer")
    return digest.hexdigest()


def compare(eager, ordered, fp64):
    from smollm2_cpu import FIELDS, top2
    from smollm2_rounding import diagnose, np

    info = diagnose(eager, ordered)
    differences = []
    for p, (a, b, c) in enumerate(zip(eager, ordered, fp64, strict=True)):
        greedy = {"eager": top2(a["logits"]), "ordered": top2(b["logits"]), "fp64": top2(c["logits"])}
        for layer in [*range(30), None]:
            for field in (FIELDS if layer is not None else ["logits"]):
                def view(data):
                    row = data if layer is None else data["layers"][layer]
                    return row[field].astype(np.float64)
                u, v, w = map(view, (a, b, c))
                err, allowed = np.abs(u-v), 1e-4+1e-3*np.abs(v)
                for i in np.flatnonzero(err > allowed):
                    differences.append(dict(position=p, input_id=IDS[p], layer=layer, field=field, index=int(i),
                                            actual=float(u[i]), reference=float(v[i]), fp64=float(w[i]),
                                            allowed=float(allowed[i]), absolute_error=float(err[i]),
                                            head=None, quantization_scale=None, greedy=greedy))
    require(len(differences) == info["outside"], "outside count")
    return info, differences


def audit(args):
    from smollm2_cpu import Image, Sequence, evaluate, run_metadata
    from smollm2_rounding import Framework, full_prefix64, torch
    import transformers

    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    image = Image(args.model)
    bound = run_metadata(args.run, image)
    exp, summary, mini, bindings = bound
    require(image.precision == "f32" and exp["prompt_ids"] == IDS[:5] and exp["forced_ids"] == IDS[5:]
            and exp["max_new_tokens"] == 0 and summary["input_ids"] == IDS, "fixed F32 inputs required")
    check = evaluate(image, IDS[:5], IDS[5:], 0, args.run/"validation.json", bound)
    require(check["numeric_valid"] and check["differing_binary32"] == 0, "ordered validation failed")
    with checked_open(args.run/"reference-check.json", limit=4 << 20) as file:
        saved = read_json(file.read())
    require(canonical({k: saved[k] for k in check}) == canonical(check), "saved reference mismatch")
    with checked_open(args.run/"plan.json", limit=4 << 20) as file:
        raw = file.read()
    plan = read_json(raw)
    require(plan["model"]["image"] == image.spec["image"]
            and plan["schedule"] == summary["schedule"] == "row-sharded"
            and plan["batches_file"] == summary["batches_file"] == "batches.jsonl"
            and plan["batch_count"] == summary["batch_count"] and summary["node_count"] == 4
            and plan["windows_per_node"] == summary["windows_per_node"] == 1
            and [s["input_id"] for s in plan["positions"]] == IDS, "plan mismatch")
    seq = Sequence(image)
    ordered = [seq.step(i) for i in IDS]
    eager = list(Framework(args.source).checkpoints(IDS))
    info, differences = compare(eager, ordered, full_prefix64(image, IDS))
    with checked_open(args.run/"batches.jsonl", limit=1 << 30) as file:
        ledger = trace(file, plan, mini["steps"], differences)
    return dict(schema_version=1, input_ids=IDS, revision=check["revision"], image_sha256=check["image_sha256"],
                framework="transformers-eager-f32-full-prefix", transformers=transformers.__version__,
                torch=torch.__version__, ordered_reference=check["reference"], atol=1e-4, rtol=1e-3,
                measured_hardware=False, audit_complete=True, ordered_matches_simulator=True,
                numeric_valid=not differences, comparison=info, differences=differences,
                plan_sha256=hashlib.sha256(raw).hexdigest(), ledger_sha256=ledger,
                batch_count=plan["batch_count"], validation_sha256=check["validation_sha256"], **bindings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "model", "run", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    require(not args.output.exists(), "choose a new report")
    report = audit(args)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(report, file, indent=2, allow_nan=False)
        file.write("\n")
    print(json.dumps({k: report[k] for k in ("batch_count", "comparison", "numeric_valid", "audit_complete")}))


if __name__ == "__main__":
    main()
