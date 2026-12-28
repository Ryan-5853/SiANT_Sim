"""Strict service launch. No caller-controlled files inside the four test nodes."""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zlib import crc32

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_auto19 as auto
from test_auto19 import ROOT, hand, layout, legacy, port, require, reset, segment, vf

ENGINES = {"db62553b56afab8441dfab26598e69eac16c88acd067720742dd7070ef540a43",
           "1359a064f7e5bd2aa4c9cb3740b88db7054f92ca5fc0e489443578db22b6625d",
           # Ninja Release after DDR dependency preflight (5916dcd).
           "f6c1c31055d11af9ab20d1341962d233907645133f94e542d09ef9da85ec87a4"}
STEP, LENGTH = 588288, 7
ENTRY = HERE/"chain19_entry.py"
SCOPE = dict(auto.SCOPE, kind="siant-generated-main-feedback19", model="smollm2",
             precision="w4a8", schedule="paired", positions=LENGTH, continuations=2)
# Independent host-only controls, outside the CPU namespace. Compare complete
# C engine, unmodified transport and Full validation bytes, never sample them.
# runs/b5ea543/feedback/canonical-w4a8-paired.json and Full reference.bin.
HOST = "c0d0a89b13bf292e49cd18fedde0f8ca90e6b688a0995ecae726b72493aefb9c"
TRANSFER = "e520d0130e9234b218fa91bc7193debee8744690e11bb09039a909ef477c7b6b"
PAYLOAD = "8bde6c1d3f038924f543c3b8b28d8a5a11a698500410f88a81ced1427f5b7dad"


def reference(path):
    with segment.assets.checked_open(path, limit=STEP*512) as f:
        require(os.fstat(f.fileno()).st_size in (LENGTH*STEP, 512*STEP), "wrong reference length")
        raw = f.read(LENGTH*STEP)
    require(segment.digest(raw) == PAYLOAD, "wrong Full prefix")
    return raw


def checked_engine(path):
    digest = segment.digest(hand.read_file(path, 4 << 20))
    require(path.name == "siant-feedback-engine" and digest in ENGINES, "expected the reviewed paired engine")
    return digest


def execute(work, rx, old, prior, directory, wheel, engine, entry, count, manifest=None):
    require(prior["elf_sha256"] == vf.IMAGES[rx], "wrong startup reference")
    image, audit, elf = layout.build(work, rx, old, prior, directory)
    require(image["sha256"] == auto.IMAGES[rx], "changed generated-main ELF")
    boot = directory/"scope"
    src, cfg = vf.stage(boot, old, rx, wheel, engine, None, None)
    shutil.copyfile(elf, src/"port.elf")
    (src/"port.json").write_bytes(segment.encoded(image))
    (boot/"entry.py").rename(src/"vector_feedback_model.py")
    for name in ("auto19_model.py", "limit19_model.py"):
        shutil.copyfile(HERE/name, src/name)
    shutil.copyfile(HERE.parent/"m7/stack_model.py", src/"stack_model.py")
    shutil.copyfile(entry, boot/"entry.py")
    if manifest is not None:
        require(segment.assets.load_manifest(manifest, verify_image=False)["converter"] == segment.locked.CANON,
                "canonical W4A8 required")
        cfg = dict(model="smollm2", precision="w4a8", schedule="paired", max_new_tokens=3,
                   prompt_ids=[504, 3575, 282, 4649, 314], eos_id=0,
                   image_sha256=segment.locked.PINS[(segment.locked.CANON, "w4a8")])
        segment.h.fb._stage_image(manifest, cfg, src)
        (src/"config.json").write_bytes(segment.encoded(cfg))
    files = segment.frozen(boot)
    require(files["fixtures/port.elf"] == image["sha256"] and
            files["fixtures/siant-feedback-engine"] == checked_engine(engine) and
            files["fixtures/peer.so"] == segment.locked.file_hash(work/"peer/peer.so"), "staging mismatch")
    result = segment.isolate(src, boot, dict(mode="hal", count=count))
    require(files == segment.frozen(boot), "inputs changed")
    return cfg, image, audit, files, result


