"""Verify recovery of a Tiny cluster after a real short STORE in a CPU-only test."""
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_chain19 as chain
from test_chain19 import auto, hand, require, segment, vf

ENTRY = HERE/"recover19_entry.py"
SCOPE = dict(auto.SCOPE, kind="siant-recover19", model="tiny-dense", precision="w4a8",
             schedule="paired", aborted_position=1, failed_store_moved=127, failed_store_requested=128,
             initial_epoch=1, recovered_epoch=2, same_cluster=True, recovery="restart_from_first_input",
             retained="dirty_sram_and_host_fabric", physical_recovery=None)
# Derived outside the guest from a separate C live run. Epoch 2 replaces 1,
# with the four previously active controls reporting their next sequences.
WIRE = ("6b7f4a71ba213d1791c95690ea1e168578e746299e03ec85c46c3b60557bf858",
        "c50d7868a4f81c4ac72215d26d904ac14f856e1fec72547affcf8722cca37a38")
SEQUENCES = {0: 61, 1: 35, 2: 24, 3: 24, 128: 134, 129: 82, 130: 55, 131: 55}
X = hand.X


def request(endpoint, epoch, seq, *records):
    return hand.frame(endpoint, epoch, seq, records).hex()


def response(endpoint, epoch, seq, code=0, index=65535, completed=1, detail=0, info=(0, 0, 0, 0, 0)):
    raw = struct.pack("<HH7I", code, index, completed, detail, *info)
    return hand.frame(endpoint, epoch, seq, [raw], 255 if code else 129).hex()


def check_frames(result, cfg, raw):
    event = result["boundary"]
    op = hand.instruction
    interrupted = request(0, 1, 61, op(43, X+1024, X, X+2080, 1, 32, fmt=2), op(17, X+1024, 0, 61, 128))
    flush = op(130, 0, 61, 18816, 0, 128)
    require(event["held"] == [1, 61, 0, 61, 128, 0, 0] and
            (event["reset"], event["wrong_generation"], event["observable"], event["moved"]) == (-1, 1, 0, 127)
            and event["request"] == interrupted and
            event["error"] == event["retry"] == response(0, 1, 61, 14, 1, 1, 4) and
            event["old_reset_request"] == request(0, 1, 0, op(2)) and
            event["old_reset"] == response(0, 1, 0, 3, completed=0, detail=62) and
            event["flush"] == request(128, 1, 134, flush) and event["refused"] == response(128, 1, 134, 11, 0, 0) and
            result["successful_flush"] == [request(128, 2, 134, flush), response(128, 2, 134)],
            "wrong failure, COMMIT, retry or FLUSH")
    source = struct.pack("<32f", *vf.Decoder(cfg["model"], cfg["precision"]).embedding(5))
    require(event["partial"] == dict(axi=0x24000400, source=source.hex(), staging=source[:-1].hex())
            and result["completed"] == source.hex() and event["prefix_sha256"] == segment.digest(raw[:1792]),
            "failed STORE did not match independent token 5")
    before = dict(dma_commits=252, dma_segments=252, load_bytes=23432, prefetch_bytes=23432,
                  store_bytes=4864, flush_bytes=4864)
    require(event["before"] == before and event["during"] == event["after"]["stats"] ==
            dict(before, dma_segments=253, store_bytes=4991) and event["after"]["ops"] == 74 and
            event["after"]["submitted"] == 102, "publication or DMA counters changed")
    first = [op(16, X, 0, 1, 32), op(16, X+2080, 4, 1, 4)]
    require(result["rejected"] == dict(old=request(0, 1, 1, *first), incoming=request(0, 2, 1, *first),
                                       reply=response(0, 1, 1, 3, completed=0, detail=1),
                                       ticket_probes=[0, 1, 1, 0], extra_uart_rx=84, extra_uart_tx=52),
            "old request replayed or wrong-generation window accepted")


