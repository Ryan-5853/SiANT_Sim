"""Explicit opt-in. One SmolLM2 W8A8 prefill with the norm test engine on four simulated M7s."""
import os
from pathlib import Path
import shutil
import stat
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import norm19_audit as audit_norm
import test_chain19 as chain
from test_chain19 import auto, hand, layout, require, segment, vf

SCOPE = dict(auto.SCOPE, kind="siant-norm19-cpu", experimental=True, opt_in_only=True,
             model="smollm2", precision="w8a8", schedule="paired", positions=1, input_ids=[504],
             generated_ids=[], test_plan="norm_residual_v1", hardware_speedup=None)

ENGINE = "siant-norm-feedback"
ENGINE_HASHES = {
    "ab0c3522df3e323b6825c06938fd45148f895425f678b7db2b52361ef5c0e168": "unix_makefiles",
    "5d4c362dc613bc1c8768829e302570d021228e6da68cb63b8f3e5e14bd6f15f0": "ninja",
}
IMAGE_HASH = "4a6089732f84f0c8a6ecebe06d1a74fb2a2cb5fccacc6de405dad23ba19dbd70"


def copy_engine(engine, dst):
    require(engine.name == ENGINE, "explicit norm engine required")
    with segment.assets.checked_open(engine, limit=4 << 20) as f:
        info = os.fstat(f.fileno())
        require(info.st_mode & 0o111 and not info.st_mode & (stat.S_ISUID | stat.S_ISGID),
                "unprivileged executable required")
        segment.h.fb._copy(f, dst, info.st_size)
    chosen = segment.locked.file_hash(dst)
    require(chosen in ENGINE_HASHES, "wrong norm ELF")
    dst.chmod(0o500)
    return chosen


def execute(work, rx, old, prior, directory, wheel, engine, manifest):
    require(prior["elf_sha256"] == vf.IMAGES[rx], "unexpected startup reference")
    image, audit, elf = layout.build(work, rx, old, prior, directory)
    require(image["sha256"] == auto.IMAGES[rx], "changed in-range ELF")
    cfg = dict(model="smollm2", precision="w8a8", schedule="paired", mode="norm_first",
               image_sha256=IMAGE_HASH)
    require(segment.assets.load_manifest(manifest, verify_image=False)["converter"] == segment.locked.CANON,
            "canonical W8A8 required")
    boot = directory/"scope"
    src = boot/"fixtures"
    src.mkdir(parents=True)
    fb = segment.h.fb
    fb.extract(wheel, boot/"package")
    shutil.copyfile(HERE.parent/"m7/boot_model.py", boot/"boot_model.py")
    shutil.copyfile(HERE/"norm19_entry.py", boot/"entry.py")
    for name in vf.FIXTURES:
        if name not in ("port.json", "port.elf"):
            shutil.copyfile(old/name, src/name)
    shutil.copyfile(elf, src/"port.elf")
    (src/"port.json").write_bytes(segment.encoded(image))
    for name in ("handoff19_model.py", "feedback_hal19_entry.py", "native_uart.py", "limit19_model.py",
                 "vector_feedback_model.py", "auto19_model.py"):
        shutil.copyfile(HERE/name, src/name)
    shutil.copyfile(HERE.parent/"m7/stack_model.py", src/"stack_model.py")
    shutil.copyfile(fb.CONTROLLER, src/"firmware_feedback.py")
    cfg["engine_sha256"] = copy_engine(engine, src/ENGINE)
    fb._stage_image(manifest, cfg, src)
    (src/"config.json").write_bytes(segment.encoded(cfg))
    files = segment.frozen(boot)
    require(files["fixtures/port.elf"] == image["sha256"] and files["fixtures/"+ENGINE] == cfg["engine_sha256"] and
            files["fixtures/peer.so"] == segment.locked.file_hash(work/"peer/peer.so"), "staging mismatch")
    result = segment.isolate(src, boot, dict(mode="hal", count=1))
    require(files == segment.frozen(boot), "isolated inputs changed")
    return cfg, image, audit, files, result


# Frozen independently from the test-only simulator. The wire digests include
# each whole work packet and CRC, excluding the initial 16 REPORT/RESET frames.
WORK = ("7e4ff4ce48830baf21f094f28534263d1a93db6c38faa263937a4d0fd8ca799b",
        "b382e5d82587f9301aba8ca7b7d5e53b9e1b13d72774b7414894516e40fbfcf0")
