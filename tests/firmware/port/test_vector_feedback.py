"""Trusted Linux builds only. Four independent M7 CPU fixtures, no physical grant or deployable image."""
import argparse
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
import resume_hal19 as segment
import test_handoff19 as hand
import check_feedback as check
from tiny import Decoder, compare

reset, legacy, port = hand.reset, hand.legacy, hand.port
h, locked, require = segment.h, segment.locked, segment.require
FIXTURES = ("port.elf", "port.json", "peer.so", "fw_replay.py", "arm_cluster.py", "model.py",
            "linear19_model.py", "hal_model.py", "h723_clock.py", "hal19_model.py", "reset19_board.py")


SCOPE = dict(reset.SCOPE, kind="siant-vector-feedback19", nodes=4, node_identity="test_only_wrap_fw_ospi_bind",
             norm_policy="stream", control_peer="host_c", ddr="host_c", grant="model_hook_after_16_startup_frames",
             ospi_mdma_callbacks="foreground", controller="OCTOSPI1", mdma_channel=0, wire_address_bits=24,
             **legacy.PARAMETERS)
# cba79d8 private CPU re-links. Only the vector table falls inside real H723ZE Flash.
IMAGES = {0: "d2eca1eadfb7fd6c8767552ece06f4b16f8f3984237a3e5cd688d4cd398678b8",
         2: "416d615e5ffb51bd6db4cb212dfac8198b819e195a20c8ac0abd2057be6d853f"}
# Host-only anchors. Neither archived bytes nor these digests are mounted in the namespace.
# runs/b5ea543/feedback/tiny-dense-w4a8-paired.json host, serialized by segment.encoded
TINY_HOST = "e07cc696638d414cfcb22ba90faa74d8ed080a3d151ec9005391459ec7c5f261"
# runs/accept-0aaad35-20261227/review/streams/canonical-w4a8/reference.bin[:588288]
FIRST = "c3b1863def65ebc67567f4c50d19c22a7b2bd9d8b1797f0ed165f4354ef3e84c"


def stage(boot, source, rx, wheel, engine, planner, manifest):
    src = boot/"fixtures"
    src.mkdir(parents=True)
    h.fb.extract(wheel, boot/"package")
    shutil.copyfile(HERE.parent/"m7/boot_model.py", boot/"boot_model.py")
    shutil.copyfile(HERE/"vector_feedback_model.py", boot/"entry.py")
    for name in FIXTURES:
        shutil.copyfile(source/name, src/name)
    for name in ("handoff19_model.py", "feedback_hal19_entry.py", "native_uart.py"):
        shutil.copyfile(HERE/name, src/name)
    shutil.copyfile(h.fb.CONTROLLER, src/"firmware_feedback.py")
    if engine is not None:
        h.fb._stage_engine(engine, src)
        cfg = dict(model="tiny-dense", precision="w4a8", schedule="paired", prompt_ids=[2, 5, 7],
                   max_new_tokens=3, eos_id=None, image_sha256=None)
    else:
        image = locked.PINS[(locked.CANON, "w4a8")]
        require(segment.assets.load_manifest(manifest, verify_image=False)["converter"] == locked.CANON,
                "expected canonical weights")
        cfg = dict(model="smollm2", precision="w4a8", schedule="paired", past=0, count=1, input_id=504,
                   mode="hal", rx=rx, image_sha256=image, sha256={n: segment.digest(b"") for n in segment.PREFIX})
        segment.binary(planner, src/segment.PLANNER, True)
        h.fb._stage_image(manifest, cfg, src)
        for name in segment.PREFIX:
            (src/name).write_bytes(b"")
        for origin in (HERE/"resume_wire.py", HERE/"resume_entry.py",
                       ROOT/"tests/integration/firmware_512.py", ROOT/"tools/models/siant_image.py"):
            shutil.copyfile(origin, src/origin.name)
        shutil.copyfile(h.fb.CONTROLLER, src/"legacy_feedback.py")
    (src/"config.json").write_bytes(segment.encoded(cfg))
    return src, cfg

def tiny_check(raw, cfg, result):
    """Recompute all five positions without caching or reading IDs from either endpoint."""
    check.verify_chain(cfg, result)
    cpu = Decoder(cfg["model"], cfg["precision"])
    ids, actual, expected, top = cfg["prompt_ids"].copy(), [], [], []
    for pos in range(5):
        state = cpu.last(ids[:pos+1])
        best = state["logits"].index(max(state["logits"]))
        if 2 <= pos < 4:
            ids.append(best)
        top.append(best)
        expected.append(state)
        actual.append(check.tiny_state(raw[pos*1792:(pos+1)*1792], pos, ids[pos]))
    values = compare(actual, expected)
    require(values["numeric_valid"] and values["elements"] == 2240 and ids == result["input_ids"]
            and top == [s["top1"] for s in result["steps"]], "cache-free CPU mismatch")
    return dict(cache_free=True, predictions=top, archived_host_sha256=TINY_HOST, **values)


