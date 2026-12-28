#!/usr/bin/env python3
"""Audit a compact Qwen greedy record. Does not run either model or read logits.bin."""
import argparse
import hashlib
import math
from pathlib import Path
import re
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/models"))
import qwen_budget as budget
from siant_image import canonical, checked_open, read_json, require

VOCAB, EOS = 248320, 248044
PROMPT = [760, 6511, 314, 9338, 369]
# Manifest images (canonical JSON, 25 entries) and the first eight rows of
# logits.bin, anchored independently to the original d4273f8 group runs.
IMAGES = dict(w8a8="2f5f093ffdd2585367a345bc1b663716c6121de7b1a6e5ba5669f2593a5f5669",
              w4a8="1fc6eb4dc876a853d9673fb50b0aa1523d3d770e4254725440eac181e5be5001")
SHORT = dict(w8a8="fe7228a126a629851b141bfa7e8c9a34973d0d9e5e2e4d7be4a47947ab1e1edd",
             w4a8="442c472cd32d4209f69971060cf5611cfd1c30dbf7817356a3f24fdfcffccd97")
ROW_BYTES = VOCAB*4


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def match(observed, expected, where):
    for key, value in expected.items():
        require(key in observed and canonical(observed[key]) == canonical(value), f"{where}: {key}")


def limits(length, precision):
    # The historical short captures used the default DDR capacity.
    ddr = budget.plan(length)["variants"][precision]["modeled_bytes"] if length == 512 else 1 << 30
    return dict(context=length, ddr_bytes=ddr, axi_bytes=256 << 10, dtcm_bytes=96 << 10, window_bytes=64 << 10)


def contract(precision, length, eos):
    return dict(schema_version="0.1", experiment="qwen-text-greedy-"+precision,
                precision=precision, model_id=budget.MODEL, revision=budget.REV, isa_version=None, sim_time_ns=None,
                measured_hardware=False, dtype="f32", byte_order="little", prompt_ids=PROMPT,
                max_new_tokens=length-len(PROMPT)+1, eos_id=eos, tile_cols=32, execution="bounded",
                interrupt=None, sampling="argmax-lowest-index", numeric_checked=False, numeric_valid=None,
                projection="group", v01_loadable=False)


def verify_result(manifest, result, trace, experiment, layout_sha):
    precision, length = experiment["precision"], experiment["max_new_tokens"]+len(PROMPT)-1
    expected_limits = limits(length, precision)
    match(manifest, dict(**experiment, save_logits=True, wire_log=False, node_count=1,
                         window_count=2, limits=expected_limits), "manifest")
    require(sha(canonical(manifest["images"]).encode()) == IMAGES[precision], "wrong decoder images")
    n = trace["positions"]
    require(trace["first_eight_logits_sha256"] == SHORT[precision], "different eight-position control")
    require(n == length or trace["stop_reason"] == "eos", "early termination")
    plan = budget.plan(length)["variants"][precision]
    match(result, dict(**experiment, status="OK", input_ids=trace["input_ids"],
                       generated_ids=trace["generated_ids"], top1=[row["top1"] for row in trace["steps"]],
                       stop_reason=trace["stop_reason"], positions=n, commits=n, attempts=n, aborted=0,
                       logits_file="logits.bin", logits_sha256=trace["logits_sha256"],
                       host_logits_read_bytes=n*ROW_BYTES, layout_file="layout.json", layout_sha256=layout_sha,
                       context=length, weight_bytes=plan["weight_bytes"], ddr_allocated_bytes=plan["modeled_bytes"],
                       kv_capacity_bytes=length*24576, recurrent_and_history_capacity_bytes=40402944), "result")
    device = result["device"]
    match(device, dict(ddr_bytes=expected_limits["ddr_bytes"], node_count=1, window_count=2,
                       v01_loadable=False, frame_replayable=False, replies=device["requests"],
                       load_bytes=result["ddr_read_bytes"], store_bytes=result["ddr_write_bytes"]), "device")
    require(type(device["requests"]) is int and device["requests"] > 0, "empty device history")


def identity(precision):
    files = ("tests/integration/qwen_feedback_cpu.py", "tests/integration/qwen_greedy_512.py",
             "tests/integration/check_qwen_greedy_512.py", "tools/models/qwen_budget.py",
             "tools/reference/qwen_quant.py", "tools/reference/qwen_attention.py",
             "tools/models/siant_image.py")
    return dict(schema="siant-qwen-greedy-1", scope="bounded-text-logits-vs-self-fed-ordered-cpu",
                native_comparison=False, state_comparison=False, v01_loadable=False, measured_hardware=False,
                sim_time_ns=None, numeric_valid=True, precision=precision, model_id=budget.MODEL,
                revision=budget.REV, source_sha256={k: v[1] for k, v in budget.PINS.items()},
                scripts_sha256={Path(p).name: sha((ROOT/p).read_bytes()) for p in files},
                images_sha256=IMAGES[precision], projection="group", prompt_ids=PROMPT, differing_binary32=0)


def metadata(run):
    data, docs = {}, {}
    for name in ("manifest.json", "result.json", "layout.json"):
        with checked_open(run/name, limit=2 << 20) as src:
            data[name] = src.read()
        docs[name] = read_json(data[name])
    return data, docs