FIRST = "8f89582ce139de75533af48f4266e92c67c89bad9b9cd8f61fbab573135dc062"
KV = "d0a90051739aac93f3fb0bb72162d6ac0b415f0212f559b482f730b80631ec41"
LOGITS = "b021f7e46201741d4f5f39ce7e3560f6b6fc276d16df1140240b403c634ed58e"
# MCU work frames, records, kernels, LOAD, LOAD_ASYNC, fabric work frames,
# transfers, segments, read bytes, write bytes and work UART bytes in both directions.
NODES = ((969, 3977, 1727, 710, 555, 2125, 1695, 9583, 35058884, 731520, 197032),
         (726, 3400, 1545, 467, 555, 1578, 1300, 9098, 34272640, 266112, 161072),
         (726, 3400, 1545, 467, 555, 1578, 1300, 9098, 34272640, 266112, 161072),
         (575, 2889, 1305, 316, 555, 1187, 1029, 8827, 34218624, 204672, 133848))


def workload(result, rx, image, audit, original, plan):
    raw = bytes.fromhex(result.pop("raw"))
    windows = bytes.fromhex(result.pop("windows"))
    arm, host = result["arm"], result["c"]
    common = arm["common"]
    step = common["step"]
    require(raw == original and common == host["common"] and common["positions"] == 1 and common["frames"] == 9480
            and common["layout_sha256"] == "ba81926046f8dd85a6ed7608104991660dc35cf4acca43f148cb82a91a9644ae"
            and common["commands"] == 12261 and common["seed_bytes"] == 135570176
            and common["workload_batches"] == 9464 and common["checkpoints"] == step["checkpoints"] == 333
            and common["checkpoint_bytes"] == step["bytes"] == len(raw) == 588288
            and segment.digest(raw) == common["checkpoints_sha256"] == step["sha256"] == FIRST
            and (common["work_requests_sha256"], common["work_replies_sha256"]) == WORK,
            "norm request, reply or checkpoint mismatch")
    segment.finite(raw)
    components = chain.slices(raw, step)
    require([step["top1"], step["top2"]] == [6515, 3290] and
            components["logits"] == LOGITS and components["kv"] == KV, "prefill logits or KV differ")
    stats = arm["observations"]
    hal = stats["hal19"]
    require(hal["startup"] and hal["handoff"] == auto.SCOPE["handoff"]
            and hal["node_id_source"] == auto.SCOPE["node_identity"] and len(hal["nodes"]) == 4
            and hal["elf_sha256"] == image["sha256"] == auto.IMAGES[rx] and
            stats["uart_rx_stream"] == rx and stats["uart_resource_sha256"] == image["uart"]["resource_sha256"]
            and stats["arm_workload_batches"] == 2996 and stats["arm_frames"] == stats["uart_replies"] == 3004
            and stats["arm_probes"] == 3*5324 and stats["arm_commits"] == 5324 and stats["arm_segments"] == 36606
            and stats["uart_received"] == common["mcu_bytes"]["received"] == 497648
            and stats["uart_wraps"] == common["mcu_bytes"]["wraps"] == 241
            and stats["arm_read_bytes"] == 137822788 and stats["arm_write_bytes"] == 1468416,
            "wrong HAL19 image, identity, UART or transport")
    require(all(stats[k] == v for k, v in host["observations"].items()), "C and M7 peer counters differ")
    depths = []
    for i, row in enumerate(hal["nodes"]):
        kernels = auto.check_node(i, row, image, rx)
        depths.append(auto.check_memory(row["memory"], i, audit, False))
        require(row["memory"]["flash_sha256"] == audit["flash"]["mapping_sha256"],
                "different executable mapping")
        m, ops, math, load, asynchronous, fabric, commits, n, read, write, uart = NODES[i]
        observed = common["operations"][i]
        state, calls = row["hal_state"], row["calls"]
        require(row["operations"] == dict(observed, **{"2": 1, "3": 1}) and
                sum(observed.values()) == ops == state[11] and kernels == math and
                observed["16"] == load and observed["20"] == asynchronous and
                common["workload_by_endpoint"][str(i)] == m == row["uart_replies"]-2 and
                common["workload_by_endpoint"][str(i+128)] == fabric and
                row["uart_received"] + row["uart_replies"]*52 == uart+208 and
                sum(common["loads"][i].values()) == load+asynchronous and row["commits"] == commits and
                row["segments"] == n and row["read_bytes"] == read and row["write_bytes"] == write,
                f"incorrect node {i} counts")
        require(calls == dict(HAL_UART_Receive_DMA=1, HAL_UART_Transmit_DMA=m+2, board_send=m+2,
                              HAL_MDMA_Start_IT=n, HAL_MDMA_IRQHandler=n, HAL_OSPI_IRQHandler=n,
                              HAL_OSPI_Command=n, HAL_OSPI_Receive_DMA=state[3], HAL_OSPI_Transmit_DMA=state[4],
                              fw_kernel=math, fw_ospi_bind=1, lab_decide=5*commits), "wrong HAL calls")
    observations = audit_norm.verify(plan, common, stats, windows, image["symbols"]["fw_kernel"] & ~1, result["fault"])
    return raw, depths, components, observations


