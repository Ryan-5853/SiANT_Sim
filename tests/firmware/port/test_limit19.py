"""In-range H723ZE CPU test. Trusted Linux inputs only. No external access or deployable build."""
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
import limit19_layout as layout
import test_vector_feedback as vf
from test_vector_feedback import ROOT, hand, legacy, port, require, reset, segment

SCOPE = dict(vf.SCOPE, kind="siant-limit19-cpu", code_base=layout.CODE,
             memory="h723ze_512k", stack_worst_case=None, irq_stacking=False)
IMAGES = {0: "7af949e9187fec13d420fdb7b8ea17ef4c2f1ec195835fc85ef7f6fd6f79e818",
          2: "da2e6d60924b3ba16da3c92ba5bbab45a06a36b32a08af1de638e3210e0d9757"}
# Host-only comparisons with the 6aa8be4 vector experiment. The second
# digest is over common() on that experiment's result with code_base 0x08080000.
REFERENCES = {
    "tiny-dense": ("f2edec30a325ba8e3853c3ebc4557bc47d8a8fba2845d842dc0ef9f353c22720",
                   "b5e922a6f25cb4e840b3a516d85c10e04878d9a2502de9fc1ab3bea752f3dac7"),
    "smollm2": (vf.FIRST, "8311b2f76e6e4a803e1eaedd23212d9da7bcc2e7aba6b8e81b091c0b3123dbfb")}


def execute(work, rx, old, prior, directory, wheel, engine, planner, manifest):
    require(prior["elf_sha256"] == vf.IMAGES[rx], "historical startup fixture changed")
    image, audit, elf = layout.build(work, rx, old, prior, directory)
    require(image["sha256"] == IMAGES[rx], "unexpected in-range test ELF")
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
    shutil.copyfile(HERE/"limit19_model.py", boot/"entry.py")
    shutil.copyfile(HERE.parent/"m7/stack_model.py", src/"stack_model.py")
    files = segment.frozen(boot)
    require(files["fixtures/port.elf"] == image["sha256"] and
            files["fixtures/peer.so"] == segment.locked.file_hash(work/"peer/peer.so"), "staging mismatch")
    result = segment.isolate(src, boot, dict(mode="hal", count=1))
    require(files == segment.frozen(boot), "isolated inputs changed")
    return cfg, image, audit, files, result


def common(result, code_base):
    """Compare all shared 6aa8be4 behavior, retaining offsets of moved code.
    The route-specific IRQ map, loaded ELF and new memory evidence are checked separately.
    """
    data = deepcopy(result)
    stats = data["arm"].get("observations", data["arm"])
    hal = stats["hal19"]
    del hal["elf_sha256"], stats["uart_rx_stream"], stats["uart_resource_sha256"]
    for node in hal["nodes"]:
        del node["uart_rx_stream"], node["enabled"], node["irq_calls"], node["interrupts"]
        node.pop("memory", None)
        boot = node["boot"]
        del boot["enabled"]
        boot["pc"] -= code_base
        boot["idle_pc"] -= code_base
        boot["writers"] = [pc-code_base for pc in boot["writers"]]
    return segment.digest(segment.encoded(data))


def check_memory(memory, node, audit, tiny):
    startup = audit["startup"]
    expected = [[startup["_ebss"], layout.STACK], [layout.AXI+307200, layout.AXI+327680],
                [layout.DMA+2112, layout.DMA+16384]]
    t = memory["store_trace"]
    require(memory["node"] == node and memory["guards"] == expected and
            memory["worst_case_bytes"] is t["stack_peak_bytes"] is None and not memory["exception_stacking"],
            "wrong guard or measurement scope")
    require(t["top"] == layout.TOP and t["bottom"] == layout.STACK and
            t["min_traced_depth"] == (1 if tiny else 1864) and t["observed_stores"] > 0 and
            t["min_traced_depth"] <= t["deepest_store"] <= t["reserved"] == 16384 and
            0 < memory["deepest_changed_byte"] <= t["deepest_store"] and
            0 < memory["sampled_sp_depth"] <= 16384 and
            layout.CODE <= t["deepest_store_pc"] < startup["_sidata"]-8, "invalid observed stack depth")
    return t["deepest_store"]


def check(cfg, rx, image, audit, result):
    raw_hash, prior_behavior = REFERENCES[cfg["model"]]
    arm, host = result["arm"], result["c"]
    raw = bytes.fromhex(arm.pop("raw"))
    require(raw.hex() == host.pop("raw") and segment.digest(raw) == raw_hash == arm["checkpoints_sha256"],
            "M7, C or historical readback differs")
    require(common(result, layout.CODE) == prior_behavior, "different execution after relocation")
    tiny = cfg["model"] == "tiny-dense"
    if tiny:
        vf.negative_check(result["negatives"])
        comparison = vf.tiny_check(raw, cfg, arm)
    else:
        require(arm["input_ids"] == [504] and arm["generated_ids"] == [], "wrong prefill")
        comparison = dict(prefill_only=True)
    stats = arm.get("observations", arm)
    hal = stats["hal19"]
    require(stats["uart_resource_sha256"] == image["uart"]["resource_sha256"] and
            stats["uart_rx_stream"] == rx and hal["elf_sha256"] == image["sha256"] == IMAGES[rx] and
            hal["startup"] and len(hal["nodes"]) == 4, "wrong startup or image")
    depths, kernels = [], []
    for i, node in enumerate(hal["nodes"]):
        kernels.append(vf.check_node(i, node, image, rx))
        depths.append(check_memory(node["memory"], i, audit, tiny))
        require(node["memory"]["flash_sha256"] == audit["flash"]["mapping_sha256"],
                "loaded Flash differs from ELF")
    brief = dict(rx=rx, elf_sha256=image["sha256"], vectors_sha256=audit["vectors_sha256"],
                 flash=audit["flash"], regions=audit["regions"], deepest_stores=depths, kernels=kernels,
                 relocation_reference_sha256=prior_behavior, negative_count=len(audit["rejected"])+len(audit["spill"]),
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
        stages.append(f"strict_link_and_cpu_rx{rx}")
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
        routes.append(dict(rx=rx, inputs=cfg, objects=prior["objects"], prior_elf_sha256=prior["elf_sha256"],
                           wrapper_object_sha256=prior["wrapper_object_sha256"], elf_sha256=image["sha256"],
                           sections=image["sections"], entry=image["entry"], vectors=image["vectors"],
                           success=image["success"], audit=audit, files=files, result=result, reference=comparison))
    require([row["rx"] for row in routes] == ([0, 2] if args.engine else [args.rx]), "missing route")
    sources = [Path(__file__).resolve(), layout.SCRIPT, HERE/"limit19_layout.py",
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
    with TemporaryDirectory(prefix="cpu-xe-") as tmp:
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