def negative_check(negatives):
    require(set(negatives) == {"denied", "stale", "short"}, "missing negative")
    first = hand.frame(0, 1, 1, [hand.instruction(0x10, hand.X, 0, 1, 32),
                                hand.instruction(0x10, hand.X+2080, 4, 1, 4)])
    for tag, code, detail in (("denied", 14, 3), ("stale", 11, 0), ("short", 14, 4)):
        row = negatives[tag]
        error = hand.frame(0, 1, 1, [struct.pack("<HH7I", code, 0, 0, detail, 0, 0, 0, 0, 0)], 255)
        short = int(tag == "short")
        require(row["request"] == first.hex() and row["reply"] == error.hex() and row["retry_identical"] and
                row["grant"] is (tag != "denied") and row["ospi_commands"] == short and
                row["peer"] == dict(prefetch_bytes=36, store_bytes=0, load_bytes=31*short,
                                    flush_bytes=0, dma_commits=0, dma_segments=short),
                "wrong denial or transfer outcome " + tag)


def check_node(node, item, image, rx):
    boot, calls = item["boot"], item["calls"]
    vectors, sections = image["vectors"], image["sections"]
    require(item["node_id"] == boot["node"] == item["diagnostic"][1] == node and boot["unset_rejected"]
            and boot["reason"] == "power_on" and boot["pc"] == vectors["1"] == image["entry"]
            and boot["msp"] == vectors["0"] and boot["idle_pc"] == image["success"]
            and 4*boot["copy_words"] == sections[".data"]["bytes"]
            and 4*boot["zero_words"] == sections[".bss"]["bytes"], "wrong cold entry")
    replies, wraps = item["uart_replies"], item["uart_wraps"]
    require(item["uart_rx_stream"] == rx and item["uart_received"]//2048 == wraps > 0
            and item["irq_calls"] == {"15": 1, str(27+rx): wraps, "28": replies, "55": replies}
            and item["interrupts"] == {k: vectors[k] for k in item["irq_calls"]}
            and item["enabled"] == boot["enabled"] == sorted((11+rx, 12, 39)), "wrong UART IRQ counts")
    ops = {int(k): v for k, v in item["operations"].items()}
    kernels = sum(v for k, v in ops.items() if k >= 0x20)
    n, commits = item["segments"], item["commits"]
    state, bound = item["hal_state"], item["bound"]
    require(state[11] == sum(ops.values())-2 and ops[2] == ops[3] == 1 and
            commits == sum(ops.get(k, 0) for k in (16, 17, 20, 21)) and n >= commits > 0 and kernels > 0 and
            all(bound[k] == v for k, v in legacy.PARAMETERS.items()) and
            bound["read_address_bits"] == bound["write_address_bits"] == 24 and
            bound["window_base"] == [i*65536 for i in range(8)], "logical workload or aperture mismatch")
    require(calls == dict(HAL_UART_Receive_DMA=1, HAL_UART_Transmit_DMA=replies, board_send=replies,
                          HAL_MDMA_Start_IT=n, HAL_MDMA_IRQHandler=n, HAL_OSPI_IRQHandler=n,
                          HAL_OSPI_Command=n, HAL_OSPI_Receive_DMA=state[3], HAL_OSPI_Transmit_DMA=state[4],
                          fw_kernel=kernels, fw_ospi_bind=1, lab_decide=5*commits), "unexpected code path")
    return kernels


