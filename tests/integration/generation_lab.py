#!/usr/bin/env python3
"""Prepare and verify bounded, repeatable SmolLM2 firmware runs on Linux.

Use only local builds and the trusted laboratory layout. The outer process
can read a frozen reference. No reference, expected logits or subsequent ID
is mounted in the controller's isolated namespace. Each span starts over.
"""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_resume as check
import generation_wire as wire
import resume_accounting as acc
import resume_reference as ref
import review_generation as review

BACKENDS = ("c", "rx0", "rx2")
IMAGES = {"canonical": "MODEL_DIR", "balanced": "BALANCED_DIR", "fitted": "ROW_FIT_DIR"}
EDGES = ((0, 1), (127, 2), (255, 2), (383, 2), (510, 2))
GRID = tuple((i, 16) for i in range(0, ref.LIMIT, 16))
need = ref.need


def intervals(spans, grid):
    if grid:
        need(not spans and grid in ("edges", "blocks"), "choose explicit spans or one grid")
        return EDGES if grid == "edges" else GRID
    need(spans and len(spans) <= ref.LIMIT, "expected 1 to 512 spans")
    pairs = []
    for text in spans:
        need(re.fullmatch(r"(?:0|[1-9][0-9]{0,2})\+[1-9][0-9]?", text), "use PAST+COUNT")
        pairs.append([int(x) for x in text.split("+")])
    return tuple(review.spans(pairs))


def directory(path, create):
    if create and not os.path.lexists(path):
        path.mkdir(mode=0o700)
    need(path.is_dir() and not path.is_symlink(), f"expected direct directory {path}")
    return path


def assets(root, name):
    settings = acc.read_document(HERE.parents[1]/"configs/acceptance/linux-lab.json")["cmake"]

    def get(key):
        item = Path(settings[key])
        need(not item.is_absolute() and ".." not in item.parts, "invalid laboratory path")
        return root/item

    family, precision = name.split("-")
    return dict(runs=get("FEEDBACK_RUNS"),
                manifest=get(IMAGES[family])/precision/"manifest.json",
                validation=get("CONTEXT_GREEDY_DIR")/name/"full/validation.json",
                st_root=get("FW_ST_ROOT"), wheel=get("FW_UNICORN_WHEEL"), suite=get("H723_SUITE"))


def prepare(folder, validation, raw_case, name, pairs, create):
    """Only immutable, byte-exact prefix directories may be shared."""
    path = folder/"reference.bin"
    if create and not os.path.lexists(path):
        ref.materialize(validation, raw_case, path)
    with ref.reference(path, raw_case) as raw:
        pins = {}
        for start in sorted({i for i, n in pairs}):
            files = ref.packet(raw, name, raw_case, start)
            target = folder/f"seed-{start}"
            if create and not os.path.lexists(target):
                ref.export(target, files)
            pins[start] = ref.check_packet(target, files)
    return path, pins


def options(files, driver, backend):
    if backend == "c":
        return dict(mode="c", driver=driver)
    return dict(mode="hal", rx=int(backend[-1]), st_root=files["st_root"],
                suite=files["suite"], wheel=files["wheel"])


def inventory(root, name, schedule, requested, pairs, resume, verify, mmio="hooks"):
    """Validate output paths and the whole selection before starting any cluster."""
    need(requested and len(requested) == len(set(requested)) and set(requested) <= set(BACKENDS),
         "unique backends required")
    need(not (resume and verify), "choose reuse or verification")
    need(mmio in ("hooks", "audit", "pages") and (mmio == "hooks" or any(v != "c" for v in requested)),
         "peripheral modes require an M7 backend")
    result = {}
    for backend in BACKENDS:
        if backend != "c" and backend not in requested:
            continue
        allow = backend in requested and not verify
        mode = "hooks" if backend == "c" else mmio
        folder = directory(review.path_for(root, name, schedule, backend, mode), allow)
        entries = {}
        for start, count in pairs:
            path = folder/f"{start:03d}-{count:02d}"
            saved = os.path.lexists(path)
            if saved:
                need(not allow or resume, f"{path} exists, select a new directory or use --reuse")
                directory(path, False)
            else:
                need(allow, f"missing verified run {path}")
            entries[start, count] = (path, saved)
        result[backend] = entries
    return result


