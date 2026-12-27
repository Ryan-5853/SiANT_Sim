"""Strict xE reset-to-service test. Isolated Linux CPU only. No deployable output."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import auto19_link as layout
from test_limit19 import check_memory
import test_vector_feedback as vf
from test_vector_feedback import ROOT, hand, legacy, port, require, reset, segment

SCOPE = dict(vf.SCOPE, kind="siant-auto19-cpu", code_base=layout.xe.CODE,
             memory="h723ze_512k", stack_worst_case=None, irq_stacking=False,
             handoff="generated_main_call", node_identity="simulated_roster", original_main=False,
             fixture_input="synthetic_five_u32_before_fixture_start", program_counter_handoff=False)
IMAGES = {0: "5f3a2fbe7f9d03bcf0ce393d9b365f65efddfce49d9bf11d8b1ec4016670c8e4",
          2: "49bea7f91ff6255d1db8965e97429b3472f2f950b576913d9977edaa62868a2f"}
# Host-only readback and common execution digests from 6aa8be4.
REFERENCES = {
    "tiny-dense": ("f2edec30a325ba8e3853c3ebc4557bc47d8a8fba2845d842dc0ef9f353c22720",
                   "65b7b9a68c4d5f8ffcdcb7f77e07133bb496351ca670416dc059e567113bf861"),
    "smollm2": (vf.FIRST, "796b0788d513659a4ca8ceb22b507436ba8079022a3ac08ce1da8c02d8f9b381")}


def execute(work, rx, old, prior, directory, wheel, engine, planner, manifest):
    require(prior["elf_sha256"] == vf.IMAGES[rx], "historical startup fixture changed")
    image, audit, elf = layout.build(work, rx, old, prior, directory)
    require(image["sha256"] == IMAGES[rx], "unexpected test image")
    source = directory/"inputs"
    source.mkdir()
    for name in vf.FIXTURES:
        if name not in ("port.json", "port.elf"):
            shutil.copyfile(old/name, source/name)
    shutil.copyfile(elf, source/"port.elf")
    (source/"port.json").write_bytes(segment.encoded(image))
    boot = directory/"scope"
    src, cfg = vf.stage(boot, source, rx, wheel, engine, planner, manifest)
    (boot/"entry.py").rename(src/"vector_feedback_model.py")
    shutil.copyfile(HERE/"limit19_model.py", src/"limit19_model.py")
    shutil.copyfile(HERE/"auto19_model.py", boot/"entry.py")
    shutil.copyfile(HERE.parent/"m7/stack_model.py", src/"stack_model.py")
    files = segment.frozen(boot)
    require(files["fixtures/port.elf"] == image["sha256"] and
            files["fixtures/peer.so"] == segment.locked.file_hash(work/"peer/peer.so"), "staging mismatch")
    result = segment.isolate(src, boot, dict(mode="hal", count=1))
    require(files == segment.frozen(boot), "isolated inputs changed")
    return cfg, image, audit, files, result


def common(result):
    """Hash the unchanged execution and readback evidence from 6aa8be4.
    Recheck the new startup, memory, IRQ routing and image identities separately.
    """
    data = deepcopy(result)
    data.pop("identity_checks")
    stats = data["arm"].get("observations", data["arm"])
    hal = stats["hal19"]
    del hal["elf_sha256"], hal["handoff"], hal["node_id_source"]
    del stats["uart_rx_stream"], stats["uart_resource_sha256"]
    for node in hal["nodes"]:
        del node["uart_rx_stream"], node["enabled"], node["irq_calls"], node["interrupts"]
        del node["memory"], node["boot"]
    return segment.digest(segment.encoded(data))


def check_boot(boot, image, rx, roster, status):
    seq, sym = image["sequence"], image["symbols"]
    sections, vectors = image["sections"], image["vectors"]
    valid = status == 8
    expected = ["fixture_start"]
    if valid:
        expected += ["hal_prepare", "__wrap_fw_ospi_bind", "hal_prepare",
                     "__wrap_fw_ospi_bind", "fw_ospi_bind", "hal_service"]
    require(boot["reason"] == "power_on" and boot["pc"] == vectors["1"] == image["entry"] and
            boot["msp"] == vectors["0"] and boot["vtor"] == layout.xe.BASE and
            boot["enabled"] == sorted((11+rx, 12, 39)) and boot["starts"] == 1 and
            4*boot["copy_words"] == sections[".data"]["bytes"] and
            4*boot["zero_words"] == sections[".bss"]["bytes"], "wrong cold entry")
    calls = boot["calls"]
    require(boot["activation_pc"] == seq["gate"] and boot["main_lr"] == seq["reset_call"]+5 and
            calls[0]["lr"] == seq["gate_call"]+5 == seq["idle"]+1 and
            [row["lr"]-5 for row in calls] == seq["bl_sites"][:len(expected)] and
            [(row["function"], row["pc"]) for row in calls] == [(f, sym[f] & ~1) for f in expected] and
            all(layout.xe.STACK <= row["sp"] <= layout.xe.TOP and row["sp"] % 8 == 0 for row in calls) and
            boot["input_words"] == roster and boot["outcome"] == status and
            boot["stopped_at"] == (sym["board_receive"] & ~1 if valid else seq["idle"]), "bad guest flow")
    writes = boot["stores"]
    if valid:
        request, bound = writes
        require((request["name"], request["value"], request["calls"]) == ("requested_node", roster[0], 3)
                and (bound["name"], bound["value"], bound["calls"]) == ("bound_node", roster[0], 6)
                and calls[1]["lr"] <= request["pc"] < calls[3]["lr"]-5
                and calls[5]["lr"] <= bound["pc"] < seq["gate"], "wrong instruction stored the identity")
    else:
        require(not writes, "wrong identity assigned")


def check_identities(cases, image, audit, rx):
    expected = {"missing": (None, 1), "bad_slot": ([4, 0, 1, 2, 3], 2),
                "bad_id": ([0, 0, 1, 2, 4], 3), "duplicate": ([0, 0, 1, 2, 2], 4),
                "wrong_slot": ([0, 1, 0, 2, 3], 5)}
    require(cases.keys() == expected.keys(), "missing identity cases")
    for name, (roster, status) in expected.items():
        row = cases[name]
        require(row["expected"] == row["observed"] == status and row["io"] == row["irq"] == {}
                and row["memory"]["flash_sha256"] == audit["flash"]["mapping_sha256"],
                "identity rejection failed " + name)
        check_boot(row["boot"], image, rx, roster, status)
        check_memory(row["memory"], 0, audit, True)


def check_node(node, item, image, rx):
    boot = item["boot"]
    check_boot(boot, image, rx, [node, 0, 1, 2, 3], 8)
    require(item["node_id"] == boot["node"] == item["diagnostic"][1] == node and boot["unset_rejected"]
            and item["init"] == boot["init"] and boot["rx_ndtr"] == 2048 and not boot["tx_ndtr"]
            and not any(boot["counters"].values()), "wrong console identity or cold DMA state")
    replies, wraps = item["uart_replies"], item["uart_wraps"]
    require(item["uart_rx_stream"] == rx and item["uart_received"]//2048 == wraps > 0
            and item["irq_calls"] == {"15": 1, str(27+rx): wraps, "28": replies, "55": replies}
            and item["interrupts"] == {k: image["vectors"][k] for k in item["irq_calls"]}
            and item["enabled"] == boot["enabled"], "wrong UART IRQ routing")
    count = sum(n for op, n in item["operations"].items() if int(op) >= 0x20)
    require(item["calls"]["fw_kernel"] == count > 0, "no genuine kernel activity")
    return count


def check(cfg, rx, image, audit, result):
    raw_hash, prior_behavior = REFERENCES[cfg["model"]]
    arm, host = result["arm"], result["c"]
    raw = bytes.fromhex(arm.pop("raw"))
    require(raw.hex() == host.pop("raw") and segment.digest(raw) == raw_hash == arm["checkpoints_sha256"],
            "M7, C or historical readback differs")
    require(common(result) == prior_behavior, "different decoder or transport result")
    tiny = cfg["model"] == "tiny-dense"
    if tiny:
        check_identities(result["identity_checks"], image, audit, rx)
        vf.negative_check(result["negatives"])
        comparison = vf.tiny_check(raw, cfg, arm)
    else:
        require(result["negatives"] == result["identity_checks"] == {}, "unexpected test mode")
        require(arm["input_ids"] == [504] and arm["generated_ids"] == [], "wrong prefill")
        comparison = dict(prefill_only=True)
    stats = arm.get("observations", arm)
    hal = stats["hal19"]
    require(stats["uart_resource_sha256"] == image["uart"]["resource_sha256"] and
            stats["uart_rx_stream"] == rx and hal["elf_sha256"] == image["sha256"] == IMAGES[rx] and
            hal["startup"] and len(hal["nodes"]) == 4 and hal["handoff"] == SCOPE["handoff"] and
            hal["node_id_source"] == SCOPE["node_identity"], "wrong startup or image")
    depths, kernels = [], []
    for i, node in enumerate(hal["nodes"]):
        kernels.append(check_node(i, node, image, rx))
        depths.append(check_memory(node["memory"], i, audit, tiny))
        require(node["memory"]["flash_sha256"] == audit["flash"]["mapping_sha256"],
                "loaded Flash differs from ELF")
    brief = dict(rx=rx, elf_sha256=image["sha256"], vectors_sha256=audit["vectors_sha256"],
                 flash=audit["flash"], regions=audit["regions"], deepest_stores=depths, kernels=kernels,
                 common_reference_sha256=prior_behavior, insertion_offset=audit["insertion"]["offset"],
                 identity_cases=len(result["identity_checks"]), transfer_cases=len(result["negatives"]),
                 rejected_changes=len(audit["insertion"]["rejected_changes"]), rejected_layout=len(audit["rejected"]),
                 commits=stats["dma_commits"], segments=stats["dma_segments"], mcu_frames=stats["arm_frames"],
                 generated_ids=arm["generated_ids"], top1=[step["top1"] for step in arm["steps"]])
    return raw, comparison, brief


def collect(args, work, stages):
    stages.append("verify_linux_sources")
    vendor = legacy.compare_boards(args.st_root, args.suite, work, legacy.PARAMETERS)
    sdk = port.library(work)
    peer = work/"peer"
    peer.mkdir()
    port.add_cluster(peer, None)
    routes, summary, previous = [], [], None
    for source in vendor["projects"]:
        rx = source["rx"]
        if args.rx is not None and rx != args.rx:
            continue
        stages.append(f"rebuild_prior_rx{rx}")
        raw = hand.read_file(args.suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
        require(segment.digest(raw) == source["report_sha256"], "source report changed")
        pads = {k: v["af"] for k, v in json.loads(raw)["pins"].items()}
        base, baseline = reset.link(work, rx, pads, peer)
        old, prior = hand.relink(work, rx, base, baseline, [])
        stages.append(f"main_call_and_cpu_rx{rx}")
        with TemporaryDirectory(dir=work) as private:
            cfg, image, audit, files, result = execute(work, rx, old, prior, Path(private),
                                                        args.wheel, args.engine, args.planner, args.manifest)
        stages.append(f"readback_rx{rx}")
        data, comparison, brief = check(cfg, rx, image, audit, result)
        if previous is not None:
            require(previous == data, "RX0 and RX2 raw bytes differ")
        if args.reference is not None:
            require(hand.read_file(args.reference, len(data)) == data, "different original readback")
        previous = data
        summary.append(brief)
        patch = audit["insertion"]
        require(patch["original_object_sha256"] == prior["objects"]["main.c.obj"], "wrong original object")
        objects = {**prior["objects"], "main.c.obj": patch["modified_object_sha256"],
                   "auto.o": patch["service_object_sha256"]}
        routes.append(dict(rx=rx, inputs=cfg, original_objects=prior["objects"], linked_objects=objects,
                           prior_elf_sha256=prior["elf_sha256"], sequence=image["sequence"],
                           wrapper_object_sha256=prior["wrapper_object_sha256"], elf_sha256=image["sha256"],
                           sections=image["sections"], entry=image["entry"], vectors=image["vectors"],
                           success=image["success"], audit=audit, files=files, result=result, reference=comparison))
    require([row["rx"] for row in routes] == ([0, 2] if args.engine else [args.rx]), "missing route")
    sources = [Path(__file__).resolve(), layout.SERVICE, HERE/"auto19_link.py", layout.xe.SCRIPT,
               HERE/"auto19_model.py", HERE/"limit19_model.py", HERE/"limit19_layout.py", HERE/"test_limit19.py",
               HERE/"test_vector_feedback.py", HERE/"test_handoff19.py", HERE/"test_reset19.py",
               HERE/"test_linear19.py", HERE/"test_hal19.py", HERE/"resume_hal19.py", HERE/"feedback_port.py",
               ROOT/"tools/reference/tiny.py", ROOT/"tests/integration/check_feedback.py",
               HERE.parent/"test_boot.py", HERE.parent/"test_m7.py", HERE/"test_ospi.py", reset.SCRIPT,
               hand.WRAPPER, HERE.parent/"replay.c", HERE.parent/"mock_windows.h", *legacy.SOURCES]
    report = dict(SCOPE, routes=routes, linux=vendor, sdk_sha256=sdk["archive_sha256"], wheel_sha256=hand.DIGEST,
                  compiler=port.run(work, "arm-none-eabi-gcc", "--version").splitlines()[0],
                  linker=port.run(work, "arm-none-eabi-ld", "--version").splitlines()[0],
                  original_file_compared=args.reference is not None,
                  sources={p.relative_to(ROOT).as_posix(): segment.locked.file_hash(p) for p in sources})
    evidence = segment.encoded(report)
    result = dict(SCOPE, ok=True, model=cfg["model"], precision=cfg["precision"], schedule=cfg["schedule"],
                  image_sha256=cfg["image_sha256"], evidence_sha256=segment.digest(evidence),
                  checkpoints_sha256=segment.digest(previous), bytes=len(previous), routes=summary)
    return {"summary.json": segment.encoded(result), "evidence.json": evidence, "checkpoints.bin": previous}


def main(stages):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--st-root", required=True, type=Path)
    parser.add_argument("--suite", required=True, type=Path)
    parser.add_argument("--wheel", required=True, type=Path)
    plan = parser.add_mutually_exclusive_group(required=True)
    plan.add_argument("--engine", type=Path, help="trusted Tiny paired feedback engine, RX0 and RX2")
    plan.add_argument("--planner", type=Path, help="trusted SmolLM2 one-position planner")
    parser.add_argument("--manifest", type=Path, help="SmolLM2 canonical W4A8 manifest")
    parser.add_argument("--rx", type=int, choices=(0, 2), help="SmolLM2 only")
    parser.add_argument("--reference", type=Path, help="optional original checkpoints.bin, outside the CPU namespace")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, help="new report directory")
    output.add_argument("--verify", type=Path, help="recompute all three files")
    args = parser.parse_args()
    require((args.engine and args.rx is args.manifest is None) or
            (args.planner and args.rx is not None and args.manifest is not None), "wrong profile")
    args.st_root = args.st_root.resolve(strict=True)
    args.suite = hand.direct_folder(args.suite)
    require(args.suite.is_dir() and args.wheel.name == hand.WHEEL and
            segment.digest(hand.read_file(args.wheel, 16 << 20)) == hand.DIGEST, "missing suite or wrong wheel")
    if args.output:
        args.output = hand.direct_folder(args.output)
        protected = [args.st_root, args.suite]
        if args.manifest:
            protected.append(args.manifest.resolve(strict=True).parent)
        require(not args.output.exists() and not any(args.output.is_relative_to(p) for p in protected),
                "expected new report directory")
    if args.verify:
        args.verify = hand.direct_folder(args.verify)
        require({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json", "checkpoints.bin"},
                "unexpected report files")
    with TemporaryDirectory(prefix="cpu-main-") as tmp:
        files = collect(args, Path(tmp), stages)
    if args.verify:
        stages.append("rebuild")
        for name, raw in files.items():
            require(hand.read_file(args.verify/name, 2 << 20) == raw, "rebuild differs at " + name)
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