def validate_layout(layout, result):
    match(layout, dict(schema_version="0.1", alignment=32), "layout")
    for key, base, total in (("ddr", 0, "ddr_allocated_bytes"), ("axi", 1 << 24, "axi_reserved_bytes"),
                             ("dtcm", 2 << 24, "dtcm_reserved_bytes")):
        end = base
        for item in layout[key]:
            require(item["address"] == end and type(item["bytes"]) is int and item["bytes"] > 0,
                    f"invalid {key} range")
            end = budget.aligned(end+item["bytes"])
        require(base < end == base+result[total], f"invalid {key} allocation")
    for op in ("read", "write"):
        count = op+"_bytes"
        require(all(type(t[count]) is int and t[count] >= 0 for t in layout["ddr"]) and
                sum(t[count] for t in layout["ddr"]) == result["ddr_"+count], "DDR traffic")
    match(layout["ddr"][-1], dict(name="scratch.logits", bytes=ROW_BYTES, writable=True,
                                write_bytes=result["positions"]*ROW_BYTES), "logits allocation")


def digest(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "invalid SHA-256")


def validate_trace(trace, length, eos):
    inputs, outputs = trace["input_ids"], trace["generated_ids"]
    n = trace["positions"]
    require(type(n) is int and 8 <= n <= length and len(inputs) == len(trace["steps"]) == n,
            "invalid position count")
    require(outputs and inputs == PROMPT+outputs[:-1] and len(outputs) == n-len(PROMPT)+1 and
            all(type(v) is int and 0 <= v < VOCAB for v in inputs+outputs), "input or feedback")
    require(eos not in outputs[:-1] and (n == length or outputs[-1] == eos), "invalid EOS")
    match(trace, dict(last_generated_id=outputs[-1], last_selection_fed_back=False,
                      selections=len(outputs), fed_back_tokens=len(outputs)-1, elements=n*VOCAB,
                      max_new_tokens=length-len(PROMPT)+1, eos_id=eos,
                      stop_reason="eos" if outputs[-1] == eos else "max_new_tokens"), "trace")
    digest(trace["logits_sha256"])
    if n == 8:
        require(trace["logits_sha256"] == trace["first_eight_logits_sha256"], "short control")
    for p, row in enumerate(trace["steps"]):
        match(row, dict(position=p), "step")
        a, b = row["top1"], row["top2"]
        values = row["top2_values_f32le"]
        require(all(type(i) is int and 0 <= i < VOCAB for i in (a, b)) and a != b and
                re.fullmatch("[0-9a-f]{16}", values), "invalid top two")
        x, y = struct.unpack("<ff", bytes.fromhex(values))
        require(math.isfinite(x) and math.isfinite(y) and (x > y or x == y and a < b), "invalid ranking")
        if p >= len(PROMPT)-1:
            require(outputs[p-len(PROMPT)+1] == a, f"wrong sample at {p}")
        digest(row["logits_sha256"])
    for i, (kind, entry) in enumerate(zip(budget.ORDER, trace["cpu_only_state"], strict=True)):
        fields = ("conv", "recurrent") if kind == budget.LINEAR else ("k", "v")
        require(entry.keys() == {"layer", *fields} and type(entry["layer"]) is int and entry["layer"] == i,
                "wrong reference state inventory")
        for field in fields:
            digest(entry[field])


def validate(trace, data, docs, precision, length, eos):
    validate_trace(trace, length, eos)
    manifest, result = docs["manifest.json"], docs["result.json"]
    hashes = {k: sha(v) for k, v in data.items()}
    match(trace, dict(**identity(precision), build=manifest["build"], requests=result["device"]["requests"],
                      run_sha256=hashes, limits=manifest["limits"]), "reference")
    verify_result(manifest, result, trace, contract(precision, length, eos), hashes["layout.json"])
    validate_layout(docs["layout.json"], result)


def options(cli):
    cli.add_argument("--precision", required=True, choices=IMAGES)
    cli.add_argument("--short", action="store_true", help="8 positions instead of 512")
    cli.add_argument("--no-eos", action="store_true", help="separate fixed-length boundary run")


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    options(cli)
    cli.add_argument("--check", type=Path, required=True, help="compact directory")
    cli.add_argument("--sha256", required=True, help="known SHA-256 of reference.json")
    args = cli.parse_args()
    with checked_open(args.check/"reference.json", limit=1 << 20) as src:
        raw = src.read()
    require(sha(raw) == args.sha256, "reference digest")
    trace = read_json(raw)
    require(raw == (canonical(trace)+"\n").encode(), "noncanonical reference")
    validate(trace, *metadata(args.check), args.precision, 8 if args.short else 512, None if args.no_eos else EOS)
    print(canonical(dict(archive_valid=True, recomputed=False, raw_logits_checked=False,
                         precision=args.precision, positions=trace["positions"], selections=trace["selections"],
                         stop_reason=trace["stop_reason"], archived_differing_binary32=trace["differing_binary32"],
                         native_comparison=False, measured_hardware=False, v01_loadable=False)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, IndexError, OverflowError) as exc:
        sys.exit(f"Qwen greedy archive rejected: {exc}")