def reference(path):
    with segment.assets.checked_open(path, limit=588288*512) as f:
        require(os.fstat(f.fileno()).st_size in (588288, 588288*512), "wrong size of Full archive")
        raw = f.read(588288)
    require(segment.digest(raw) == FIRST, "wrong Full W8 first position")
    return raw


def collect(args, work, stages):
    stages.append("verify_linux_sources")
    env, peer = chain.environment(args, work)
    rx = args.rx
    source, = [row for row in env["linux"]["projects"] if row["rx"] == rx]
    stages.append("rebuild_sources")
    old, prior = chain.reopen(work, rx, source, args.suite, peer)
    stages.append("prefill")
    with TemporaryDirectory(dir=work) as private:
        cfg, image, audit, files, result = execute(work, rx, old, prior, Path(private), args.wheel,
                                                   args.engine, args.manifest)
    # Reference bytes are never mounted inside the isolated command runner.
    stages.append("reconstruct")
    manifest = segment.assets.load_manifest(args.manifest, verify_image=True)
    require(manifest["converter"] == segment.locked.CANON and manifest["image"]["sha256"] == IMAGE_HASH,
            "image changed")
    original = reference(args.reference)
    with segment.assets.checked_open(args.manifest.parent/"weights.bin", size=manifest["image"]["bytes"]) as f:
        plan = audit_norm.plan(manifest, f, original)
    raw, depths, components, observations = workload(result, rx, image, audit, original, plan)
    paths = (Path(__file__).resolve(), HERE/"norm19_entry.py", HERE/"norm19_audit.py")
    common, stats = result["arm"]["common"], result["arm"]["observations"]
    params = dict(SCOPE, rx=rx, engine_sha256=cfg["engine_sha256"], engine_build=ENGINE_HASHES[cfg["engine_sha256"]],
                  elf_sha256=image["sha256"], image_sha256=cfg["image_sha256"], checkpoints_sha256=FIRST,
                  transport_sha256=stats["transport_sha256"], work_requests_sha256=WORK[0], work_replies_sha256=WORK[1])
    evidence = segment.encoded(dict(params, **env, **chain.linked(image, audit, prior), files=files,
                                    inputs=cfg, result=result, components=components, observations=observations,
                                    mdma_fields=["batch", "seq", "window", "generation", "read", "axi", "ospi",
                                                 "bytes", "sha256"],
                                    sources=chain.sources(*paths)))
    summary = dict(params, ok=True, evidence_sha256=segment.digest(evidence), step=common["step"],
                   work_batches=common["workload_batches"], mcu_batches=stats["arm_workload_batches"],
                   uart=common["mcu_bytes"], commits=stats["dma_commits"], segments=stats["dma_segments"],
                   read_bytes=stats["load_bytes"], write_bytes=stats["store_bytes"], deepest_stores=depths,
                   observations=observations, components=components)
    return {"summary.json": segment.encoded(summary), "evidence.json": evidence, "checkpoints.bin": raw}


def main(stages):
    p = chain.parser(__doc__)
    p.add_argument("--rx", type=int, choices=(0, 2), required=True)
    p.add_argument("--manifest", type=Path, required=True)
    args = p.parse_args()
    require(args.engine.name == ENGINE and segment.digest(hand.read_file(args.engine, 4 << 20)) in ENGINE_HASHES,
            "expected the opt-in norm experiment release ELF")
    reference(args.reference)
    data = segment.assets.load_manifest(args.manifest, verify_image=False)
    require(data["converter"] == segment.locked.CANON and data["precision"] == "w8a8" and
            data["image"]["sha256"] == IMAGE_HASH, "wrong model image")
    chain.publish(args, stages, "cpu-norm-", collect)


if __name__ == "__main__":
    chain.cli(SCOPE, main)
