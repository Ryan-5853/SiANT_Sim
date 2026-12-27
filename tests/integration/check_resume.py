#!/usr/bin/env python3
"""Independent, post-run verifier for bounded SmolLM2 continuations on Linux."""
import argparse
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_hal_feedback as hal
import resume_accounting as acc
import runtime_inventory as runtime
import resume_reference as ref

same, check_sha, require = acc.equal, acc.check_sha, ref.need
ROPE = "d02d54e4868fde7af32368f98d7d70a0d7f67d080331eb9a618c55dea7bf809c"
MOVES = dict(commits="dma_commits", segments="dma_segments", read_bytes="load_bytes", write_bytes="store_bytes")
TRANSIENT = {"mmio", "header", "observations", "traffic", "runtime_sha256", "planner_sha256",
             "requests_sha256", "replies_sha256"}
PEER = {"mmio", "header", "mode", "rx", "observations", "runtime_sha256"}


def check_hal(report, rx, suite, images, phases, expected):
    """Bind all four nodes to the old, reviewed ELF and Linux CubeMX evidence."""
    header = images[str(rx)]
    same(report["header"], header, "HAL build")
    hal.check_origin(suite, header, rx)
    observed = report["observations"]
    hw = observed["hal19"]
    same({k: v for k, v in hw.items() if k != "nodes"},
         dict(deployable=False, external_access=False, hardware_verified=False, node_id_source="test_wrap",
              physical_protocol=None, startup=False, elf_sha256=header["elf_sha256"]), "HAL role")
    check_sha(observed["transport_sha256"])
    uart = dict(received=0, replies=0, wraps=0, by_node=[])
    host = dict(mcu_bytes=uart, workload_by_endpoint={})
    require(len(hw["nodes"]) == 4, "node count")
    for i, node in enumerate(hw["nodes"]):
        def total(key):
            return sum(p[str(i)].get(key, 0) for p in phases.values())

        amount, replies = total("request_bytes"), total("frames")
        uart["received"] += amount
        uart["replies"] += replies
        uart["wraps"] += amount//2048
        uart["by_node"].append(amount)
        host["workload_by_endpoint"][str(i)] = replies-2
        hal.check_node(node, i, rx, host)
        for key, field in MOVES.items():
            same(node[key], total(field), "HAL node "+str(i)+" "+key)
        # 4 KiB pages on TX from the pinned, 7-position HAL records.
        writes = ((468, 286, 286, 166)[i] + (60 if report["schedule"] == "pipeline" else 0))*report["count"]
        writes += phases.get("restore", {}).get(str(i), {}).get("dma_segments", 0)//2
        same(node["hal_state"][3:5], [total("dma_segments")-writes, writes], "read/write segment counts")
        same(node["hal_state"][11], total("instructions")-2, "MCU instruction count")
        check_sha(node["register_trace_sha256"])
    frames = uart["replies"]
    expected = dict(expected, cpu="cortex-m7", cpu_model=10, mmio="synthetic", console="hal_usart3",
                    control="host_c", deployable=False, hal19=hw, transport_sha256=observed["transport_sha256"],
                    uart_rx_stream=rx, uart_resource_sha256=header["hal19"]["uart_resource_sha256"],
                    uart_received=uart["received"], uart_replies=frames, uart_wraps=uart["wraps"],
                    arm_frames=frames, arm_workload_batches=frames-8, arm_probes=3*expected["dma_commits"],
                    **{"arm_"+k: expected[v] for k, v in MOVES.items()})
    same(observed, expected, "M7 observations")


def kv_digest(raw, n):
    return {key: ref.digest(ref.kv_rows(raw, n, i)) for i, key in enumerate(ref.MATRICES)}


def report_file(folder, end):
    files = {"checkpoints.bin", "report.json"}
    if end < ref.LIMIT:
        files.add("next")
    require(folder.is_dir() and not folder.is_symlink() and set(x.name for x in folder.iterdir()) == files,
            "unexpected output entries")
    doc = acc.read_document(folder/"report.json")
    data = ref.encode(doc)
    require(ref.exact_file(folder/"report.json", len(data)) == data, "noncanonical report")
    return doc