def reopen(work, rx, source, suite, peer):
    raw = hand.read_file(suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
    require(segment.digest(raw) == source["report_sha256"], "source report changed")
    pads = {k: v["af"] for k, v in segment.assets.read_json(raw)["pins"].items()}
    base, baseline = reset.link(work, rx, pads, peer)
    return hand.relink(work, rx, base, baseline, [])


def linked(image, audit, prior):
    patch = audit["insertion"]
    require(patch["original_object_sha256"] == prior["objects"]["main.c.obj"], "wrong original object")
    objects = {**prior["objects"], "main.c.obj": patch["modified_object_sha256"],
               "auto.o": patch["service_object_sha256"]}
    return dict(original_objects=prior["objects"], linked_objects=objects, prior_elf_sha256=prior["elf_sha256"],
                sequence=image["sequence"], wrapper_object_sha256=prior["wrapper_object_sha256"],
                sections=image["sections"], entry=image["entry"], vectors=image["vectors"], audit=audit)


def environment(args, work):
    vendor = legacy.compare_boards(args.st_root, args.suite, work, legacy.PARAMETERS)
    lib = port.library(work)
    peer = work/"peer"
    peer.mkdir()
    port.add_cluster(peer, None)
    return dict(linux=vendor, sdk_sha256=lib["archive_sha256"], wheel_sha256=hand.DIGEST,
                compiler=port.run(work, "arm-none-eabi-gcc", "--version").splitlines()[0],
                linker=port.run(work, "arm-none-eabi-ld", "--version").splitlines()[0]), peer


def sources(*paths):
    static = [Path(__file__).resolve(), Path(auto.__file__), layout.SERVICE, HERE/"auto19_link.py", layout.xe.SCRIPT,
              HERE/"auto19_model.py", HERE/"limit19_model.py", HERE/"limit19_layout.py", HERE/"test_limit19.py",
              HERE/"test_vector_feedback.py", HERE/"test_handoff19.py", HERE/"test_reset19.py", HERE/"test_linear19.py",
              HERE/"test_hal19.py", HERE/"resume_hal19.py", HERE/"feedback_port.py", ROOT/"tests/integration/check_feedback.py",
              HERE.parent/"test_boot.py", HERE.parent/"test_m7.py", HERE/"test_ospi.py", reset.SCRIPT,
              hand.WRAPPER, HERE.parent/"replay.c", HERE.parent/"mock_windows.h", *legacy.SOURCES]
    return {p.relative_to(ROOT).as_posix(): segment.locked.file_hash(p) for p in (*static, *paths)}


def verify_row(row, token, file, offsets):
    packets = [bytes.fromhex(raw) for raw in row["first"]]
    require(len(packets) == 3 and len(row["copies"]) == 2 and [p[5] for p in packets] == [128, 128, 0] and
            all(crc32(p[:-4]) == int.from_bytes(p[-4:], "little") for p in packets), "wrong token frames")
    request = packets[-1]
    pos = row["position"]
    require(all(struct.unpack_from("<I", p, 8)[0] == 1 for p in packets) and
            [struct.unpack_from("<I", p, 12)[0] for p in packets] ==
            [2186*pos+1, 2186*pos+2, 1030*pos+1], "rewound token sequence")
    require(request[16:-4:32] == bytes([16, 16]), "wrong embedding operands")
    for j, (packet, copy, base, length) in enumerate(zip(packets, row["copies"], offsets, [576, 4])):
        window, gen, ddr, size = struct.unpack_from("<IIQI", packet, 20)
        logical, w, generation, n = struct.unpack_from("<4I", request, 20+32*j)
        require(len(packet) == 52 and packet[16] == 128 and ddr == base+length*token
                and size == n == length and w == window == j*4 and generation == gen == 1+(1030, 726)[j]*pos, "wrong token rows")
        file.seek(ddr)
        require(copy == dict(seq=struct.unpack_from("<I", request, 12)[0], window=w, generation=gen,
                             axi=logical+0x23000000, ospi=w*65536, size=n, sha256=segment.digest(file.read(n))),
                "actual AXI bytes do not match input embedding")


def slices(data, step):
    # Same readback order as the Full compiler. Preserve original F32 bits.
    parts = {}
    for name, start, n in (("q", 0, 2304), ("q_rope", 2304, 2304), ("kv", 4608, 1536),
                           ("heads", 6144, 2304), ("h", 8448, 2304), ("x", 10752, 2304)):
        parts[name] = segment.digest(b"".join(data[p+start:p+start+n] for p in range(0, 30*13056, 13056)))
    logits = data[30*13056:]
    top = sorted(range(49152), key=lambda j: -struct.unpack_from("<f", logits, 4*j)[0])[:2]
    require(segment.digest(data) == step["sha256"] and segment.digest(logits) == step["logits_sha256"]
            and top == [step["top1"], step["top2"]]
            and [logits[4*j:4*j+4].hex() for j in top] == [step["top1_f32le"], step["top2_f32le"]],
            "raw logits or greedy result differ")
    return dict(parts, logits=step["logits_sha256"])


def check(args, cfg, image, audit, result):
    rx = args.rx
    arm, c = result["arm"], result["c"]
    raw = bytes.fromhex(result.pop("raw"))
    require(segment.digest(segment.encoded(c)) == HOST and all(arm[k] == v for k, v in c.items()),
            "changed C trace or M7 results")
    vf.check.verify_chain(cfg, arm)
    require(raw == reference(args.reference) and segment.digest(raw) == arm["checkpoints_sha256"] == PAYLOAD and
            segment.digest(raw[:STEP]) == vf.FIRST and arm["transport_sha256"] == TRANSFER,
            "raw Full checkpoints, DMA or peer differ")
    segment.finite(raw)
    hal = arm["hal19"]
    require(arm["uart_resource_sha256"] == image["uart"]["resource_sha256"] and arm["uart_rx_stream"] == rx and
            hal["elf_sha256"] == image["sha256"] == auto.IMAGES[rx] and hal["handoff"] == SCOPE["handoff"] and
            hal["node_id_source"] == SCOPE["node_identity"] and hal["startup"] and len(hal["nodes"]) == 4 and
            arm["arm_frames"] == arm["uart_replies"] == arm["mcu_bytes"]["replies"] and
            arm["uart_received"] == arm["mcu_bytes"]["received"] and arm["uart_wraps"] == arm["mcu_bytes"]["wraps"],
            "wrong startup or UART accounting")
    depths, kernels = [], []
    for i, node in enumerate(hal["nodes"]):
        kernels.append(auto.check_node(i, node, image, rx))
        depths.append(auto.check_memory(node["memory"], i, audit, False))
        calls, state, n = node["calls"], node["hal_state"], node["segments"]
        require(node["memory"]["flash_sha256"] == audit["flash"]["mapping_sha256"] and
                calls == dict(HAL_UART_Receive_DMA=1, HAL_UART_Transmit_DMA=node["uart_replies"],
                              board_send=node["uart_replies"], HAL_MDMA_Start_IT=n, HAL_MDMA_IRQHandler=n,
                              HAL_OSPI_IRQHandler=n, HAL_OSPI_Command=n, HAL_OSPI_Receive_DMA=state[3],
                              HAL_OSPI_Transmit_DMA=state[4], fw_kernel=kernels[-1], fw_ospi_bind=1,
                              lab_decide=5*node["commits"]), "changed image or HAL path")
    rows = result["positions"]
    require(len(rows) == len(arm["steps"]) == LENGTH and rows[-1]["transport_sha256"] == TRANSFER,
            "missing positions or wrong transfer digest")
    spec = segment.assets.load_manifest(args.manifest, verify_image=True)
    require(spec["image"]["sha256"] == cfg["image_sha256"], "weights changed")
    tensors = {x["name"]: x["offset"] for x in spec["tensors"]}
    offsets = [tensors["model.embed_tokens.weight"+suffix] for suffix in ("", ".scale")]
    with segment.assets.checked_open(args.manifest.parent/"weights.bin", size=spec["image"]["bytes"]) as f:
        for i, (row, step) in enumerate(zip(rows, arm["steps"])):
            require(row["position"] == i and row["through_frames"] == 16+(i+1)*9586 and len(row["nodes"]) == 4,
                    "wrong position boundaries")
            verify_row(row, step["input_id"], f, offsets)
            row["readback_sha256"] = slices(raw[STEP*i:STEP*(i+1)], step)
            for j, node in enumerate(row["nodes"]):
                require(node["node"] == j and node["received"]//2048 == node["wraps"] and
                        node["kernels"] == (i+1)*[2207, 2025, 2025, 1785][j] and
                        node["irq"] == {"15": 1, str(27+rx): node["wraps"], "28": node["replies"], "55": node["replies"]},
                        "missing per-position service activity")
    require(rows[-1]["peer"] == {k: c[k] for k in rows[-1]["peer"]}, "changed final peer counts")
    return raw, depths, kernels


def collect(args, work, stages):
    stages.append("verify_linux_sources")
    env, peer = environment(args, work)
    rx = args.rx
    source, = [row for row in env["linux"]["projects"] if row["rx"] == rx]
    stages.append("rebuild_sources")
    old, prior = reopen(work, rx, source, args.suite, peer)
    stages.append("reset_and_generate")
    with TemporaryDirectory(dir=work) as private:
        cfg, image, audit, files, result = execute(work, rx, old, prior, Path(private), args.wheel,
                                                   args.engine, ENTRY, LENGTH, args.manifest)
    stages.append("verify_chain")
    raw, depths, kernels = check(args, cfg, image, audit, result)
    arm = result["arm"]
    params = dict(SCOPE, rx=rx, engine_sha256=files["fixtures/siant-feedback-engine"],
                  elf_sha256=image["sha256"], image_sha256=cfg["image_sha256"], checkpoints_sha256=PAYLOAD,
                  original_host_sha256=HOST, transport_sha256=TRANSFER, input_ids=arm["input_ids"],
                  generated_ids=arm["generated_ids"])
    evidence = segment.encoded(dict(params, **env, **linked(image, audit, prior), files=files, inputs=cfg,
                                    result=result, sources=sources(ENTRY)))
    summary = dict(params, ok=True, evidence_sha256=segment.digest(evidence), steps=arm["steps"],
                   deepest_stores=depths, kernels=kernels, work_batches=arm["workload_batches"],
                   uart=arm["mcu_bytes"], commits=arm["dma_commits"], segments=arm["dma_segments"],
                   reads=arm["checkpoints"], bytes=len(raw))
    return {"summary.json": segment.encoded(summary), "evidence.json": evidence, "checkpoints.bin": raw}


def publish(args, stages, prefix, obtain):
    args.st_root = args.st_root.resolve(strict=True)
    args.suite = hand.direct_folder(args.suite)
    require(args.suite.is_dir() and args.wheel.name == hand.WHEEL and
            segment.digest(hand.read_file(args.wheel, 16 << 20)) == hand.DIGEST, "missing suite or wrong wheel")
    if args.output:
        args.output = hand.direct_folder(args.output)
        protected = [args.st_root, args.suite]
        if getattr(args, "manifest", None):
            protected.append(args.manifest.resolve(strict=True).parent)
        require(not args.output.exists() and not any(args.output.is_relative_to(p) for p in protected),
                "expected new report directory")
    if args.verify:
        args.verify = hand.direct_folder(args.verify)
        require({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json", "checkpoints.bin"},
                "unexpected report files")
    with TemporaryDirectory(prefix=prefix) as tmp:
        files = obtain(args, Path(tmp), stages)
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


def parser(description):
    p = argparse.ArgumentParser(description=description, allow_abbrev=False)
    for name in ("st-root", "suite", "wheel", "engine", "reference"):
        p.add_argument("--"+name, type=Path, required=True)
    output = p.add_mutually_exclusive_group()
    output.add_argument("--output", type=Path, help="new report directory")
    output.add_argument("--verify", type=Path, help="recompute all three files")
    return p


def cli(scope, function):
    stages = ["inputs"]
    try:
        function(stages)
    except (hand.Invalid, OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(hand.encode(dict(scope, ok=False, stages=stages, failure=stages[-1], error=str(exc)[:1024])),
              file=sys.stderr, end="")
        sys.exit(2)


def main(stages):
    p = parser(__doc__)
    p.add_argument("--rx", type=int, choices=(0, 2), required=True)
    p.add_argument("--manifest", type=Path, required=True)
    args = p.parse_args()
    checked_engine(args.engine)
    reference(args.reference)
    require(segment.assets.load_manifest(args.manifest, verify_image=False)["converter"] == segment.locked.CANON,
            "wrong manifest")
    publish(args, stages, "cpu-chain-", collect)


if __name__ == "__main__":
    cli(SCOPE, main)
