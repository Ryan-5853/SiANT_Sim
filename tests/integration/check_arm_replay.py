"""Replay the C interpreter matrix on isolated Cortex-M7 CPUs with ST drivers and optionally native UART."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hashlib
import json
from pathlib import Path
import re

import check_cluster_replay as host
from siant_image import BALANCE_CONVERTER, ROW_CONVERTER, canonical, read_json, require


def check_reference(result, ref):
    require(type(result["positions"]) is int and 1 <= result["positions"] <= len(host.REAL_IDS),
            "invalid real position count")
    require(ref["hardware_verified"] is False and ref["reference"] == "siant-numpy-ordered-binary32-v1" and
            ref["image_sha256"] == result["image_sha256"] and ref["precision"] == result["precision"] and
            result["checkpoints_sha256"] == ref["checkpoints_sha256"] and
            len(ref["positions"]) == result["positions"], "ordered reference differs from C replay")
    for i, row in enumerate(ref["positions"]):
        require(row["position"] == i and row["token"] == host.REAL_IDS[i] and row["bytes"] == 588288 and
                type(row["top1"]) is int and 0 <= row["top1"] < 49152 and
                re.fullmatch("[0-9a-f]{64}", row["sha256"]), "wrong reference position")


def byte_counts(tape, reference=None):
    """Count physical input lengths by endpoint, independently of the UART or DMA model."""
    sizes = [0]*4
    total = 0
    checkpoints = state_bytes = 0
    state = hashlib.sha256()
    with tape.open("rb") as stream:
        for line in stream:
            item = read_json(line)
            cmd = item["command"]
            if reference is not None and cmd.startswith("R "):
                index = checkpoints//333
                require(index < len(reference["positions"]), "trailing checkpoint")
                data = bytes.fromhex(item["expected"])
                require(data and len(data) == int(cmd.split()[2]), "bad checkpoint size")
                state.update(data)
                state_bytes += len(data)
                checkpoints += 1
                if checkpoints % 333 == 0:
                    require(state_bytes == reference["positions"][index]["bytes"] and
                            state.hexdigest() == reference["positions"][index]["sha256"],
                            "ordered reference differs at position "+str(index))
                    state = hashlib.sha256()
                    state_bytes = 0
            if cmd.startswith(("W ", "R ")):
                continue
            frame = bytes.fromhex(cmd)
            require(len(frame) >= 20 and frame[:2] == b"SA", "truncated frame or bad magic")
            node = frame[5]
            if node < 128:
                records = int.from_bytes(frame[6:8], "little")
                require(node < 4 and 1 <= records <= 16 and len(frame) == 20+32*records, "bad MCU frame")
                sizes[node] += len(frame)
                total += 1
    if reference is not None:
        require(checkpoints == 333*len(reference["positions"]), "missing reference checkpoints")
    return dict(received=sum(sizes), by_node=sizes, replies=total, wraps=sum(n // 2048 for n in sizes))


def compare(info, result, c, rx, counts):
    require(rx is None or (type(rx) is int and rx in (0, 2)), "unknown route")
    require(info["firmware"] == "test_only" and info["callbacks"] == "foreground" and
            info["hardware_verified"] is info["deployable"] is False and info["physical_protocol"] is None and
            canonical(info["uart_rx_stream"]) == canonical(rx) and set(info["drivers"]) == {"ospi", "mdma"}, "unverified image")
    require(canonical(result["cpu_model"]) == "10" and result["cpu"] == "cortex-m7" and result["mmio"] == "synthetic" and
            result["control"] == "host_c" and result["deployable"] is False, "wrong CPU or control")
    require(c["hardware_verified"] is False and c["ok"] is True, "unexpected host evidence")
    for sha in (info["elf_sha256"], info["sdk_sha256"], *info["drivers"].values(), result["transport_sha256"]):
        require(isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha), "missing evidence digest")
    for key in c:
        require(key in result and canonical(result[key]) == canonical(c[key]), "ARM/C mismatch at "+key)
    for actual, expected in (("arm_commits", "dma_commits"), ("arm_segments", "dma_segments"),
                             ("arm_read_bytes", "load_bytes"), ("arm_write_bytes", "store_bytes")):
        require(type(result[actual]) is int and result[actual] == c[expected], "transfer mismatch at "+actual)
    # On successful clustered transfers the external peer is probed during
    # preflight, port start and OSPI acquisition (once each, not per segment).
    mcu_work = sum(c["workload_by_endpoint"][str(i)] for i in range(4))
    require(all(type(result[k]) is int for k in ("arm_frames", "arm_workload_batches", "arm_probes")) and
            result["arm_frames"] == mcu_work+8 == counts["replies"] and
            result["arm_workload_batches"] == mcu_work and
            result["arm_probes"] == 3*result["arm_commits"], "incomplete ARM coverage")
    if rx is None:
        require("console" not in result and not any(k.startswith("uart_") for k in result),
                "unexpected UART counters")
    else:
        require(result["console"] == "native_usart3" and canonical(result["uart_rx_stream"]) == canonical(rx) and
                re.fullmatch("[0-9a-f]{64}", result["uart_resource_sha256"]), "UART resources differ")
        for key in ("received", "wraps", "replies"):
            require(type(result["uart_"+key]) is int and result["uart_"+key] == counts[key],
                    "incorrect UART "+key)


def audit(args, capture, result, schedule):
    reference = args.references.get(result["precision"]) if result["model_id"] == host.MODEL else None
    positions = result["positions"] if reference else 1
    if reference:
        meta = (capture/"metadata.json").read_bytes()
        require(hashlib.sha256(meta).hexdigest() == result["metadata_sha256"], "capture changed")
        check_reference(dict(result, image_sha256=read_json(meta)["image_sha256"]), reference)
    counts = byte_counts(capture/"replay.jsonl", reference)
    evidence = []
    routes = {"direct": (None,), "serial": (0 if schedule == "pipeline" else 2,),
              "compare": (None, 0 if schedule == "pipeline" else 2), "all": (None, 0, 2)}
    for rx in routes[args.transport]:
        flags = {None: [], 0: ["--uart"], 2: ["--uart-rx2"]}[rx]
        if positions > 1:
            flags += ["--prefix", str(positions)]
        log = host.run(host.ROOT/"tests/firmware/port/test_ospi.py", [args.st_root, args.wheel, capture, *flags],
                       timeout=600*positions+60)
        header, arm = map(read_json, log.splitlines())
        compare(header, arm, result, rx, counts)
        other = {key: value for key, value in arm.items() if key not in result}
        if evidence:
            for key in ("transport_sha256", "arm_probes", "arm_frames", "arm_segments", "arm_commits"):
                require(other[key] == evidence[0]["result"][key], "UART changed "+key)
        evidence.append(dict(image=header, result=other))
        print("matched", result["model_id"], result["precision"], schedule, rx,
              arm["arm_frames"], arm["transport_sha256"], flush=True)
    result.update(arm=evidence, mcu_bytes=counts)


def run_case(args, key):
    name, fmt, schedule = key
    return host.case(args, name, fmt, schedule, audit=partial(audit, args),
                     balanced=args.balanced, row_fit=args.row_fit)


def run(args):
    require((not args.output or not args.output.exists()) and (args.images or not args.real_only),
            "check output or image directory")
    if args.balanced:
        require(args.images and set(args.precisions) <= host.BALANCE.keys(), "choose locked W8A8 or W4A8 images")
    if args.row_fit:
        require(args.images and args.precisions == ["w4a8"], "choose a fitted image and --precisions w4a8")
    require(len(set(args.precisions)) == len(args.precisions), "duplicate precision")
    require(args.images or (args.positions == 1 and not args.ordered), "ordered real prefixes require --images")
    args.references = {}
    if args.images and (args.positions > 1 or args.ordered):
        for precision in args.precisions:
            args.references[precision] = read_json(host.run(Path(__file__).with_name("replay_reference.py"),
                [args.images/precision/"manifest.json", str(args.positions)]))
    models = (["smollm2"] if args.images else [])+([] if args.real_only else ["tiny-zero", "tiny-dense"])
    keys = [(m, p, s) for m in models for p in args.precisions for s in ("pipeline", "paired")]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        cases = list(pool.map(partial(run_case, args), keys))
    for pipeline, paired in zip(cases[::2], cases[1::2], strict=True):
        for key in ("model_id", "precision", "image_sha256", "checkpoints", "checkpoint_bytes",
                    "checkpoints_sha256", "seed_bytes"):
            require(pipeline[key] == paired[key], "schedule changed "+key)
        require(paired["workload_batches"] < pipeline["workload_batches"], "identical schedules")
    images = {}
    for c in cases:
        for item in c["arm"]:
            info = item["image"]
            route = str(info["uart_rx_stream"]) if info["uart_rx_stream"] is not None else "direct"
            require(images.setdefault(route, info) == info, "inconsistent rebuild for "+route)
    require(len({i["sdk_sha256"] for i in images.values()}) == 1, "mixed compute SDKs")
    totals = {k: sum(c[k] for c in cases) for k in host.TOTALS}
    totals.update({k: sum(c["arm"][0]["result"][k] for c in cases)
                   for k in ("arm_frames", "arm_workload_batches", "arm_probes",
                             "arm_commits", "arm_segments", "arm_read_bytes", "arm_write_bytes")})
    by_route = {}
    for route, info in images.items():
        items = [item["result"] for c in cases for item in c["arm"] if item["image"] == info]
        by_route[route] = dict(cases=len(items), **{k: sum(r[k] for r in items)
                               for k in ("arm_frames", "arm_segments", "uart_received", "uart_wraps",
                                         "uart_replies") if k in items[0]})
    doc = dict(schema_version=1, kind="four-node-arm-replay", timed=False, hardware_verified=False,
               deployable=False, control="host_c", mmio="synthetic", cpu="cortex-m7", all_matched=True,
               wheel_sha256=hashlib.sha256(args.wheel.read_bytes()).hexdigest(), images=images,
               unique_case_totals=totals, by_route=by_route, cases=cases)
    if args.references:
        doc["ordered_references"] = args.references
    if args.balanced:
        doc["converter"] = BALANCE_CONVERTER
    elif args.row_fit:
        doc["converter"] = ROW_CONVERTER
    if args.output:
        with args.output.open("x", encoding="utf-8") as fp:
            json.dump(doc, fp, indent=2, allow_nan=False)
            fp.write("\n")
    print(json.dumps([totals, by_route]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output", type=Path, help="save evidence to a new JSON file")
    choices = parser.add_mutually_exclusive_group()
    choices.add_argument("--balanced", action="store_true", help="require locked channel-balanced SmolLM2 weights")
    choices.add_argument("--row-fit", action="store_true", help="require locked row-fitted W4A8 weights")
    for key in ("exporter", "driver", "st-root", "wheel"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--images", type=Path, help="add locked SmolLM2 images")
    parser.add_argument("--positions", type=int, default=1, choices=range(1, len(host.REAL_IDS)+1),
                        help="forced SmolLM2 positions, 2..7 require the NumPy reference environment")
    parser.add_argument("--ordered", action="store_true", help="also run NumPy on a single real position")
    parser.add_argument("--scratch", type=Path, help="allow up to 1.2 GiB per simultaneous capture")
    parser.add_argument("--transport", choices=["direct", "serial", "compare", "all"], default="compare",
                        help="serial uses RX0 for pipeline and RX2 for paired, all tests both on every input")
    parser.add_argument("--precisions", choices=host.KINDS, nargs="+", default=host.KINDS)
    parser.add_argument("--real-only", action="store_true")
    parser.add_argument("--jobs", type=int, choices=(1, 2, 3, 4), default=1)
    parser.set_defaults(strict=True)
    run(parser.parse_args())