def validate(cfg, rx, image, result):
    tiny = cfg["model"] == "tiny-dense"
    arm, host = result["arm"], result["c"]
    raw = bytes.fromhex(arm.pop("raw"))
    require(raw.hex() == host.pop("raw") and segment.digest(raw) == arm["checkpoints_sha256"],
            "M7 and C raw DDR readback differ")
    segment.finite(raw)
    if tiny:
        require(len(raw) == 8960 and segment.digest(segment.encoded(host)) == TINY_HOST, "Tiny baseline mismatch")
        negative_check(result["negatives"])
        reference = tiny_check(raw, cfg, arm)
        stats, ref_stats, vocab = arm, host, 64
    else:
        require(len(raw) == locked.READ_BYTES and segment.digest(raw) == FIRST and not result["negatives"]
                and arm["input_ids"] == [504] and arm["generated_ids"] == [] and len(arm["steps"]) == 1
                and arm["steps"][0]["checkpoints"] == 333 and arm["traffic"]["restore"]["frames"] == 0
                and arm["initial_kv_sha256"] == cfg["sha256"], "wrong empty-prefix readback")
        reference = dict(archived_first_position_sha256=FIRST, prefill_only=True)
        stats, ref_stats, vocab = arm["observations"], host["observations"], locked.VOCAB
    for a, b in ((arm, host), (stats, ref_stats)):
        for k in b:
            if k != "observations":
                require(segment.encoded(a[k]) == segment.encoded(b[k]), "M7/C mismatch " + k)
    offset = 0
    for step in arm["steps"]:
        block = raw[offset:offset+step["bytes"]]
        offset += len(block)
        sample = check.live.sample(block[-4*vocab:], vocab)
        require(segment.digest(block) == step["sha256"] and all(step[k] == v for k, v in sample.items()),
                "checkpoint order or greedy choice mismatch")
    hal = stats["hal19"]
    require(offset == len(raw) and stats["cpu_model"] == 10 and stats["uart_rx_stream"] == rx
            and stats["uart_resource_sha256"] == image["uart_sha256"] and stats["console"] == "hal_usart3"
            and hal["elf_sha256"] == image["elf_sha256"] == IMAGES[rx] and hal["startup"] is True
            and hal["entry"] == "vector" and hal["physical_protocol"] is None and
            hal["external_access"] is hal["deployable"] is hal["hardware_verified"] is False,
            "wrong CPU, service or authority")
    nodes = hal["nodes"]
    require(len(nodes) == 4 and sum(n["uart_replies"] for n in nodes) == stats["arm_frames"] and
            sum(n["uart_received"] for n in nodes) == stats["uart_received"] and
            stats["arm_segments"] == stats["dma_segments"] and stats["arm_commits"] == stats["dma_commits"] and
            stats["arm_probes"] == 3*stats["dma_commits"] and stats["load_bytes"] == stats["prefetch_bytes"]
            and stats["store_bytes"] == stats["flush_bytes"], "bus accounting mismatch")
    kernels = [check_node(i, n, image, rx) for i, n in enumerate(nodes)]
    brief = dict(rx=rx, input_ids=arm["input_ids"], generated_ids=arm["generated_ids"], elf_sha256=IMAGES[rx],
                 top1=[s["top1"] for s in arm["steps"]], kernels=kernels, mcu_frames=stats["arm_frames"],
                 commits=stats["dma_commits"], segments=stats["dma_segments"], load_bytes=stats["load_bytes"],
                 store_bytes=stats["store_bytes"], negatives=sorted(result["negatives"]),
                 readbacks=sum(s["checkpoints"] for s in arm["steps"]), transport_sha256=stats["transport_sha256"])
    return raw, reference, brief


def common(result):
    # Compare all non-route-specific data. The omitted route fields were
    # checked against the two ELFs and the per-MCU counters above.
    copy = json.loads(segment.encoded(result))
    arm = copy["arm"]
    del arm["uart_rx_stream"], arm["uart_resource_sha256"], arm["hal19"]["elf_sha256"]
    for item in arm["hal19"]["nodes"]:
        del item["uart_rx_stream"], item["enabled"], item["interrupts"], item["irq_calls"], item["boot"]["enabled"]
    return segment.encoded(copy)