def trial(args):
    pairs = intervals(args.span, args.grid)
    name, schedule = args.case, args.schedule
    files = assets(args.assets, name)
    ctx = acc.limits(files["runs"], name, schedule)
    full, host = ctx[:2]
    writable = not args.verify_only
    cases = directory(args.cases, writable)
    seeds = directory(args.seeds, writable)
    need(not cases.samefile(seeds), "keep outputs separate from the reference store")
    paths = inventory(cases, name, schedule, args.backend, pairs, args.reuse, args.verify_only, args.mmio)
    folder = directory(seeds/name, writable)
    stream, pins = prepare(folder, files["validation"], full, name, pairs, writable)
    planner = args.build/"bin/siant-fw-resume-plan"
    driver = args.build/"tests/firmware/libsiant-fw-replay.so"
    # Do not execute the peer when rechecking. The independent planner below
    # is a fresh trusted local build and may differ from the original ELF.
    replay = wire.Replay(args.build)
    sources, accepted = {}, {}
    runs = []

    def validate(backend, pair, location, reused, raw):
        start, count = pair
        prefix = folder/f"seed-{start}"
        hal = backend != "c"
        doc = check.check(raw, name, schedule, backend, start, count, prefix, location, ctx,
                          files["suite"] if hal else None, paths["c"][pair][0] if hal else None,
                          args.mmio if hal else "hooks")
        identity = (doc["planner_sha256"], doc["runtime_sha256"])
        acc.equal(sources.setdefault(backend, identity), identity, "mixed archived runtimes")
        if writable:
            acc.equal(identity[0], ref.digest(planner.read_bytes()), "archived planner differs from build")
            if not hal:
                acc.equal(doc["header"]["peer_sha256"], ref.digest(driver.read_bytes()), "host peer")
        page, = replay.pages(host, name, start, count)
        wire.compare(page, doc)
        accepted[backend, pair] = doc
        print("verified" if reused else "completed", name, schedule, backend,
              f"{start}+{count}", doc["checkpoints_sha256"], file=sys.stderr, flush=True)

    # Validate every result to be reused *before* starting expensive new work.
    with ref.reference(stream, full) as raw:
        for backend, entries in paths.items():
            for pair, (location, saved) in entries.items():
                if saved:
                    validate(backend, pair, location, True, raw)
        for backend, entries in paths.items():
            with ExitStack() as stack:
                launch = None
                reports = []
                for pair, (location, saved) in entries.items():
                    start, count = pair
                    if not saved:
                        if launch is None:
                            sys.path.insert(0, str(HERE.parent/"firmware/port"))
                            opts = options(files, driver, backend)
                            if backend == "c" or args.mmio == "hooks":
                                from resume_hal19 import prepared
                            else:
                                from resume_mmio import prepared
                                opts["mmio"] = args.mmio
                            launch = stack.enter_context(prepared(
                                planner=planner, manifest=files["manifest"], schedule=schedule, **opts))
                        prefix = folder/f"seed-{start}"
                        pin = ref.check_packet(prefix, ref.packet(raw, name, full, start))
                        acc.equal(pins[start], pin, "prefix changed")
                        launch(prefix, pin, count, location)
                        validate(backend, pair, location, False, raw)
                    doc = accepted[backend, pair]
                    reports.append(doc)
                    runs.append(dict(backend=backend, mmio=args.mmio if backend != "c" else None,
                                     past=start, count=count, reused=saved,
                                     report_sha256=ref.digest(ref.encode(doc)),
                                     checkpoints_sha256=doc["checkpoints_sha256"]))
                review.merged_history(reports)

    return dict(schema="siant-generation-lab-v1", full_sha256=ref.INDEX, name=name, schedule=schedule,
                hardware_verified=False, timed=False, deployable=False, continuous=False, reports=runs,
                wire_planner_sha256=replay.planners["resume"])


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for path in ("assets", "build", "seeds", "cases"):
        cli.add_argument("--"+path, type=Path, required=True)
    cli.add_argument("--case", choices=ref.NAMES, required=True)
    cli.add_argument("--schedule", choices=("paired", "pipeline"), required=True)
    cli.add_argument("--backend", choices=BACKENDS, nargs="+", default=["c"],
                     help="choose c first or provide the matching C outputs in --cases")
    cli.add_argument("--mmio", choices=("hooks", "audit", "pages"), default="hooks",
                     help="peripheral interface for each selected M7 run, stored in distinct directories")
    group = cli.add_mutually_exclusive_group(required=True)
    group.add_argument("--span", action="append", help="zero-based PAST+COUNT, repeatable")
    group.add_argument("--grid", choices=("edges", "blocks"), help="5 edge spans or 32 independent 16-step spans")
    action = cli.add_mutually_exclusive_group()
    action.add_argument("--reuse", action="store_true", help="check completed spans, run only absent spans")
    action.add_argument("--verify-only", action="store_true", help="read-only post-run check with the local planner")
    result = trial(cli.parse_args())
    sys.stdout.buffer.write(ref.encode(result))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        sys.exit(f"generation lab: {exc}")