def check_rollover(result):
    require(result["ready"] == [False]*4+[True] and result["seed_count"] == 36 and result["no_old_values"]
            and result["sequences"] == {str(node): count for node, count in SEQUENCES.items()},
            "wrong restart barrier or changed seeds")
    startup, shadow = [], []
    for epoch in (0, 2):
        for ep in (0, 128, 1, 129, 2, 130, 3, 131):
            cmd = request(ep, epoch, 0, hand.instruction(2 if epoch else 3))
            info = (0, 0, 0, 0, 0)
            if not epoch:
                if ep < 4:
                    info = (0, 0, 0, 262144, 98304)
                    shadow.append(response(ep, 0, 0, info=(1, 1, 1, 262144, 98304)))
                else:
                    info = (1, 1, SEQUENCES[ep]+1, 8, 65536)
            startup.append([cmd, response(ep, epoch, 0, info=info)])
    require(result["startup"] == startup and result["shadow"] == shadow, "expected clean MCUs and retained fabric")


def check_irq(rx, counts, n, wraps):
    expected = {"15": 1, str(27+rx): wraps, "28": n, "55": n}
    require(counts == expected and wraps > 0, "UART interrupts do not match actual frames")


def check_node(i, result, image, audit, rx):
    history = result["boot_log"][i]
    arm = result["arm"]
    node = arm["hal19"]["nodes"][i]
    first, again = history["boot"], node["boot"]
    auto.check_boot(first, image, rx, [i, 0, 1, 2, 3], 8)
    changed = {"old_bss_sha256", "old_data_sha256", "reason", "retained", "sram_sha256"}
    require(set(first) == set(again) and {k for k in first if first[k] != again[k]} == changed
            and again["reason"] == "after_short_store" and history["current"] == again["retained"]
            and history["clock"] == node["clock_registers"] and
            history["current"][".valid"] != again["valid_after_sha256"] == segment.digest(bytes(45056))
            and first["starts"] == 1 and first["node"] == i and first["unset_rejected"] and
            not any(first["counters"].values()) and first["rx_ndtr"] == 2048 and first["tx_ndtr"] == 0,
            "did not reset from dirty SRAM through the same service")
    previous, current = history["memory"], node["memory"]
    auto.check_memory(previous, i, audit, True)
    depth = auto.check_memory(current, i, audit, True)
    require(previous["flash_sha256"] == current["flash_sha256"] == audit["flash"]["mapping_sha256"] and
            previous["store_trace"]["observed_stores"] < current["store_trace"]["observed_stores"],
            "memory or stack monitor changed across reset")
    prior = history["replies"]
    require(prior == SEQUENCES[i]+2+(3 if i == 0 else 0) and history["calls"]["HAL_UART_Transmit_DMA"] == prior and
            history["calls"]["fw_kernel"] == [74, 59, 47, 47][i] and
            history["calls"]["fw_kernel"] == sum(v for k, v in result["previous_ops"][i].items() if int(k) >= 32),
            "wrong interrupted prefix")
    check_irq(rx, history["irq"], prior, history["uart_received"]//2048)
    replies = arm["workload_by_endpoint"][str(i)] + 2 + (i == 0)
    check_irq(rx, node["irq_calls"], replies, node["uart_wraps"])
    n = node["segments"]
    calls = node["calls"]
    require(node["node_id"] == node["diagnostic"][1] == i and node["uart_rx_stream"] == rx and
            node["enabled"] == again["enabled"] and
            node["interrupts"] == {k: image["vectors"][k] for k in node["irq_calls"]} and
            node["uart_received"] == arm["mcu_bytes"]["by_node"][i]+(84 if i == 0 else 0) and
            node["uart_replies"] == replies and node["uart_received"]//2048 == node["uart_wraps"] and
            calls == dict(HAL_UART_Receive_DMA=1, HAL_UART_Transmit_DMA=replies, board_send=replies,
                          HAL_MDMA_Start_IT=n, HAL_MDMA_IRQHandler=n, HAL_OSPI_IRQHandler=n, HAL_OSPI_Command=n,
                          HAL_OSPI_Receive_DMA=node["hal_state"][3], HAL_OSPI_Transmit_DMA=node["hal_state"][4],
                          fw_kernel=[381, 311, 235, 235][i], fw_ospi_bind=1, lab_decide=5*node["commits"]),
            "wrong restarted UART or CPU path")
    return depth


def check_control(control, result, rx):
    # An independent fault replica goes through a legal, newer wire RESET,
    # without running the reset vector or replaying any valid work.
    require(control["boundary"] == result["boundary"] and control["cluster_idle"] is False and
            control["peer_idle"] is True and control["vector_restarted"] is False and
            not control["published"] and not control["kernels_after_reset"] and
            control["totals"] == dict(prefetch_bytes=0, flush_bytes=0, load_bytes=0, store_bytes=0,
                                      dma_commits=252, dma_segments=253), "wrong peer state on protocol RESET")
    rows = []
    for epoch in (2, 0):
        for ep in (0, 128, 1, 129, 2, 130, 3, 131):
            info = (0, 0, 0, 0, 0) if epoch else (1, 2, 1, *((8, 65536) if ep >= 128 else (262144, 98304)))
            rows.append([request(ep, epoch, 0, hand.instruction(2 if epoch else 3)),
                         response(ep, epoch, 0, info=info)])
    require(control["replies"] == rows and len(control["before"]) == len(control["after"]) == 4,
            "protocol probe did not report READY")
    for i, (a, b, x) in enumerate(zip(control["before"], control["after"], result["boot_log"], strict=True)):
        require(a["starts"] == b["starts"] == 1 and a["node"] == b["node"] == i and
                a["boot"] == b["boot"] == x["boot"] and a["grant_installed"] and b["grant_installed"] and
                a["pools"] == x["current"] and a["calls"] == x["calls"] and a["memory"] == x["memory"] and
                a["diagnostic"] == x["diagnostic"] and a["registers"] == b["registers"] == x["clock"] and
                b["diagnostic"] == [0x5349414e, i, 3, 0, 0, 0, 0], "unexpected CPU reset in protocol-only case")
        require(b["state"] == a["state"][:10]+[1]+[0]*9 and
                {k for k in a["pools"] if a["pools"][k] != b["pools"][k]} == {".valid", ".dma_tx", ".dma_rx"}
                and b["pools"][".valid"] == segment.digest(bytes(45056)), "wrong retention after protocol RESET")
        require(b["frames"] == a["frames"]+2 and b["received"] == a["received"]+104 and
                b["calls"] == dict(a["calls"], HAL_UART_Transmit_DMA=b["frames"], board_send=b["frames"]),
                "extra computation or reinitialization on protocol RESET")
        for item in (a, b):
            check_irq(rx, item["irq"], item["frames"], item["received"]//2048)
    require(control["after"][0]["state"][:3] == [102, 101, 1], "lost prior transfer failure")
    return dict(ready_endpoints=8, peer_idle=True, cluster_idle=False, retained_grants=4, vector_restarted=False,
                previous_position_visible=False, node0_transfer_counts=control["after"][0]["state"][:3])


def check(rx, cfg, image, audit, result):
    raw = bytes.fromhex(result.pop("raw"))
    arm, c = result["arm"], result["c"]
    require(len(raw) == 8960 and segment.digest(raw) == auto.REFERENCES["tiny-dense"][0] ==
            arm["checkpoints_sha256"] and segment.digest(segment.encoded(c)) == vf.TINY_HOST,
            "unexpected Tiny reference")
    comparison = vf.tiny_check(raw, cfg, arm)
    check_frames(result, cfg, raw)
    check_rollover(result)
    require(set(k for k in c if c[k] != arm[k]) == {"replies_sha256", "dma_commits", "dma_segments"}
            and (result["wire_requests_sha256"], arm["replies_sha256"]) == WIRE
            and arm["arm_commits"] == arm["arm_segments"] == c["dma_commits"] == c["dma_segments"] == 1282
            and arm["dma_commits"] == arm["arm_commits"]+252 and arm["dma_segments"] == arm["arm_segments"]+253
            and arm["uart_resource_sha256"] == image["uart"]["resource_sha256"] and arm["uart_rx_stream"] == rx
            and arm["arm_frames"] == arm["mcu_bytes"]["replies"] == 734 and arm["uart_replies"] == 735
            and arm["uart_received"] == arm["mcu_bytes"]["received"]+84, "wrong retained peer or wire history")
    hal = arm["hal19"]
    require(hal["handoff"] == SCOPE["handoff"] and hal["startup"] and hal["node_id_source"] == SCOPE["node_identity"]
            and hal["elf_sha256"] == image["sha256"] == auto.IMAGES[rx] and
            len(hal["nodes"]) == len(result["boot_log"]) == len(result["previous_ops"]) == 4,
            "wrong HAL configuration")
    depths = [check_node(i, result, image, audit, rx) for i in range(4)]
    return raw, comparison, depths


def collect(args, work, stages):
    stages.append("verify_linux_sources")
    env, peer = chain.environment(args, work)
    common, routes, summary = None, [], []
    for source in env["linux"]["projects"]:
        rx = source["rx"]
        stages.append(f"reset_and_recover_rx{rx}")
        old, prior = chain.reopen(work, rx, source, args.suite, peer)
        with TemporaryDirectory(dir=work) as private:
            cfg, image, audit, files, res = chain.execute(work, rx, old, prior, Path(private), args.wheel,
                                                          args.engine, ENTRY, 1)
        stages.append(f"verify_rx{rx}")
        raw, reference, depths = check(rx, cfg, image, audit, res)
        control = res.pop("protocol_only")
        protocol = check_control(control, res, rx)
        require(raw == hand.read_file(args.reference, len(raw)), "not the original Tiny readback")
        arm = res["arm"]
        shared = {k: res[k] for k in ("boundary", "c", "completed", "rejected", "shadow", "startup",
                                       "successful_flush", "wire_requests_sha256")}
        shared.update(transport=arm["transport_sha256"], replies=arm["replies_sha256"], reference=reference)
        if common is not None:
            require(shared == common, "changed across RX routes")
        common = shared
        routes.append(dict(rx=rx, inputs=cfg, files=files, result=res, protocol_only=control,
                           elf_sha256=image["sha256"],
                           **chain.linked(image, audit, prior)))
        summary.append(dict(rx=rx, elf_sha256=image["sha256"], deepest_stores=depths, startup_count_per_node=2,
                            protocol_only=protocol,
                            extra_stale_load_replies=1, uart_replies=arm["uart_replies"], uart_received=arm["uart_received"],
                            workload_and_join=arm["mcu_bytes"], peer_lifetime_commits=arm["dma_commits"],
                            peer_lifetime_segments=arm["dma_segments"], recovery_commits=arm["arm_commits"],
                            recovery_segments=arm["arm_segments"]))
    require([row["rx"] for row in routes] == [0, 2], "missing RX case")
    params = dict(SCOPE, input_ids=arm["input_ids"], generated_ids=arm["generated_ids"],
                  checkpoints_sha256=segment.digest(raw), bytes=len(raw), engine_sha256=files["fixtures/siant-feedback-engine"],
                  restored_frames_sha256=WIRE[0], restored_replies_sha256=WIRE[1], transport_sha256=arm["transport_sha256"])
    sources = chain.sources(Path(__file__).resolve(), ENTRY, chain.ROOT/"tools/reference/tiny.py")
    evidence = segment.encoded(dict(params, routes=routes, **env, sources=sources, reference=reference))
    brief = dict(params, ok=True, routes=summary, evidence_sha256=segment.digest(evidence))
    return {"summary.json": segment.encoded(brief), "evidence.json": evidence, "checkpoints.bin": raw}


def main(stages):
    args = chain.parser(__doc__).parse_args()
    chain.checked_engine(args.engine)
    require(segment.digest(hand.read_file(args.reference, 8960)) == auto.REFERENCES["tiny-dense"][0],
            "wrong clean Tiny reference")
    chain.publish(args, stages, "cpu-recovery-", collect)


if __name__ == "__main__":
    chain.cli(SCOPE, main)