def collect(args, work, stages):
    stages.append("rebuild_linux_sources")
    vendor = legacy.compare_boards(args.st_root, args.suite, work, legacy.PARAMETERS)
    stages.append("build_firmware_and_c_peer")
    sdk = port.library(work)
    peer = work/"peer"
    peer.mkdir()
    port.add_cluster(peer, None)
    routes, summaries, readback = [], [], None
    for source in vendor["projects"]:
        rx = source["rx"]
        if args.rx is not None and rx != args.rx:
            continue
        stages.append(f"link_rx{rx}")
        raw = hand.read_file(args.suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
        require(segment.digest(raw) == source["report_sha256"], "source report changed")
        pads = {k: v["af"] for k, v in json.loads(raw)["pins"].items()}
        base, baseline = reset.link(work, rx, pads, peer)
        out, image = hand.relink(work, rx, base, baseline, [])
        require(image["elf_sha256"] == IMAGES[rx], "unexpected reset CPU ELF")
        stages.append(f"isolated_rx{rx}")
        with TemporaryDirectory(dir=work) as tmp:
            boot = Path(tmp)
            src, cfg = stage(boot, out, rx, args.wheel, args.engine, args.planner, args.manifest)
            files = segment.frozen(boot)
            require(files["fixtures/port.elf"] == IMAGES[rx] and
                    files["fixtures/port.json"] == image["fixture_manifest_sha256"] and
                    files["fixtures/peer.so"] == locked.file_hash(peer/"peer.so"), "staged inputs changed")
            result = segment.isolate(src, boot, dict(mode="hal", count=1))
            require(segment.frozen(boot) == files, "runtime files changed")
        stages.append(f"check_rx{rx}")
        data, reference, brief = validate(cfg, rx, image, result)
        if readback is not None:
            require(readback == data and common(routes[0]["result"]) == common(result),
                    "RX0 and RX2 disagree")
        readback = data
        summaries.append(brief)
        routes.append(dict(rx=rx, image=image, files=files, inputs=cfg, reference=reference, result=result))
    require([r["rx"] for r in routes] == ([0, 2] if args.engine else [args.rx]), "missing route")
    stages.append("record_provenance")
    tools = (Path(__file__).resolve(), HERE/"test_handoff19.py", HERE/"test_reset19.py", HERE/"test_hal19.py",
             HERE/"test_linear19.py", HERE/"resume_hal19.py", HERE/"feedback_port.py", HERE/"test_ospi.py",
             HERE.parent/"test_compute.py", HERE.parent/"test_boot.py", HERE.parent/"replay.c", HERE.parent/"mock_windows.h",
             reset.SCRIPT, hand.WRAPPER, ROOT/"tools/reference/tiny.py", ROOT/"tests/integration/check_feedback.py")
    source_hashes = {p.relative_to(ROOT).as_posix(): locked.file_hash(p) for p in (*tools, *legacy.SOURCES)}
    report = dict(SCOPE, linux=vendor, routes=routes, sources=source_hashes, sdk_sha256=sdk["archive_sha256"],
                  wheel_sha256=hand.DIGEST, compiler=port.run(work, "arm-none-eabi-gcc", "--version").splitlines()[0])
    evidence = segment.encoded(report)
    summary = dict(SCOPE, ok=True, model=cfg["model"], precision=cfg["precision"], schedule=cfg["schedule"],
                   image_sha256=cfg["image_sha256"], evidence_sha256=segment.digest(evidence),
                   checkpoints_sha256=segment.digest(readback), bytes=len(readback), routes=summaries)
    return {"evidence.json": evidence, "summary.json": segment.encoded(summary), "checkpoints.bin": readback}


def main(stages):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--st-root", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--suite", type=Path, required=True, help="read-only Linux H723ZE suite")
    profile = parser.add_mutually_exclusive_group(required=True)
    profile.add_argument("--engine", type=Path, help="trusted siant-feedback-engine for Tiny Dense on both RXs")
    profile.add_argument("--planner", type=Path, help="trusted siant-fw-resume-plan for SmolLM2 position 0")
    parser.add_argument("--manifest", type=Path, help="canonical W4A8 SmolLM2 manifest")
    parser.add_argument("--rx", type=int, choices=(0, 2), help="SmolLM2 only")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="write to a new directory")
    mode.add_argument("--verify", type=Path, help="rebuild and compare an existing report")
    args = parser.parse_args()
    require((args.engine and args.rx is args.manifest is None) or
            (args.planner and args.rx is not None and args.manifest is not None), "wrong profile arguments")
    args.st_root = args.st_root.resolve(strict=True)
    args.suite = hand.direct_folder(args.suite)
    require(args.suite.is_dir(), "missing Linux suite")
    require(args.wheel.name == hand.WHEEL and segment.digest(hand.read_file(args.wheel, 16 << 20)) == hand.DIGEST,
            "unrecognized wheel")
    if args.output:
        args.output = hand.direct_folder(args.output)
        require(not args.output.exists() and not args.output.is_relative_to(args.st_root)
                and not args.output.is_relative_to(args.suite) and (args.manifest is None or not
                args.output.is_relative_to(args.manifest.resolve(strict=True).parent)), "expected a new result directory")
    if args.verify:
        args.verify = hand.direct_folder(args.verify)
        require({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json", "checkpoints.bin"},
                "report file set")
    with TemporaryDirectory(prefix="vector-feedback19-") as tmp:
        files = collect(args, Path(tmp), stages)
    if args.verify:
        stages.append("verify_report")
        for name, raw in files.items():
            require(hand.read_file(args.verify/name, 2 << 20) == raw, "fresh reconstruction differs at " + name)
    if args.output:
        stages.append("publish")
        with hand.publish(args.output) as out:
            for name, raw in files.items():
                (out/name).write_bytes(raw)
    print(files["summary.json"].decode(), end="")


if __name__ == "__main__":
    history = ["inputs"]
    try:
        main(history)
    except (hand.Invalid, OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(hand.encode(dict(SCOPE, ok=False, stages=history, failure=history[-1], error=str(exc)[:1024])),
              file=sys.stderr, end="")
        sys.exit(2)
