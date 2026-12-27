"""Explicit opt-in. One SmolLM2 W4A8 prefill with the packed test engine on four simulated M7s."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_auto19 as auto
from test_auto19 import ROOT, hand, layout, legacy, port, require, reset, segment, vf
from packed19_audit import check_loads

SCOPE = dict(auto.SCOPE, kind="siant-packed19-cpu", experimental=True, opt_in_only=True,
             model="smollm2", precision="w4a8", schedule="paired", positions=1, input_ids=[504],
             generated_ids=[], test_plan="packed_projection_v1", hardware_speedup=None)


ENGINE = "siant-packed-feedback"
ENGINE_HASHES = {
    "1b59b75ebf55754e1a5d64eed708fb4414c9fb578cba0cc096597ccdd3ce9274": "unix_makefiles",
    "0218247979a3ba5857d687eb9118e61b7ce99196738311d5f6799831d1449271": "ninja",
}
IMAGE_HASH = "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c"


def copy_engine(engine, dst):
    require(engine.name == ENGINE, "explicit packed engine required")
    with segment.assets.checked_open(engine, limit=4 << 20) as f:
        info = os.fstat(f.fileno())
        require(info.st_mode & 0o111 and not info.st_mode & (stat.S_ISUID | stat.S_ISGID),
                "unprivileged executable required")
        segment.h.fb._copy(f, dst, info.st_size)
    chosen = segment.locked.file_hash(dst)
    require(chosen in ENGINE_HASHES, "wrong packed ELF")
    dst.chmod(0o500)
    return chosen


def execute(work, rx, old, prior, directory, wheel, engine, manifest):
    require(prior["elf_sha256"] == vf.IMAGES[rx], "unexpected startup reference")
    image, audit, elf = layout.build(work, rx, old, prior, directory)
    require(image["sha256"] == auto.IMAGES[rx], "changed in-range ELF")
    cfg = dict(model="smollm2", precision="w4a8", schedule="paired", mode="packed_first",
               image_sha256=IMAGE_HASH)
    require(segment.assets.load_manifest(manifest, verify_image=False)["converter"] == segment.locked.CANON,
            "canonical W4A8 required")
    boot = directory/"scope"
    src = boot/"fixtures"
    src.mkdir(parents=True)
    fb = segment.h.fb
    fb.extract(wheel, boot/"package")
    shutil.copyfile(HERE.parent/"m7/boot_model.py", boot/"boot_model.py")
    shutil.copyfile(HERE/"packed19_entry.py", boot/"entry.py")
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


# Raw work-frame digests and node counts from the independent 97d53fd C++ experiment.
WORK = ("11f873de5d05bb2e6aa1fff5dddc6bf995cb7f87cd8a996d540aac1f7fa6126c",
        "c32e9885f0b01bc1513e00c702e0c63a36a06955ee135d7be172824a8de792ad")
LOGITS = "1e97110eecf99e6e749262aa75e5ab8f8686cc52225e29057958205bf880431e"
# MCU work frames, records, kernels, LOAD, LOAD_ASYNC, fabric work frames,
# transfers, segments, read bytes, write bytes and work UART bytes in both directions.
NODES = ((910, 4037, 2207, 892, 254, 2006, 1576, 6404, 21928388, 731520, 194704),
         (606, 3399, 2025, 588, 254, 1398, 1120, 5858, 21001600, 266112, 152400),
         (606, 3399, 2025, 588, 254, 1398, 1120, 5858, 21001600, 266112, 152400),
         (455, 2888, 1785, 437, 254, 1007, 849, 5587, 20947584, 204672, 125176))


def workload(result, rx, image, audit):
    raw = bytes.fromhex(result.pop("raw"))
    arm, host = result["arm"], result["c"]
    common = arm["common"]
    step = common["step"]
    require(common == host["common"] and common["positions"] == 1 and common["frames"] == 8402
            and common["layout_sha256"] == "ecd15ee28a68d8c20a688b454a3b2c5a0b8201a8c785b3881bcb32af8fb27244"
            and common["commands"] == 10313 and common["seed_bytes"] == 82486016
            and common["workload_batches"] == 8386 and common["checkpoints"] == step["checkpoints"] == 333
            and common["checkpoint_bytes"] == step["bytes"] == len(raw) == 588288
            and segment.digest(raw) == common["checkpoints_sha256"] == step["sha256"] == vf.FIRST
            and (common["work_requests_sha256"], common["work_replies_sha256"]) == WORK,
            "packed request, reply or checkpoint mismatch")
    scores = raw[-4*49152:]
    top = sorted(range(49152), key=lambda i: -struct.unpack_from("<f", scores, i*4)[0])[:2]
    segment.finite(raw)
    require([step["top1"], step["top2"]] == top == [3427, 13936] and
            segment.digest(scores) == step["logits_sha256"] == LOGITS, "prefill logits differ")
    stats = arm["observations"]
    hal = stats["hal19"]
    require(hal["startup"] and hal["handoff"] == auto.SCOPE["handoff"]
            and hal["node_id_source"] == auto.SCOPE["node_identity"] and len(hal["nodes"]) == 4
            and hal["elf_sha256"] == image["sha256"] == auto.IMAGES[rx] and
            stats["uart_rx_stream"] == rx and stats["uart_resource_sha256"] == image["uart"]["resource_sha256"]
            and stats["arm_workload_batches"] == 2577 and stats["arm_frames"] == stats["uart_replies"] == 2585
            and stats["arm_commits"] == 4665 and stats["arm_segments"] == 23707
            and stats["uart_received"] == common["mcu_bytes"]["received"] == 491092
            and stats["uart_wraps"] == common["mcu_bytes"]["wraps"] == 239
            and stats["arm_read_bytes"] == 84879172 and stats["arm_write_bytes"] == 1468416,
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
                row["load_sizes"] == common["loads"][i] and row["commits"] == commits and
                row["segments"] == n and row["read_bytes"] == read and row["write_bytes"] == write,
                f"incorrect node {i} counts")
        require(calls == dict(HAL_UART_Receive_DMA=1, HAL_UART_Transmit_DMA=m+2, board_send=m+2,
                              HAL_MDMA_Start_IT=n, HAL_MDMA_IRQHandler=n, HAL_OSPI_IRQHandler=n,
                              HAL_OSPI_Command=n, HAL_OSPI_Receive_DMA=state[3], HAL_OSPI_Transmit_DMA=state[4],
                              fw_kernel=math, fw_ospi_bind=1, lab_decide=5*commits), "wrong HAL calls")
    return raw, depths


def collect(args, work, stages):
    stages.append("verify_linux_sources")
    vendor = legacy.compare_boards(args.st_root, args.suite, work, legacy.PARAMETERS)
    sdk = port.library(work)
    peer = work/"peer"
    peer.mkdir()
    port.add_cluster(peer, None)
    rx = args.rx
    source, = [row for row in vendor["projects"] if row["rx"] == rx]
    stages.append("reset_objects")
    raw = hand.read_file(args.suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
    require(segment.digest(raw) == source["report_sha256"], "source report changed")
    pads = {k: v["af"] for k, v in segment.assets.read_json(raw)["pins"].items()}
    base, baseline = reset.link(work, rx, pads, peer)
    old, prior = hand.relink(work, rx, base, baseline, [])
    stages.append("packed_main_and_fault")
    with TemporaryDirectory(dir=work) as private:
        cfg, image, audit, files, result = execute(work, rx, old, prior, Path(private),
                                                    args.wheel, args.packed_feedback, args.manifest)
    stages.append("compare_readback")
    data, depths = workload(result, rx, image, audit)
    require(hand.read_file(args.reference, len(data)) == data, "different unmodified decoder readback")
    stages.append("check_source_destination")
    coverage = check_loads(args.manifest, result, IMAGE_HASH)
    patch = audit["insertion"]
    require(patch["original_object_sha256"] == prior["objects"]["main.c.obj"], "wrong original object")
    objects = {**prior["objects"], "main.c.obj": patch["modified_object_sha256"],
               "auto.o": patch["service_object_sha256"]}
    sources = [Path(__file__).resolve(), HERE/"packed19_entry.py", HERE/"packed19_audit.py",
               HERE/"test_auto19.py", layout.SERVICE, HERE/"auto19_link.py", layout.xe.SCRIPT,
               HERE/"auto19_model.py", HERE/"limit19_model.py", HERE/"limit19_layout.py", HERE/"test_limit19.py",
               HERE/"test_vector_feedback.py", HERE/"test_handoff19.py", HERE/"test_reset19.py",
               HERE/"test_linear19.py", HERE/"test_hal19.py", HERE/"resume_hal19.py", HERE/"feedback_port.py",
               HERE.parent/"test_boot.py", HERE.parent/"test_m7.py", HERE/"test_ospi.py", reset.SCRIPT,
               hand.WRAPPER, HERE.parent/"replay.c", HERE.parent/"mock_windows.h", *legacy.SOURCES]
    bindings = dict(SCOPE, rx=rx, engine_sha256=cfg["engine_sha256"], engine_build=ENGINE_HASHES[cfg["engine_sha256"]],
                    image_sha256=cfg["image_sha256"], elf_sha256=image["sha256"], checkpoints_sha256=segment.digest(data))
    report = dict(bindings, linux=vendor, sdk_sha256=sdk["archive_sha256"], wheel_sha256=hand.DIGEST,
                  compiler=port.run(work, "arm-none-eabi-gcc", "--version").splitlines()[0],
                  linker=port.run(work, "arm-none-eabi-ld", "--version").splitlines()[0],
                  original_objects=prior["objects"], linked_objects=objects, prior_elf_sha256=prior["elf_sha256"],
                  sequence=image["sequence"], wrapper_object_sha256=prior["wrapper_object_sha256"],
                  sections=image["sections"], entry=image["entry"], vectors=image["vectors"],
                  audit=audit, files=files, result=result, coverage=coverage,
                  load_fields=["node", "seq", "window", "generation", "opcode", "ddr", "logical", "axi", "bytes", "sha256"],
                  sources={p.relative_to(ROOT).as_posix(): segment.locked.file_hash(p) for p in sources})
    evidence = segment.encoded(report)
    record, stats = result["arm"]["common"], result["arm"]["observations"]
    summary = dict(bindings, ok=True, evidence_sha256=segment.digest(evidence), step=record["step"],
                   work_requests_sha256=WORK[0], work_replies_sha256=WORK[1], short_last_retry=True,
                   work_batches=record["workload_batches"], mcu_batches=stats["arm_workload_batches"],
                   uart_counts=record["mcu_bytes"], commits=stats["dma_commits"], segments=stats["dma_segments"],
                   read_bytes=stats["load_bytes"], write_bytes=stats["store_bytes"], deepest_stores=depths,
                   coverage={k: v for k, v in coverage.items() if k != "ranges"}, matrices=len(coverage["ranges"]))
    return {"summary.json": segment.encoded(summary), "evidence.json": evidence, "checkpoints.bin": data}




def main(stages):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--st-root", required=True, type=Path)
    parser.add_argument("--suite", required=True, type=Path)
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--packed-feedback", type=Path, required=True, help="trusted 97d53fd experiment ELF")
    parser.add_argument("--manifest", type=Path, required=True, help="canonical W4A8")
    parser.add_argument("--rx", type=int, choices=(0, 2), required=True)
    parser.add_argument("--reference", type=Path, required=True, help="original first-position checkpoints.bin")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, help="new report directory")
    output.add_argument("--verify", type=Path, help="recompute all three files")
    args = parser.parse_args()
    require(args.packed_feedback.name == ENGINE and
            segment.digest(hand.read_file(args.packed_feedback, 4 << 20)) in ENGINE_HASHES,
            "expected the opt-in release ELF")
    require(segment.digest(hand.read_file(args.reference, 588288)) == vf.FIRST, "wrong first-position reference")
    args.st_root = args.st_root.resolve(strict=True)
    args.suite = hand.direct_folder(args.suite)
    require(args.suite.is_dir() and args.wheel.name == hand.WHEEL and
            segment.digest(hand.read_file(args.wheel, 16 << 20)) == hand.DIGEST, "missing suite or wrong wheel")
    if args.output:
        args.output = hand.direct_folder(args.output)
        protected = [args.st_root, args.suite, args.manifest.resolve(strict=True).parent]
        require(not args.output.exists() and not any(args.output.is_relative_to(p) for p in protected),
                "expected new report directory")
    if args.verify:
        args.verify = hand.direct_folder(args.verify)
        require({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json", "checkpoints.bin"},
                "unexpected report files")
    with TemporaryDirectory(prefix="cpu-packed-") as tmp:
        files = collect(args, Path(tmp), stages)
    if args.verify:
        stages.append("rebuild")
        for name, raw in files.items():
            require(hand.read_file(args.verify/name, 4 << 20) == raw, "rebuild differs at " + name)
    if args.output:
        stages.append("publish")
        with hand.publish(args.output) as out:
            for name, raw in files.items():
                (out/name).write_bytes(raw)
    print(files["summary.json"].decode(), end="")


if __name__ == "__main__":
    stages = ["inputs"]
    try:
        main(stages)
    except (hand.Invalid, OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(hand.encode(dict(SCOPE, ok=False, stages=stages, failure=stages[-1], error=str(exc)[:1024])),
              file=sys.stderr, end="")
        sys.exit(2)