def verify(doc, name, schedule, backend, past, count, suite, baselines, details, initial, final, mmio="hooks"):
    full, old, short, images = baselines
    end = past+count
    require(backend in ("c", "rx0", "rx2"), "unsupported transport")
    rx = None if backend == "c" else int(backend[-1])
    for field in ("runtime_sha256", "planner_sha256", "requests_sha256", "replies_sha256"):
        check_sha(doc[field])
    stages = acc.confirmation(doc["traffic"], old, short, past, count)
    expected = acc.observations(stages)
    if rx is None:
        same(doc["observations"], expected, "C observations")
        header = doc["header"]
        check_sha(header["peer_sha256"])
        same(header, dict(firmware="host_c", deployable=False, external_access=False, hardware_verified=False,
                          physical_protocol=None, peer_sha256=header["peer_sha256"]), "host role")
    else:
        check_hal(doc, rx, suite, images, stages, expected)
    runtime.verify_span(doc, full["image_sha256"], rx, mmio)
    offset = old["ddr_bytes"]
    high = offset+past*2*ref.LAYERS*ref.HV*ref.LANE
    require(high <= 1 << 30, "DDR geometry")
    tokens = [row["top1"] for row in details["steps"] if row["position"] >= len(ref.PROMPT)-1]
    record = dict(schema="siant-fw-resume-v1", model="smollm2", name=name, mode="c" if rx is None else "hal",
                  rx=rx, ok=True, hardware_verified=False, external_access=False, startup=False, deployable=False,
                  physical_protocol=None, precision=old["precision"], schedule=schedule, norm_policy="stream",
                  sampling="host_greedy_cluster_ddr_f32le", past=past, count=count,
                  image_sha256=full["image_sha256"], layout_sha256=old["layout_sha256"], rope_sha256=ROPE,
                  prefix_offset=offset, ddr_bytes=high, input_id=full["input_ids"][past],
                  input_ids=full["input_ids"][past:end], generated_ids=tokens, steps=old["steps"][past:end],
                  checkpoints_sha256=details["checkpoints_sha256"], metadata_sha256=details["input_sha256"],
                  next_metadata_sha256=details["next_sha256"], initial_kv_sha256=initial, final_kv_sha256=final)
    same({k: v for k, v in doc.items() if k not in TRANSIENT}, record, "execution identity or readback")
    return record


def compare(a, b):
    """Two independently built peers must have identical public transcripts."""
    require(a["mode"] == "c" and b["mode"] == "hal", "C and M7 required")
    def common(doc):
        return {k: v for k, v in doc.items() if k not in PEER}

    same(common(a), common(b), "C vs M7 results and transport")
    same(a["observations"], {k: b["observations"][k] for k in a["observations"]}, "C vs M7 traffic")


def check(raw, name, schedule, backend, past, count, seed, output, baselines, suite=None, peer=None, mmio="hooks"):
    ref.interval(past, count)
    details = ref.check_files(raw, name, baselines[0], past, count, seed, output)
    initial, final = kv_digest(raw, past), kv_digest(raw, past+count)

    def inspect(transport, path, mode):
        doc = report_file(path, past+count)
        verify(doc, name, schedule, transport, past, count, suite, baselines, details, initial, final, mode)
        return doc

    chosen = inspect(backend, output, mmio)
    if backend != "c":
        require(peer is not None and suite is not None, "missing independent C peer or board evidence")
        other = inspect("c", peer, "hooks")
        # Same committed bytes, next packet, and token before comparing frame digests.
        require(ref.exact_file(peer/"checkpoints.bin", count*ref.ROW) ==
                ref.exact_file(output/"checkpoints.bin", count*ref.ROW), "C vs HAL binary data")
        if past+count < ref.LIMIT:
            ref.check_packet(peer/"next", ref.packet(raw, name, baselines[0], past+count))
        compare(other, chosen)
    else:
        require(peer is None and suite is None, "unexpected C-only argument")
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for item in ("runs", "reference", "input", "output", "suite", "peer"):
        parser.add_argument("--"+item, type=Path, required=item not in ("suite", "peer"))
    parser.add_argument("--case", choices=ref.NAMES, required=True)
    parser.add_argument("--schedule", choices=("paired", "pipeline"), required=True)
    parser.add_argument("--backend", choices=("c", "rx0", "rx2"), required=True)
    parser.add_argument("--mmio", choices=("hooks", "audit", "pages"), default="hooks")
    parser.add_argument("--past", type=int, required=True)
    parser.add_argument("--steps", type=int, required=True)
    args = parser.parse_args()
    ctx = acc.limits(args.runs, args.case, args.schedule)
    with ref.reference(args.reference, ctx[0]) as raw:
        doc = check(raw, args.case, args.schedule, args.backend, args.past, args.steps, args.input, args.output,
                    ctx, args.suite, args.peer, args.mmio)
    audit = {k: doc[k] for k in ("name", "schedule", "past", "count", "checkpoints_sha256", "generated_ids")}
    sys.stdout.buffer.write(ref.encode(dict(audit, backend=args.backend, mmio=args.mmio,
                                            report_sha256=ref.digest(ref.encode(doc)),
                                            hardware_verified=False, deployable=False, timed=False, ok=True)))


if __name__ == "__main__":
    main()
