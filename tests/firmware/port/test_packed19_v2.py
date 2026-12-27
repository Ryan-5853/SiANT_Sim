"""Opt-in V2 plan check on the same four Cortex-M7 images, with frozen V1 evidence as a control."""
import argparse
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import packed19_v2_entry as version
import test_packed19 as first
from test_packed19 import (ROOT, hand, layout, legacy, port, require, reset, segment, vf, auto, ENGINE, WORK,
                           check_loads, workload)

SCOPE = dict(first.SCOPE, kind="siant-packed19-v2-cpu", test_plan="packed_projection_v2",
             plan_revision=version.REVISION)
# Canonical JSON digests from the verified V1 Make builds on 778ce00.
# The V1 records remain outside both the isolated process and the executable.
CONTROL = {
    0: dict(evidence="1bb42ac0a1187684abf4a4767235404d4e5dac1f95a332bf945a6d0a0ab3c343",
            result="2265115b8094c6301bbd65b4dbdbf8bd25327a6269b2511575cf9802efefcf8b",
            inputs="397ff7f9620785c50488949561e7d6b8cb3e7c49e124f6ba9932aa909442363d",
            audit="054378268d29e28921c5fb3b52eebf0bebba021f4a1b176aae4a303bbfd69a31"),
    2: dict(evidence="19d83eecb7239519b8b9ada8d1a15af7a19a441d16b4e01fa7e77fdc05cf4e42",
            result="cf6ea88561d9e6f631d46c57de7347f2c769b47c79202ab8c05607009fb2bd87",
            inputs="a7b328d5d5567018bd371bbd495a242e922f44c8b3bf18c723cdc379bffa942e",
            audit="39f281787e9b57adc23efba28f64f53aca540ac7e37f8e648086fbf19ca66832"),
}
COVERAGE = "9ea7d0a34dade2c5820a0e546f71f42f2842a58d94ac2e63259582feda6bc305"


def same(value, digest, name):
    require(segment.digest(segment.encoded(value)) == digest, "changed V1 " + name)


def compare_inputs(files, rx, cfg):
    original = dict(files)
    require(original.pop("fixtures/"+ENGINE) == cfg["engine_sha256"] and
            original.pop("fixtures/config.json") == segment.digest(segment.encoded(cfg)) and
            original.pop("entry.py") == segment.locked.file_hash(Path(version.__file__)),
            "wrong V2 entry, profile or engine")
    # V1 was the entry script. V2 imports it under its original file name.
    original["entry.py"] = original.pop("fixtures/packed19_entry.py")
    same(original, CONTROL[rx]["inputs"], "CPU fixtures")


def copy_engine(engine, dst):
    require(engine.name == ENGINE, "explicit packed engine required")
    with segment.assets.checked_open(engine, limit=4 << 20) as f:
        info = os.fstat(f.fileno())
        require(info.st_mode & 0o111 and not info.st_mode & (stat.S_ISUID | stat.S_ISGID),
                "unprivileged executable required")
        segment.h.fb._copy(f, dst, info.st_size)
    chosen = segment.locked.file_hash(dst)
    cfg = version.profile(chosen)
    dst.chmod(0o500)
    return cfg


