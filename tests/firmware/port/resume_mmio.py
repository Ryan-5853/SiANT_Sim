#!/usr/bin/env python3
"""Optional HAL19 MMIO instrumentation for a bounded SmolLM2 segment. Linux trusted builds only."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import resume_hal19 as segment
from resume_wire import require

h, locked = segment.h, segment.locked
digest, encoded = segment.digest, segment.encoded
MODES = ("audit", "pages")


def install(boot, mmio):
    """Only the observer substitutes a new entry. The original controller remains byte-identical."""
    require(mmio in MODES, "expected audit or pages")
    src = boot/"fixtures"
    for origin, target in ((HERE.parent/"m7/boot_model.py", boot/"boot_model.py"),
                           (HERE/"feedback_hal19_entry.py", boot/"entry.py"),
                           (HERE/"resume_mmio_entry.py", src/"firmware_feedback.py"),
                           (HERE/"resume_entry.py", src/"resume_entry.py"),
                           (HERE/"steady_mmio.py", src/"steady_mmio.py"),
                           (HERE/"resume_wire.py", src/"resume_wire.py"),
                           (h.fb.CONTROLLER, src/"legacy_feedback.py"),
                           (segment.ROOT/"tests/integration/firmware_512.py", src/"firmware_512.py"),
                           (segment.ROOT/"tools/models/siant_image.py", src/"siant_image.py")):
        require(not os.path.lexists(target), "duplicate staged file " + target.name)
        shutil.copyfile(origin, target)
    with (src/"mmio.txt").open("xb") as out:
        out.write((mmio+"\n").encode("ascii"))


def bind(result, mmio, files):
    data = result["mmio"]
    require(mmio in MODES and data.keys() == {"mode", "nodes"} and data["mode"] == mmio
            and files["fixtures/mmio.txt"] == digest((mmio+"\n").encode("ascii")),
            "MMIO report differs from frozen mode")
    require(type(data["nodes"]) is list and len(data["nodes"]) == 4, "wrong MMIO node count")
    for node in data["nodes"]:
        counts = node["counts"]
        require(node.keys() == {"counts", "accesses", "guest_trace_sha256", "page_state_sha256"} and
                {"r4", "w4"} <= counts.keys() <= {"r1", "r2", "r4", "w1", "w2", "w4"} and
                all(type(n) is int and n > 0 for n in counts.values()) and
                type(node["accesses"]) is int and node["accesses"] == sum(counts.values()), "invalid MMIO counts")
        for field in ("guest_trace_sha256", "page_state_sha256"):
            value = node[field]
            require(isinstance(value, str) and len(value) == 64 and set(value) <= set("0123456789abcdef"),
                    "invalid MMIO digest")
    data["runtime_files"] = dict(files)


@contextmanager
def prepared(*, planner, manifest, schedule, mode, mmio, st_root, wheel, suite, rx):
    """Freeze one observer and RX route. Each call creates four new M7 instances."""
    require(mode == "hal" and mmio in MODES and type(rx) is int and rx in (0, 2)
            and schedule in ("paired", "pipeline"), "expected HAL RX0/RX2 and an explicit observation mode")
    spec = segment.assets.load_manifest(manifest, verify_image=False)
    p, image = spec["precision"], spec["image"]["sha256"]
    require(locked.PINS.get((spec["converter"], p)) == image, "unlocked conversion")
    name = segment.CONVERTERS[spec["converter"]]+"-"+p
    with TemporaryDirectory(prefix="siant-segment-mmio-") as temp:
        work = Path(temp)
        boot = work/"frozen"
        src = boot/"fixtures"
        src.mkdir(parents=True)
        segment.binary(planner, src/segment.PLANNER, True)
        h.fb._stage_image(manifest, dict(precision=p, image_sha256=image), src)
        h.fb.extract(wheel, boot/"package")
        suite = h.direct_folder(suite)
        archive = h.compare_boards(st_root.resolve(strict=True), suite, work, h.hal.PARAMETERS)
        sdk = h.port.library(work)
        header = h._fixture(work, suite, archive, sdk, rx, src)
        install(boot, mmio)
        files = segment.frozen(boot)
        require(files["fixtures/weights.bin"] == image and files["fixtures/port.elf"] == header["elf_sha256"]
                and files["fixtures/peer.so"] == header["hal19"]["peer_sha256"], "staged artifact mismatch")
        stamp = digest(encoded(files))

        def run(input_dir, metadata_sha256, steps, output_dir):
            require(output_dir.parent.is_dir() and not os.path.lexists(output_dir), "expected new output directory")
            doc, chunks = segment.prefix(input_dir, metadata_sha256, steps, name, image)
            require(segment.frozen(boot) == files, "frozen runtime changed")
            cfg = dict(doc, model="smollm2", precision=p, schedule=schedule, mode=mode, rx=rx, count=steps, mmio=mmio)
            with TemporaryDirectory(dir=work) as scratch:
                folder = Path(scratch)
                for path in src.iterdir():
                    os.link(path, folder/path.name)
                for key, data in chunks.items():
                    (folder/key).write_bytes(data)
                (folder/"config.json").write_bytes(encoded(cfg))
                result = segment.isolate(folder, boot, cfg)
            checks, final, token = segment.validate(result, cfg, chunks, header)
            bind(result, mmio, files)
            report = dict(result, schema="siant-fw-resume-v1", model="smollm2", name=name, precision=p,
                          schedule=schedule, norm_policy="stream", mode=mode, rx=rx, image_sha256=image,
                          input_id=doc["input_id"], past=doc["past"], count=steps, metadata_sha256=metadata_sha256,
                          header=header, runtime_sha256=stamp, planner_sha256=files["fixtures/"+segment.PLANNER],
                          sampling="host_greedy_cluster_ddr_f32le", deployable=False, hardware_verified=False,
                          physical_protocol=None, external_access=False, startup=False, ok=True)
            segment.publish(output_dir, report, checks, final, token)
            return report

        yield run


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("planner", "manifest", "input", "output", "st-root", "wheel", "suite"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--metadata-sha256", required=True)
    parser.add_argument("--schedule", choices=("paired", "pipeline"), required=True)
    parser.add_argument("--mode", choices=("hal",), required=True)
    parser.add_argument("--mmio", choices=MODES, required=True)
    parser.add_argument("--steps", type=int, required=True)
    parser.add_argument("--rx", type=int, choices=(0, 2), required=True)
    args = parser.parse_args()
    with prepared(planner=args.planner, manifest=args.manifest, schedule=args.schedule, mode=args.mode,
                  st_root=args.st_root, wheel=args.wheel, suite=args.suite, rx=args.rx, mmio=args.mmio) as run:
        report = run(args.input, args.metadata_sha256, args.steps, args.output)
    keys = ("checkpoints_sha256", "next_metadata_sha256", "runtime_sha256")
    sys.stdout.buffer.write(encoded(dict(ok=True, mmio=args.mmio, **{k: report[k] for k in keys})))


if __name__ == "__main__":
    main()
