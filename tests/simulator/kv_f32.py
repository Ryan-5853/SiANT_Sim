#!/usr/bin/env python3
"""Verify two complete F32 C sessions and separate, independently restored HAL segments."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kv_cross as kv

NAME = "canonical-f32"
INDEX = "5195285da34ffaa1df7801d92785639ba9efeeb539058343d8e6c3564c6cd075"
HELPER = "00d8d993efe2bed18cc141331b5e6d7bcf5bd25521ae887ae86cd0a128dab04a"
SESSIONS = (
    ("steadyfp", "paired", "c", 512, "3f47e04c7837a3548127a20d8f340a23e1a3a3ee2d916c681f0d16e423023a4c"),
    ("steadyfl", "pipeline", "c", 512, "e91653c00ee08f7cf65910c052a094f76c4a25a219abd68bca4f2793b5092c5e"),
)
BOUNDARIES = ((0, 1), (127, 2), (255, 2), (383, 2), (510, 2))
# Each tuple identifies one independently executed case family.
ROUTES = (("paired", 0, "hooks"), ("paired", 2, "pages"),
          ("pipeline", 0, "pages"), ("pipeline", 2, "pages"))


def check_fields(actual, expected, label):
    for key, value in expected.items():
        kv.require(key in actual, f"{label} missing {key}")
        kv.same(actual[key], value, f"{label} {key}")


def residual_pairs(rows):
    kv.same([r["layer"] for r in rows], list(range(30)), "residual layer order")
    return kv.sha(b"".join(bytes.fromhex(r[key]) for r in rows for key in ("h", "x")))


def inputs(runs):
    archive = kv.load(runs/"dc076eb/long/full512.json", kv.FULL)
    att = kv.load(runs/"3c78dcc/attention/summary.json", kv.ATT)
    plans = kv.load(runs/"f5277be/timing/sources/plans.json", kv.PLANS)
    order = ["q", "q_rope", "k0", "v0", "k1", "v1", "k2", "v2", "heads", "h", "x"]
    check_fields(archive, dict(hardware_verified=False, layer_order=order), "Full")
    full = archive["cases"][NAME]["full"]
    check_fields(full, dict(schedule="pipeline", norm_policy="resident", positions=kv.N,
                            last_selection_fed_back=False, reference_differing_binary32=0,
                            elements=kv.N*kv.WIDTH//4), "Full profile")
    kv.feedback(full)
    hosts = {}
    for _, schedule, *_ in SESSIONS:
        key = NAME+"-"+schedule
        report = kv.load(runs/"dc076eb/long"/(key+".json"), plans["cases"][key]["vintage_host_sha256"])
        check_fields(report, dict(transport="host", norm_policy="stream", hardware_verified=False), key)
        host = hosts[schedule] = report["host"]
        check_fields(host, dict(schedule=schedule, precision="f32", positions=kv.N), key)
        for field in ("image_sha256", "input_ids", "generated_ids", "checkpoints_sha256"):
            kv.same(host[field], full[field], key+" "+field)
        for p, (row, source) in enumerate(zip(host["steps"], full["steps"], strict=True)):
            batches = 18252+270*(p//128) if schedule == "paired" else 24963+450*(p//128)
            kv.same(row, dict(source, batches=batches, checkpoints=333), f"{key} p={p} ledger")

    vectors = runs/"3c78dcc/attention/vectors"/NAME
    kv.same(att["full_sha256"], kv.FULL, "Full cache source")
    meta_sha = att["cases"][NAME]["metadata_sha256"]
    meta = kv.load(vectors/"metadata.json", meta_sha)
    check_fields(meta, dict(name=NAME, byte_order="little", dtype="f32", order="C",
                            hardware_verified=False), "cache format")
    check_fields(meta["source"], dict(full512_sha256=kv.FULL, image_sha256=full["image_sha256"],
                                      checkpoints_sha256=full["checkpoints_sha256"],
                                      logits_sha256=full["logits_sha256"]), "cache source")
    for file in kv.POOL_FILES:
        kv.same(meta["shapes"][file], [30, 3, kv.N, 64], "cache shape "+file)
    pools = [memoryview(kv.load(vectors/f, meta["sha256"][f], 90*kv.N*kv.ROW)) for f in kv.POOL_FILES]
    return full, hosts, pools, meta_sha


def selected(plan, review):
    """Accept only the F32 grid. An interval must never be proposed as a session."""
    kv.require(not any(r["key"] == NAME for r in plan["sessions"]), "unexpected F32 session")
    expected = []
    for schedule, rx, mode in ROUTES:
        spans = list(BOUNDARIES)
        if (schedule, rx) == ("paired", 2):
            spans += [(n, kv.P) for n in range(0, kv.N, kv.P)]
        route = dict(key=NAME, schedule=schedule, rx=rx, spans=sorted(spans))
        if mode != "hooks":
            route["mmio"] = mode
        expected.append(route)
    kv.same([r for r in plan["segments"] if r["key"] == NAME], expected, "F32 plan")
    coordinates = sorted((r["schedule"], r["rx"], r.get("mmio", "hooks"), start, start+count-1)
                         for r in expected for start, count in r["spans"])
    rows = [r for r in review["runs"] if r["key"] == NAME]
    kv.require(all(r["kind"] == "segment" for r in rows), "F32 segment kind")
    fields = ("schedule", "rx", "mmio", "first", "last")
    kv.same(sorted(tuple(r[f] for f in fields) for r in rows), coordinates, "F32 segment coverage")
    return rows


def prefix_hash(full, prefixes, end):
    # The last selected token was never submitted at position 512.
    kv.require(type(end) is int and 0 <= end <= kv.N, "prefix boundary")
    if end == kv.N:
        return None
    doc = dict(schema="siant-kv-prefix-v1", name=NAME, past=end, input_id=full["input_ids"][end],
               image_sha256=full["image_sha256"], sha256=prefixes[end])
    return kv.sha((json.dumps(doc, sort_keys=True, indent=2, allow_nan=False)+"\n").encode("ascii"))


def evidence(index_path):
    index = kv.load(index_path, INDEX)
    check_fields(index, dict(schema="siant-generation-evidence-v1", full_sha256=kv.FULL,
                             hardware_verified=False, timed=False, deployable=False,
                             raw_checkpoints_included=False, raw_kv_included=False), "export")
    review = kv.load(index_path.with_name("review.json"), index["review_sha256"])
    check_fields(review, dict(schema="siant-hal-segments-review-v1", complete=True,
                              full_sha256=kv.FULL, hardware_verified=False, timed=False,
                              deployable=False), "review")
    return index, selected(index["plan"], review)


def segment(resume, pins, row, host, full, pools, prefixes):
    schedule, rx, mode = row["schedule"], row["rx"], row["mmio"]
    start, end = row["first"], row["last"]+1
    count = end-start
    folder = f"{start:03d}-{count:02d}"
    route = f"cases/{NAME}-{schedule}-"
    suffix = "-pages" if mode == "pages" else ""
    name = f"{route}rx{rx}{suffix}/{folder}/report.json"
    peer = f"{route}c/{folder}/report.json"
    info = kv.load(resume/name, pins[name])
    c = kv.load(resume/peer, pins[peer])
    check_fields(c, dict(mode="c", ok=True, hardware_verified=False), peer)
    # An independent C restore has the same stream, including its own startup
    # and restore traffic. No interval borrows bytes from the previous one.
    for key in ("requests_sha256", "replies_sha256", "traffic", "steps", "metadata_sha256",
                "next_metadata_sha256", "initial_kv_sha256", "final_kv_sha256", "checkpoints_sha256"):
        kv.same(info[key], c[key], name+" C peer "+key)
    steps = host["steps"][start:end]
    prefix = prefix_hash(full, prefixes, start)
    check_fields(info, dict(schema="siant-fw-resume-v1", mode="hal", model="smollm2", precision="f32",
                            name=NAME, schedule=schedule, norm_policy="stream", rx=rx,
                            sampling="host_greedy_cluster_ddr_f32le", startup=False, ok=True,
                            hardware_verified=False, deployable=False, physical_protocol=None,
                            external_access=False, image_sha256=full["image_sha256"],
                            layout_sha256=host["layout_sha256"], past=start, count=count,
                            input_id=full["input_ids"][start], input_ids=full["input_ids"][start:end],
                            generated_ids=[s["top1"] for s in steps if s["position"] >= 4],
                            steps=steps, metadata_sha256=prefix, initial_kv_sha256=prefixes[start],
                            next_metadata_sha256=prefix_hash(full, prefixes, end),
                            final_kv_sha256=prefixes[end]), name)
    check_fields(info["header"], dict(uart_rx_stream=rx, elf_sha256=row["elf_sha256"], startup=False,
                                      firmware="test_only", hardware_verified=False,
                                      external_access=False), name+" HAL")
    kv.same(info.get("mmio", {}).get("mode", "hooks"), mode, name+" MMIO")
    decode, restore = info["traffic"]["decode"], info["traffic"]["restore"]
    kv.same(restore["frames"], 900*((start+127)//128), name+" restore")
    kv.same(decode["frames"], sum(s["batches"] for s in steps), name+" decode")
    ordered = kv.sha(b"".join(bytes.fromhex(s["sha256"]) for s in steps))
    check_fields(row, dict(report_sha256=pins[name], image_sha256=full["image_sha256"],
                           steps_sha256=ordered, restore_sha256=prefix, restore_frames=restore["frames"],
                           mcu_frames=decode["mcu_frames"], workload_batches=decode["frames"]), name+" index")
    raw = memoryview(kv.read((resume/name).with_name("checkpoints.bin"), count*kv.WIDTH))
    cache, layers = hashlib.sha256(), kv.Residuals()
    for n, step in enumerate(steps):
        pos = start+n
        point = raw[n*kv.WIDTH:(n+1)*kv.WIDTH]
        entry = kv.pool_row(pools, pos)
        kv.verify_row(point, entry, step, f"{name} p={pos}")
        layers.update(point)
        cache.update(entry)
    kv.same(kv.sha(raw), info["checkpoints_sha256"], name+" readback")
    return dict(schedule=schedule, rx=rx, mmio=mode, first=start, last=end-1,
                report_sha256=pins[name], checkpoints_sha256=info["checkpoints_sha256"],
                kv_sha256=cache.hexdigest(), residual_pairs_sha256=residual_pairs(layers.digests()))


def audit(runs, runtime, resume, index_path):
    kv.same(kv.sha(Path(kv.__file__).read_bytes()), HELPER, "frozen helper")
    index, segments = evidence(index_path)
    full, hosts, pools, meta_sha = inputs(runs)
    bounds = {p for row in segments for p in (row["first"], row["last"]+1)}
    prefixes = {n: kv.snapshot_sha(pools, n) for n in sorted(bounds)}
    cache, steps, anchors = hashlib.sha256(), hashlib.sha256(), []
    for pos in range(kv.N):
        entry = kv.pool_row(pools, pos)
        digest = hashlib.sha256(entry)
        cache.update(entry)
        steps.update(digest.digest())
        if pos in kv.ANCHORS:
            anchors.append(dict(position=pos, kv_sha256=digest.hexdigest()))
    residuals, sessions, rejected = {}, {}, []
    for spec in SESSIONS:
        result = kv.session(runtime, spec, NAME, full, hosts[spec[1]], pools, prefixes, residuals, rejected)
        kv.same(result["kv_sha256"], cache.hexdigest(), spec[0]+" all KV")
        sessions[spec[0]] = result
    case = dict(positions=kv.N, image_sha256=full["image_sha256"], checkpoints_sha256=full["checkpoints_sha256"],
                logits_sha256=full["logits_sha256"], metadata_sha256=meta_sha,
                keys_sha256=kv.sha(pools[0]), values_sha256=kv.sha(pools[1]),
                kv_bytes=kv.N*30*kv.KV_LAYER, kv_sha256=cache.hexdigest(), kv_steps_sha256=steps.hexdigest(),
                anchors=anchors, residual_sha256=residuals[kv.N], residual_pairs_sha256=residual_pairs(residuals[kv.N]),
                sessions=sessions, rejected=rejected)
    independent = [segment(resume, index["files"], row, hosts[row["schedule"]], full, pools, prefixes)
                   for row in segments]
    totals = dict(c_sessions=len(sessions), c_positions=kv.N*len(sessions), hal_segments=len(independent),
                  hal_positions_with_repeats=sum(r["last"]-r["first"]+1 for r in independent),
                  rejected=len(rejected))
    return dict(schema="siant-layer-kv-f32-512-1", hardware_verified=False, simulated_timing=False,
                continuous_hal=False, script_sha256=kv.sha(Path(__file__).read_bytes()), helper_sha256=HELPER,
                full512_sha256=kv.FULL, attention_sha256=kv.ATT, plans_sha256=kv.PLANS,
                index_sha256=INDEX, review_sha256=index["review_sha256"], cases={NAME: case},
                independent_hal_segments=independent, totals=totals)


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--runs", required=True, type=Path, help="frozen archive root")
    cli.add_argument("--runtime", required=True, type=Path, help="sealed steady-runtime C sessions")
    cli.add_argument("--resume", required=True, type=Path, help="resume-runtime with independent HAL readbacks")
    cli.add_argument("--index", required=True, type=Path, help="pinned grid-pre3 export/index.json")
    target = cli.add_mutually_exclusive_group()
    target.add_argument("--output", type=Path, help="create a new file, default stdout")
    target.add_argument("--check", type=Path, help="recompute and compare exact bytes")
    args = cli.parse_args()
    try:
        if args.output:
            kv.require(not os.path.lexists(args.output), "output already exists")
        result = audit(args.runs, args.runtime, args.resume, args.index)
        raw = kv.canonical(result)+b"\n"
        if args.output:
            kv.publish(args.output, raw)
        elif args.check:
            kv.verify_saved(args.check, raw)
        else:
            sys.stdout.buffer.write(raw)
            return
        print(kv.canonical(dict(sha256=kv.sha(raw), **result["totals"])).decode("ascii"))
    except (ValueError, OSError, KeyError, IndexError, TypeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