def execute(work, rx, old, prior, directory, wheel, engine, manifest):
    require(prior["elf_sha256"] == vf.IMAGES[rx], "unexpected startup reference")
    image, audit, elf = layout.build(work, rx, old, prior, directory)
    require(image["sha256"] == auto.IMAGES[rx], "changed in-range ELF")
    require(segment.assets.load_manifest(manifest, verify_image=False)["converter"] == segment.locked.CANON,
            "canonical W4A8 required")
    boot = directory/"scope"
    src = boot/"fixtures"
    src.mkdir(parents=True)
    fb = segment.h.fb
    fb.extract(wheel, boot/"package")
    shutil.copyfile(HERE.parent/"m7/boot_model.py", boot/"boot_model.py")
    shutil.copyfile(version.__file__, boot/"entry.py")
    shutil.copyfile(HERE/"packed19_entry.py", src/"packed19_entry.py")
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
    cfg = copy_engine(engine, src/ENGINE)
    fb._stage_image(manifest, cfg, src)
    (src/"config.json").write_bytes(segment.encoded(cfg))
    files = segment.frozen(boot)
    require(files["fixtures/port.elf"] == image["sha256"] and files["fixtures/"+ENGINE] == cfg["engine_sha256"] and
            files["fixtures/peer.so"] == segment.locked.file_hash(work/"peer/peer.so"), "staging mismatch")
    same(audit, CONTROL[rx]["audit"], "ELF and startup audit")
    compare_inputs(files, rx, cfg)
    result = segment.isolate(src, boot, dict(mode="hal", count=1))
    require(files == segment.frozen(boot), "isolated inputs changed")
    return cfg, image, audit, files, result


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
    coverage = check_loads(args.manifest, result, version.IMAGE)
    stages.append("compare_v1")
    same(result, CONTROL[rx]["result"], "observations and short tail")
    same(coverage, COVERAGE, "source coverage")
    control = dict(revision="778ce008d11c00dfc56d901a51e2fa6346edbfe3", coverage_sha256=COVERAGE,
                   **{k+"_sha256": v for k, v in CONTROL[rx].items()})
    patch = audit["insertion"]
    require(patch["original_object_sha256"] == prior["objects"]["main.c.obj"], "wrong original object")
    objects = {**prior["objects"], "main.c.obj": patch["modified_object_sha256"],
               "auto.o": patch["service_object_sha256"]}
    sources = [Path(__file__).resolve(), Path(first.__file__), Path(version.__file__),
               HERE/"packed19_entry.py", HERE/"packed19_audit.py",
               HERE/"test_auto19.py", layout.SERVICE, HERE/"auto19_link.py", layout.xe.SCRIPT,
               HERE/"auto19_model.py", HERE/"limit19_model.py", HERE/"limit19_layout.py", HERE/"test_limit19.py",
               HERE/"test_vector_feedback.py", HERE/"test_handoff19.py", HERE/"test_reset19.py",
               HERE/"test_linear19.py", HERE/"test_hal19.py", HERE/"resume_hal19.py", HERE/"feedback_port.py",
               HERE.parent/"test_boot.py", HERE.parent/"test_m7.py", HERE/"test_ospi.py", reset.SCRIPT,
               hand.WRAPPER, HERE.parent/"replay.c", HERE.parent/"mock_windows.h", *legacy.SOURCES]
    bindings = dict(SCOPE, rx=rx, v1_control=control, engine_sha256=cfg["engine_sha256"],
                    engine_build=version.HASHES[cfg["engine_sha256"]],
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
    parser.add_argument("--packed-feedback", type=Path, required=True, help="trusted 046e563 experiment ELF")
    parser.add_argument("--manifest", type=Path, required=True, help="canonical W4A8")
    parser.add_argument("--rx", type=int, choices=(0, 2), required=True)
    parser.add_argument("--reference", type=Path, required=True, help="original first-position checkpoints.bin")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, help="new report directory")
    output.add_argument("--verify", type=Path, help="recompute all three files")
    args = parser.parse_args()
    digest = segment.digest(hand.read_file(args.packed_feedback, 4 << 20))
    require(args.packed_feedback.name == ENGINE and digest in version.HASHES and digest not in first.ENGINE_HASHES,
            "expected the checked V2 release ELF")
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
        previous = segment.assets.read_json(hand.read_file(args.verify/"summary.json", 65536))
        require(isinstance(previous, dict) and previous["kind"] == SCOPE["kind"] and previous["rx"] == args.rx and
                previous["engine_sha256"] == digest and previous["plan_revision"] == version.REVISION,
                "wrong V2 report, RX or engine")
    with TemporaryDirectory(prefix="cpu-packed-v2-") as tmp:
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
