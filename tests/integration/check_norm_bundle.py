#!/usr/bin/env python3
"""Validate two independent Full histories, the live C firmware and both M7 prefill routes.

The first position is not a generated token. No board or simulator is needed
in archive mode. --build also reconstructs all paired wire frames from a fresh
build and re-runs a seven-position C session before seeing the trusted results.
"""
from argparse import ArgumentParser
from heapq import nsmallest
from math import isfinite
from struct import unpack
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT/"tests/simulator"), str(ROOT/"tests/firmware/port")]
import norm_host as live
import norm_check
import norm_reuse as sim
import norm19_audit as cpu
from check_packed_host import same, SOURCES
from check_service_archive import digest, expect, need, read
from firmware_512 import CANON, MODEL, PROMPT, WEIGHTS, file_hash

PROVENANCE = dict(SOURCES, runner="tests/integration/norm_host.py",
                  recorder="tests/integration/packed_host.py")
RATES = sim.RATES
FIRST = "8f89582ce139de75533af48f4266e92c67c89bad9b9cd8f61fbab573135dc062"
INDEX = "933480c590280ca634bb9e29bc9aa2d3f373cf80aebd180e0a23e475581043f3"
ENGINE = "5d4c362dc613bc1c8768829e302570d021228e6da68cb63b8f3e5e14bd6f15f0"
FULL = "9f726df3a0983ae5d9197cbe28815aaf0e9a124b8188e3eecfc43788309c4062"
LIBRARY = "8e43840a66f961d0836137009f8d5fb81c776dd5ac841b406740df521ae94b05"
ELF = {0: "5f3a2fbe7f9d03bcf0ce393d9b365f65efddfce49d9bf11d8b1ec4016670c8e4",
       2: "49bea7f91ff6255d1db8965e97429b3472f2f950b576913d9977edaa62868a2f"}
# In position order, hash the 32-byte row-group digests, not their hex text.
# Short pins come from a separate seven-position invocation.
ROWS = {
    7: ("526e73d51a03a596b03da06319e3ba3b5d36902837175d96a530db292274ac09",
        "a13351bb66c0921499f0a7e9e8cffb9e32881c1480b15c8d4c55962e8cefac3e"),
    512: ("0c2e8757182bee542ac1d51521809e2423b47675c83cbd31998bc9975ded1f90",
          "85ce5c4c432247e8a1bd03ddbe4cfedfa5dfe7e66c749ca1537dcaa836250183"),
}
SCOPE = dict(schema="siant-norm-review-v1", positions=512, m7_prefill=1, routes=[0, 2],
             hardware_verified=False, deployable=False, synthetic_timing=True)
MEMBERS = {"host.json", "manifest.json", "checkpoints.bin", "full/index.json",
           *(f"full/{rate}.json" for rate in RATES),
           *(f"rx{rx}/{name}.json" for rx in ELF for name in ("summary", "evidence"))}


def load_bundle(folder, pin):
    need(folder.is_dir() and not folder.is_symlink(), "invalid archive root")
    meta = json.loads(read(folder/"index.json", pin))
    expect(meta, **SCOPE)
    files = meta["files"]
    need(set(files) == MEMBERS and set(meta) == set(SCOPE) | {"files"}, "incomplete W8 archive")
    items = list(folder.rglob("*"))
    need(all(not p.is_symlink() for p in items) and
         {p.relative_to(folder).as_posix() for p in items if not p.is_dir()} == MEMBERS | {"index.json"},
         "unexpected archive member")
    records = {}
    for name, claim in files.items():
        data = read(folder/name, claim)
        records[name] = json.loads(data) if name.endswith(".json") else data
    need(files["checkpoints.bin"] == FIRST and files["full/index.json"] == INDEX and
         files["host.json"] == "418d7a256ea1997bdf49fca1cb97e7f5a78f2663db198d7e430497bbb13854bd", "unreviewed source files")
    return records


