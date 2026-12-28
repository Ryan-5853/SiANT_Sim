#!/usr/bin/env python3
"""Replay the four 744dd9c Full greedy cases from the 17-file portable subset."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT/"tools/experiments")]
import quality_audit_assets as assets
from decoder_suite import compact_session, content_sha256
from context_limit import coverage
from siant_image import canonical, load_manifest, read_json, require

FILES = "0ad903e264197cef28b282cc68153ce495fd46687c49d12ca8c48db248e9bfa0"
HARDWARE = "6c20fbdc6d26a86b2aa5a3d59bd09a228f8767b53fce49ebc55a755aadd2b6e3"
HW = ROOT/"configs/hardware/lab-4.json"
ADAPTER = ROOT/"tools/reference/smollm2_run.py"
CASES = ("control", "combined", "custom-eos", "forced-eos")
REPORTS = ("manifest", "summary", "reference-check")
RAW = ("plan", "validation", "validation-summary")


def same(actual, expected, label):
    # Keep floats, integers and booleans distinct, also under python -O.
    require(canonical(actual) == canonical(expected), label+" differs")


def sources(runs):
    root = runs/"744dd9c"
    index = read_json(assets.locked(root/"files.json", FILES))
    generation = root/"generation"
    cases = {}
    for name in CASES:
        config = name+".json"
        pins = {k: index[f"{name}/{k}.json"] for k in (*REPORTS, *RAW, "result")}
        pins["config"] = index[config]
        docs = {k: read_json(assets.locked(generation/name/(k+".json"), pins[k])) for k in REPORTS}
        docs["config"] = read_json(assets.locked(generation/config, pins["config"]))
        same(pins["result"], pins["summary"], name+" result")
        ref = docs["reference-check"]
        for key in ("manifest", "summary", "validation", "validation-summary"):
            same(ref[key.replace("-", "_")+"_sha256"], pins[key], name+" "+key+" binding")
        for key, path in (("adapter_sha256", ADAPTER), ("oracle_sha256", ADAPTER.with_name("smollm2_cpu.py"))):
            assets.locked(path, ref["run_adapter"][key])
        cases[name] = docs, pins
    return cases


def compare(old, current, pins, fresh):
    """Only paths recorded by the simulator, revision and host wall time may change."""
    manifest = current["manifest"]
    revision = manifest["build"]["revision"]
    require(isinstance(revision, str) and revision.strip(), "missing build revision")
    expected = old["manifest"]
    ex = dict(expected["experiment"], hardware=HW.name, model="manifest.json")
    same(manifest, dict(expected, experiment=ex, build=dict(expected["build"], revision=revision)), "manifest")
    wall = current["summary"]["wall_time_ns"]
    require(type(wall) is int and wall > 0, "invalid host wall time")
    same(current["summary"], dict(old["summary"], wall_time_ns=wall), "summary")
    for key in RAW:
        same(fresh[key], pins[key], key+" SHA-256")
    same(fresh["result"], fresh["summary"], "result and summary")
    reference = dict(old["reference-check"], manifest_sha256=fresh["manifest"], summary_sha256=fresh["summary"])
    same(current["reference-check"], reference, "ordered reference")
    require(reference["numeric_valid"] is True and reference["differing_binary32"] == 0,
            "nonzero ordered difference")


def provenance(docs, pins):
    return dict(sha256={k: pins[k] for k in ("config", *REPORTS, "result")},
                wall_time_ns=docs["summary"]["wall_time_ns"], revision=docs["manifest"]["build"]["revision"],
                hardware=docs["config"]["hardware"], model=docs["config"]["model"])


def replay_case(commands, temp, source, hardware, image, simulator):
    old, pins = source
    same(read_json(hardware), old["manifest"]["hardware"], "hardware")
    # Never resolve either path from the historical experiment.
    (temp/HW.name).write_bytes(hardware)
    experiment = dict(old["config"], hardware=HW.name, model=str(image))
    config = temp/"experiment.json"
    config.write_text(canonical(experiment)+"\n", encoding="utf-8")
    out = temp/"run"
    commands.run([simulator, "--experiment", config, "--output", out], timeout=360)
    commands.run([sys.executable, "-IB", ADAPTER, "--model", image, "--run", out], timeout=360)
    current = {k: read_json((out/(k+".json")).read_bytes()) for k in REPORTS}
    current["config"] = experiment
    fresh = {k: content_sha256(out/(k+".json")) for k in (*REPORTS, *RAW, "result")}
    fresh["config"] = content_sha256(config)
    compare(old, current, pins, fresh)
    summary, ref = current["summary"], current["reference-check"]
    coverage(summary, len(summary["input_ids"]))
    require(not os.path.lexists(out/"batches.jsonl"), "unexpected full ledger")
    return dict(original=provenance(old, pins), replay=provenance(current, fresh),
                matching_sha256={k: fresh[k] for k in RAW}, elements=ref["elements"],
                differing_binary32=ref["differing_binary32"], run_adapter=ref["run_adapter"],
                **{k: summary[k] for k in ("past", "input_ids", "generated_ids", "stop_reason", "sim_time_ns",
                                          "batch_count", "batches_bytes", "batches_sha256")})


def replay(commands, args):
    original = sources(args.runs)
    hardware = assets.locked(HW, HARDWARE)
    image = args.images.resolve()/"w8a8/manifest.json"
    assets.locked(image, assets.MANIFESTS["w8"])
    spec = load_manifest(image, verify_image=True)
    same(spec["image"]["sha256"], assets.WEIGHTS["w8"], "W8A8 image")
    simulator = args.simulator.resolve(strict=True)
    driver = content_sha256(simulator)
    engine = content_sha256(simulator.with_name("siant-sim-engine"))
    cases = {}
    for name, source in original.items():
        commands.check()
        with TemporaryDirectory(prefix="siant-generation-") as scratch:
            cases[name] = replay_case(commands, Path(scratch), source, hardware, image, simulator)
    commands.check()
    return dict(schema="siant-smollm2-generation-replay-1", archive="744dd9c", files_sha256=FILES,
                hardware_sha256=HARDWARE, model_manifest_sha256=assets.MANIFESTS["w8"],
                image_sha256=assets.WEIGHTS["w8"], simulator_sha256=driver, engine_sha256=engine,
                positions=sum(c["past"] for c in cases.values()), elements=sum(c["elements"] for c in cases.values()),
                cases=cases, ordered_bitwise_equal=True, hardware_verified=False)


@contextmanager
def diagnostics():
    # CompactCommands inherits file descriptors. Reserve stdout for the final JSON.
    stdout = os.dup(1)
    try:
        os.dup2(2, 1)
        yield
    finally:
        os.dup2(stdout, 1)
        os.close(stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--runs", type=Path, required=True, help="parent of 744dd9c")
    parser.add_argument("--images", type=Path, required=True, help="parent of canonical w8a8")
    parser.add_argument("--simulator", type=Path, required=True, help="path to siant-sim")
    args = parser.parse_args()
    with compact_session() as commands, diagnostics():
        result = replay(commands, args)
    print(canonical(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, IndexError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"generation replay rejected: {exc}")
