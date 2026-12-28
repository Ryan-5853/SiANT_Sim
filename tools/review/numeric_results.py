"""Tie offline numerical evidence to the results of the released build."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree as ET

import release_checks as qa
import render
from release_checks import identical, require

PHASES = "078efde9f3f7753bf35dbd8cd768b18c691437a7a65ce9f1d78bcf9dc2a183de"
RESIDUALS = "fdacb4ee87765c876b110e8a03c8d1bea2c04d4af2cf3da6b8450ba0b37a9e46"
HARDWARE = "6c20fbdc6d26a86b2aa5a3d59bd09a228f8767b53fce49ebc55a755aadd2b6e3"
MANIFEST = "10d5fdcf074a295dbbca149dddaf6847a6caa616e9c9ad6026f93b761646bcad"
CASES = ("control", "combined", "custom-eos", "forced-eos")
MATCHED = ("plan", "validation", "validation-summary")
STATS = ("past", "input_ids", "generated_ids", "stop_reason", "sim_time_ns",
         "batch_count", "batches_bytes", "batches_sha256")


def report(cases, key):
    name = "integration."+key
    match = [item for item in cases if item.get("name") == name]
    require(len(match) == 1 and match[0].get("status") == "run" and
            all(match[0].find(k) is None for k in ("error", "skipped", "failure")), f"test result {name}")
    lines = match[0].findtext("system-out", "").splitlines()
    # The simulator and the driver share the JUnit log. Only the driver emits
    # a report with the replay schema. CTest can interleave stderr with stdout.
    candidates = []
    for line in lines:
        if not line.startswith("{"):
            continue
        obj = json.loads(line, object_pairs_hook=qa.distinct)
        if key != "generation_replay" or obj.get("schema") == "siant-smollm2-generation-replay-1":
            candidates.append((obj, (line+"\n").encode()))
    require(len(candidates) == 1, f"expected one report from {name}")
    return candidates[0]


def formatted(data, compact=False):
    opts = dict(separators=(",", ":"), sort_keys=True) if compact else dict(indent=2)
    return render.sha((json.dumps(data, allow_nan=False, **opts)+"\n").encode())


def replay_digests(config, manifest, summary, oracle, replay, revision):
    """Recreate all four emitted JSON byte streams without opening embedded paths."""
    wall = replay["wall_time_ns"]
    model = replay["model"]
    require(type(wall) is int and wall > 0 and replay["revision"] == revision[:12] and
            replay["hardware"] == "lab-4.json" and type(model) is str and
            model.endswith("/w8a8/manifest.json"), "sample replay provenance")
    exp = dict(config, hardware=replay["hardware"], model=model)
    produced = dict(manifest,
                    experiment=dict(manifest["experiment"], hardware=replay["hardware"], model="manifest.json"),
                    build=dict(manifest["build"], revision=replay["revision"]))
    runtime = dict(summary, wall_time_ns=wall)
    report_pin = formatted(produced)
    run_pin = formatted(runtime)
    ref = dict(oracle, manifest_sha256=report_pin, summary_sha256=run_pin)
    return {"config": formatted(exp, compact=True), "manifest": report_pin, "summary": run_pin,
            "result": run_pin, "reference-check": formatted(ref)}


def sampled(doc, runs, revision):
    folder = runs/"744dd9c"
    index = render.read(folder/"files.json", render.SAMPLING)
    require(set(doc["cases"]) == set(CASES), "sampling cases")
    image = None
    for key in CASES:
        def load(name):
            path = key+(".json" if name == "config" else "/"+name+".json")
            return render.read(folder/"generation"/path, index[path])

        cfg, manifest, summary, ref = map(load, ("config", "manifest", "summary", "reference-check"))
        row = doc["cases"][key]
        original = {k: index[key+"/"+k+".json"] for k in ("manifest", "summary", "reference-check", "result")}
        original["config"] = index[key+".json"]
        old = dict(sha256=original, hardware=cfg["hardware"], model=cfg["model"],
                   revision=manifest["build"]["revision"], wall_time_ns=summary["wall_time_ns"])
        again = row["replay"]
        pins = replay_digests(cfg, manifest, summary, ref, again, revision)
        require(set(again) == set(old) and identical(again["sha256"], pins), f"{key} replay digests")
        expected = dict(original=old, replay=again, matching_sha256={k: index[key+"/"+k+".json"] for k in MATCHED},
                        elements=ref["elements"], differing_binary32=0, run_adapter=ref["run_adapter"],
                        **{k: summary[k] for k in STATS})
        require(identical(row, expected), f"{key} sample does not match archive")
        image = image or ref["image_sha256"]
        require(image == ref["image_sha256"] == manifest["model"]["image"]["sha256"], "sample image")
    binaries = {k: doc[k] for k in ("engine_sha256", "simulator_sha256")}
    expected = dict(schema="siant-smollm2-generation-replay-1", files_sha256=render.SAMPLING,
                    archive="744dd9c", positions=19, elements=2794368, hardware_sha256=HARDWARE,
                    ordered_bitwise_equal=True, hardware_verified=False, image_sha256=image,
                    model_manifest_sha256=MANIFEST, cases=doc["cases"], **binaries)
    require(identical(expected, doc) and all(qa.HEX.fullmatch(v) for v in binaries.values()), "sampling scope")
    return dict(cases=len(CASES), positions=doc["positions"], elements=doc["elements"],
                batches=sum(entry["batch_count"] for entry in doc["cases"].values()),
                emitted_json_per_case=4, **binaries)


def crosscheck(runs, cases, revision):
    """Recompute the phase audit from six small reports. No inference is repeated."""
    ordered = {}
    for kind in ("f32", "w8a8", "w4a8"):
        _, data = report(cases, "ordered_greedy_"+kind)
        folder = "799a44a" if kind == "f32" else "b049142"
        require(data == (runs/folder/f"ordered-greedy-512-{kind}.json").read_bytes(), f"{kind} CPU receipt")
        ordered[kind] = render.sha(data)
    source = Path(__file__).resolve().parents[2]
    fresh = subprocess.run([sys.executable, "-IBS", source/"tests/integration/check_native_phases.py",
                            "--runs", runs], timeout=90, capture_output=True, check=True, stdin=subprocess.DEVNULL)
    phases, phase_bytes = report(cases, "native_phases")
    layer, layer_bytes = report(cases, "layer24_replay")
    require(fresh.stdout == phase_bytes and render.sha(phase_bytes) == PHASES and
            phases["numeric_valid"] is False, "native phase report")
    require(render.sha(layer_bytes) == RESIDUALS and layer["native_numeric_valid"] is False and
            layer["history_sha256"] == qa.digest(runs/"d5-sequential-512/sequential.json"),
            "residual intervention report")
    sample, _ = report(cases, "generation_replay")
    return dict(ordered_sha256=ordered, phase_sha256=PHASES, layer24_sha256=RESIDUALS,
                sampling=sampled(sample, runs, revision), native_f32_within_tolerance=False)


def check(home, revision):
    rows = ET.parse(home/"acceptance/lab/ctest.xml").findall("testcase")
    return crosscheck(home/"evidence/runs", rows, revision)