def totals(session, old, count):
    host, traffic = session["host"], session["traffic"]
    tx = traffic["work"]
    expect(session, schema="siant-norm-host-"+("512" if count == 512 else "smoke7")+"-v1",
           transport="host", converter=CANON, norm_policy="stream", timed=False, deployable=False,
           hardware_verified=False, baseline_sha256=live.BASE, saved_work_frames=count*122,
           extra_ddr_observations=count*122)
    expect(session["config"], model="smollm2", precision="w8a8", schedule="paired",
           prompt_ids=list(PROMPT), eos_id=0, max_new_tokens=count-4, image_sha256=sim.IMAGE)
    expect(host, ok=True, hardware_verified=False, deployable=False, model_id=MODEL, nodes=4,
           windows=8, seed_bytes=WEIGHTS["w8a8"]+131072, ddr_bytes=159781376,
           positions=count, sampling="host_greedy_cluster_ddr_f32le", stop_reason="max_new_tokens",
           checkpoint_bytes=count*588288, checkpoints=count*333, workload_batches=tx["frames"],
           frames=tx["frames"]+16, commands=tx["frames"]+16+333*count+2448,
           generated_ids=old["generated_ids"][:count-4], input_ids=list(PROMPT)+host["generated_ids"][:-1])
    rows = traffic["steps"]
    need(len(rows) == count and traffic["kv_bytes"] == count*sim.KV_BYTES, "row coverage")
    for key, pin in zip(("source_sha256", "norm_sha256"), ROWS[count], strict=True):
        need(all(len(r[key]) == 64 for r in rows) and
             digest(b"".join(bytes.fromhex(r[key]) for r in rows)) == pin, "changed observations "+key)
    for k in ("frames", "mcu_frames", "request_bytes", "mcu_request_bytes", "reply_bytes", "records"):
        need(tx[k] == sum(s[k] for s in rows), "counter sum "+k)
    distribution = {str(k): sum(r["by_endpoint"][str(k)] for r in rows) for k in live.peer.ROUTES}
    expect(tx, by_endpoint=distribution, peak=8)
    expect(host, workload_by_endpoint=distribution, prefetch_bytes=host["load_bytes"],
           flush_bytes=host["store_bytes"])
    sent = host["mcu_bytes"]["by_node"]
    need(len(sent) == 4 and sum(sent) == tx["mcu_request_bytes"]+416, "RX bytes")
    expect(host["mcu_bytes"], received=sum(sent), replies=tx["mcu_frames"]+8,
           wraps=sum(b//2048 for b in sent))
    for tag, path in PROVENANCE.items():
        need(session["provenance"][tag+"_sha256"] == file_hash(ROOT/path), "source changed "+path)


def accounting(row, packet, step, n):
    # A 128-row KV block adds 30 MCU and 60 Fabric batches on each of
    # endpoints 0..2. Node three has no KV group.
    group = n//128
    targets = (969+30*group, 2125+60*group, 726+30*group, 1578+60*group,
               726+30*group, 1578+60*group, 575, 1187)
    counts = dict(zip(map(str, live.peer.ROUTES), targets, strict=True))
    mcu, fabric = sum(targets[::2]), sum(targets[1::2])
    records = row["mcu_records"]
    need(mcu+7 <= records <= 8*mcu, "ISA record count")
    rx = 20*mcu + 32*records
    expect(row, position=n, frames=mcu+fabric, mcu_frames=mcu, uart_bytes=rx+52*mcu,
           request_bytes=rx+52*fabric, reply_bytes=52*(mcu+fabric), record_peak=8)
    expect(packet, position=n, by_endpoint=counts, independent_norms=61, frames=row["frames"],
           mcu_frames=mcu, mcu_request_bytes=rx, records=records+fabric, peak=8,
           requests_sha256=row["request_sha256"], replies_sha256=row["reply_sha256"],
           request_bytes=row["request_bytes"], reply_bytes=row["reply_bytes"], kv_sha256=row["kv_sha256"])
    expect(step, input_id=row["input_id"], sha256=row["sha256"], logits_sha256=row["logits_sha256"],
           top1=row["top1"], batches=row["frames"], position=n, bytes=588288, checkpoints=333)


def join(session, runs, index, simulations, count):
    baseline = runs/"dc076eb/long/canonical-w8a8-paired.json"
    timing = runs/"f5277be/timing"
    old, reference = sim.references(timing)
    need(count in (7, 512) and set(simulations) == set(RATES), "missing rate")
    need(same(old, json.loads(read(baseline, live.BASE))["host"]), "reference C session")
    need(live.compare(session, baseline, count) == count*122, "scope")
    totals(session, old, count)
    expect(index, schema=sim.SCHEMA, mode="Full", positions=512, hardware_verified=False,
           baseline_sha256=sim.TIMING, engine_sha256=FULL, source_sha256=sim.SOURCE,
           image_sha256=sim.IMAGE)
    host, tx = session["host"], session["traffic"]
    for rate, data in simulations.items():
        prior = reference[rate]
        rows = data["steps"]
        need(len(rows) == 512 and same(data["header"], prior["header"])
             and data["header"]["data_Bps"] == rate and data["layout_sha256"] == host["layout_sha256"],
             "clock or layout mismatch")
        need(same(index["intervals"][str(rate)], sim.intervals(rows, prior["steps"])), "clock ranges")
        for i, row in enumerate(rows[:count]):
            start = rows[i-1]["end_ns"] if i else 0
            last = rows[i-1]["top1"] if i else None
            sim.compare(row, prior["steps"][i], old["steps"][i], start, last, rate)
            accounting(row, tx["steps"][i], host["steps"][i], i)
        for key in ("load_bytes", "store_bytes", "dma_commits", "dma_segments"):
            need(sum(row[key] for row in rows[:count]) == host[key], "DMA total "+key)
        if count == 512:
            expect(data, checkpoints_sha256=host["checkpoints_sha256"], kv_sha256=tx["kv_sha256"],
                   request_sha256=tx["work"]["requests_sha256"], reply_sha256=tx["work"]["replies_sha256"])


def recover(manifest, weights, raw, session):
    """Use only the checked embedding row, its scale, gains, and committed residuals."""
    expect(manifest["image"], sha256=sim.IMAGE, bytes=WEIGHTS["w8a8"])
    need(weights.name == "weights.bin" and weights.is_file() and not weights.is_symlink()
         and file_hash(weights) == sim.IMAGE, "wrong W8 weights")
    first = session["host"]["steps"][0]
    need(len(raw) == 588288 and digest(raw) == FIRST, "M7 readback bytes")
    values = unpack("<147072f", raw)
    need(all(map(isfinite, values)), "nonfinite prefill")
    logits = values[-49152:]
    a, b = nsmallest(2, range(len(logits)), key=lambda i: (-logits[i], i))
    scores = raw[-4*len(logits):]
    expect(first, position=0, phase="prefill", input_id=504, top1=a, top2=b, sha256=FIRST,
           top1_f32le=scores[4*a:4*a+4].hex(), top2_f32le=scores[4*b:4*b+4].hex(),
           logits_sha256=digest(scores))
    with weights.open("rb") as source:
        plan = cpu.plan(manifest, source, raw)
    data = plan["windows"]
    ins, outs = sha256(), sha256()
    for i in range(61):
        block = data[i*4608:(i+1)*4608]
        need(len(block) == 4608, "short observation")
        ins.update(block[:2304])
        outs.update(block[2304:])
    expect(session["traffic"]["steps"][0], source_sha256=ins.hexdigest(), norm_sha256=outs.hexdigest())
    return plan


def arm_checks(summary, ev, rx, session, row, plan, raw):
    tx = session["traffic"]["steps"][0]
    host = session["host"]
    transport = "c0da1469a91f6d343339765fc5214c8d4f77f4d9314631df0440682560095449"
    expect(ev, kind="siant-norm19-cpu", experimental=True, opt_in_only=True,
           model="smollm2", precision="w8a8", schedule="paired", nodes=4,
           positions=1, input_ids=[504], generated_ids=[], physical_protocol=None,
           startup="generated_Reset_Handler_from_vectors", program_counter_handoff=False,
           mmio="synthetic", irq_delivery="manual_from_vector_table", irq_stacking=False,
           grant="model_hook_after_16_startup_frames", node_identity="simulated_roster",
           rx=rx, deployable=False, flashed=False, hardware_verified=False, host_release_allowed=False,
           external_access=False, hardware_speedup=None, measured_bandwidth=None, stack_worst_case=None,
           engine_build="ninja", engine_sha256=ENGINE, elf_sha256=ELF[rx], image_sha256=sim.IMAGE,
           checkpoints_sha256=FIRST, transport_sha256=transport,
           work_requests_sha256=tx["requests_sha256"], work_replies_sha256=tx["replies_sha256"])
    extra = {"deepest_stores", "ok", "evidence_sha256", "mcu_batches", "commits", "segments",
             "work_batches", "read_bytes", "write_bytes", "uart", "step"}
    need(len(summary) == 71 and (summary.keys()-ev.keys()) == extra, "M7 summary schema")
    expect(summary, **{k:ev[k] for k in summary.keys()-extra})
    expect(ev["inputs"], mode="norm_first", engine_sha256=ENGINE, image_sha256=sim.IMAGE)
    need(len(ev["sources"]) == 31, "source coverage")
    for name, pin in ev["sources"].items():
        path = (ROOT/name).resolve()
        need(path.is_relative_to(ROOT) and file_hash(path) == pin, "changed M7 source "+name)

    # Read the 30 layers in the order used on the wire, independently of
    # allocations and of the addresses chosen by the Full planner.
    parts = {}
    for role, start, size in (("q", 0, 2304), ("q_rope", 2304, 2304), ("kv", 4608, 1536),
                              ("heads", 6144, 2304), ("h", 8448, 2304), ("x", 10752, 2304)):
        parts[role] = digest(b"".join(raw[i+start:i+start+size] for i in range(0, 391680, 13056)))
    need(tx["kv_sha256"] == parts["kv"], "prefill KV")
    expect(ev, components=dict(parts, logits=digest(raw[391680:])))
    result = ev["result"]
    trace = result["arm"]["common"]
    stats = result["arm"]["observations"]
    need(same(trace, result["c"]["common"]), "embedded C/M7 record")
    expect(trace, positions=1, frames=9480, commands=12261, workload_batches=tx["frames"],
           workload_by_endpoint=tx["by_endpoint"], layout_sha256=host["layout_sha256"],
           checkpoints=333, checkpoint_bytes=len(raw), checkpoints_sha256=FIRST, seed_bytes=host["seed_bytes"],
           work_requests_sha256=tx["requests_sha256"], work_replies_sha256=tx["replies_sha256"])
    expect(host["steps"][0], **trace["step"])
    expect(trace["mcu_bytes"], received=tx["mcu_request_bytes"]+416, replies=tx["mcu_frames"]+8)
    counters = {k:row[k] for k in ("load_bytes","store_bytes","dma_commits","dma_segments")}
    counters.update(prefetch_bytes=row["load_bytes"], flush_bytes=row["store_bytes"])
    expect(result["c"], observations=counters)
    expect(stats, **counters, arm_frames=tx["mcu_frames"]+8, arm_workload_batches=tx["mcu_frames"],
           arm_commits=5324, arm_segments=36606, arm_probes=3*5324, uart_rx_stream=rx,
           arm_read_bytes=row["load_bytes"], arm_write_bytes=row["store_bytes"], transport_sha256=transport)
    hal = stats["hal19"]
    expect(hal, startup=True, elf_sha256=ELF[rx], entry="vector", handoff="generated_main_call",
           node_id_source="simulated_roster", physical_protocol=None, hardware_verified=False, deployable=False)
    nodes = hal["nodes"]
    need(len(nodes) == 4, "four M7 CPUs")
    for k, key in (("commits","dma_commits"), ("segments","dma_segments"),
                   ("read_bytes","load_bytes"), ("write_bytes","store_bytes")):
        need(sum(n[k] for n in nodes) == row[key], "M7 total "+k)
    for i, node in enumerate(nodes):
        replies = tx["by_endpoint"][str(i)]+2
        expect(node, node_id=i, uart_replies=replies, uart_rx_stream=rx,
               uart_received=trace["mcu_bytes"]["by_node"][i])
        n = node["segments"]
        expect(node["calls"], HAL_MDMA_Start_IT=n, HAL_MDMA_IRQHandler=n, HAL_OSPI_Command=n,
               HAL_OSPI_IRQHandler=n, HAL_UART_Receive_DMA=1, HAL_UART_Transmit_DMA=replies,
               fw_ospi_bind=1, board_send=replies, lab_decide=5*node["commits"])
        expect(node["memory"], node=i, deepest_changed_byte=1916, worst_case_bytes=None)
    # The trace retains each per-row digest, not every intermediate DDR byte.
    # Reconstruct those bytes independently and require the observed digests.
    observations = cpu.verify(plan, trace, stats, plan["windows"], 0x08009000, result["fault"])
    expect(ev, observations=observations)
    expect(summary, ok=True, step=trace["step"], uart=trace["mcu_bytes"], deepest_stores=[1916]*4,
           commits=stats["dma_commits"], segments=stats["dma_segments"], read_bytes=row["load_bytes"],
           write_bytes=row["store_bytes"], work_batches=tx["frames"], mcu_batches=tx["mcu_frames"])


def bind(build, simulation, rate, old):
    # This pass may see the known IDs. It reconstructs requests and checks
    # the replies and the previous plan, independent of the live session.
    sequence = norm_check.sequence()
    tx, rx = sha256(), sha256()
    ids = [r["input_id"] for r in simulation["steps"]]
    wires = norm_check.stream(build/"bin/siant-norm-check", rate, ids)
    for row, (request, reply), prior in zip(simulation["steps"], wires, old["steps"], strict=True):
        sim.packed.wire(request, reply, sequence, row)
        expect(row, request_sha256=digest(request), reply_sha256=digest(reply),
               request_bytes=len(request), reply_bytes=len(reply))
        sim.restore(request, prior)
        tx.update(request)
        rx.update(reply)
    expect(simulation, request_sha256=tx.hexdigest(), reply_sha256=rx.hexdigest())


def rejects(verify, mutations):
    """Mutate a parsed observation while leaving outer digest checks out of the test."""
    for mapping, key, value in mutations:
        original = mapping[key]
        need(not same(original, value), "ineffective test "+str(key))
        mapping[key] = value
        try:
            verify()
        except ValueError:
            pass
        else:
            raise AssertionError("accepted a changed observation "+str(key))
        finally:
            mapping[key] = original
    return len(mutations)


def controls(session, sims, audit):
    tx, host = session["traffic"], session["host"]
    bad = "0"*64
    changes = [(session, "timed", 0), (session, "hardware_verified", True),
               (session, "extra_ddr_observations", 122), (session, "saved_work_frames", 512),
               (session["provenance"], "runner_sha256", bad), (host["generated_ids"], 2, 13),
               (host["steps"][5], "input_id", 13), (host, "commands", 1),
               (host["mcu_bytes"], "wraps", 0), (host, "dma_segments", 1),
               (host, "prefetch_bytes", 0), (tx, "kv_sha256", bad), (tx["work"], "replies_sha256", bad),
               (tx["steps"][511], "norm_sha256", bad), (tx["steps"][233], "source_sha256", bad),
               (tx["steps"][127], "independent_norms", 60), (tx["steps"][128], "requests_sha256", bad),
               (tx["steps"][255], "kv_sha256", bad), (tx["steps"][256], "peak", 9),
               (tx["steps"][383], "records", 0), (tx["steps"][384]["by_endpoint"], "128", 0),
               (tx["steps"][511], "reply_bytes", 0), (host["steps"][511], "top1_f32le", "FFFFFFFF")]
    for sim_data in sims.values():
        rows = sim_data["steps"]
        changes += [(rows[0], "original_request_sha256", bad), (rows[127], "start_ns", 0),
                    (rows[128], "uart_bytes", 0), (rows[255], "norm_read_bytes", 0),
                    (rows[256], "load_bytes", 0), (rows[383], "dma_commits", 0),
                    (rows[384], "compute_busy_ns", 0), (rows[511], "logits_sha256", bad),
                    (sim_data, "kv_sha256", bad)]
    return rejects(audit, changes)


def arm_controls(summary, ev, audit):
    arm = ev["result"]["arm"]
    obs = arm["observations"]
    bad = "0"*64
    fault = ev["result"]["fault"]
    return rejects(audit, [
        (summary, "hardware_speedup", 1), (summary, "generated_ids", [6515]),
        (ev, "deployable", True), (ev, "irq_stacking", True), (ev, "positions", 512),
        (ev, "elf_sha256", bad), (ev, "transport_sha256", bad), (ev["components"], "kv", bad),
        (arm["common"]["path"][191], 1, "00"), (obs["copies"][92], 5, 0),
        (obs["norms"][0], "input", bad), (obs["norms"][60], "output", bad),
        (obs["norms"][1], "source", live.X), (obs["norms"][5], "pc", 0),
        (obs["probes"][60], 0, 0), (obs["hal19"]["nodes"][3]["calls"], "HAL_MDMA_Start_IT", 0),
        (fault, "retry", "00"), (fault, "batch", 9), (fault["after"], "kernels", 24),
        (fault["after"]["fabric"], "dma_commits", 91), (fault, "checkpoint_permitted", True)])


def check(args):
    manifest = args.weights.with_name("manifest.json")
    fresh = None
    if args.build:
        fresh = live.live(args.build/"bin/siant-norm-feedback",
                          args.build/"tests/firmware/libsiant-fw-replay.so", manifest, 7)
        fresh["saved_work_frames"] = live.compare(fresh, args.runs/"dc076eb/long/canonical-w8a8-paired.json", 7)
    files = load_bundle(args.bundle, args.sha256)
    session = files["host.json"]
    idx = files["full/index.json"]
    data = {rate:files[f"full/{rate}.json"] for rate in RATES}
    for rate in RATES:
        read(args.bundle/f"full/{rate}.json", idx["result_sha256"][str(rate)])
    need(same(files["manifest.json"], json.loads(read(manifest, session["provenance"]["manifest_sha256"]))),
         "manifest drift")
    expect(session["provenance"], engine_sha256=ENGINE, library_sha256=LIBRARY)

    def audit():
        join(session, args.runs, idx, data, 512)

    audit()
    count = controls(session, data, audit) if args.negative else 0
    raw = files["checkpoints.bin"]
    plan = recover(files["manifest.json"], args.weights, raw, session)
    for rx in ELF:
        summary = files[f"rx{rx}/summary.json"]
        document = files[f"rx{rx}/evidence.json"]
        read(args.bundle/f"rx{rx}/evidence.json", summary["evidence_sha256"])

        def for_route():
            arm_checks(summary, document, rx, session, data[RATES[0]]["steps"][0], plan, raw)

        for_route()
        if args.negative:
            count += arm_controls(summary, document, for_route)
    if fresh:
        join(fresh, args.runs, idx, data, 7)
        for name in ("host", "traffic"):
            need(same(fresh[name]["steps"], session[name]["steps"][:7]), "changed prefix "+name)
        _, previous = sim.references(args.runs/"f5277be/timing")
        for rate in RATES:
            bind(args.build, data[rate], rate, previous[rate])
    print(json.dumps(dict(SCOPE, ok=True, digest=args.sha256, live_positions=7 if fresh else 0,
                          rebound_rates=list(RATES) if fresh else [], negatives=count,
                          batches=session["host"]["workload_batches"], scalar_rows=512*61,
                          kv_bytes=session["traffic"]["kv_bytes"]), sort_keys=True))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("runs", "weights", "bundle"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--build", type=Path)
    check(parser.parse_args())
