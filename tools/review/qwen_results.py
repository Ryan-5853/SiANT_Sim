"""Read and reconcile both compact 512-position Qwen text experiments on Linux.

No models or raw logits are loaded here. The underlying CPU comparisons and
generator binaries are measured by the lab jobs that produced the receipts.
"""
import math
from pathlib import Path
import re
import struct
import sys

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1]
sys.path[:0] = [str(SOURCE/"tests/integration"), str(SOURCE/"tests/simulator")]
import replay_qwen_greedy_512 as replay
import qwen_resources as resources

gate = replay.gate
require = gate.require
sha = gate.sha
ROOT = "7fe1345/qwen-greedy-512"
LANES = ("w8a8", "w4a8")
INPUTS = ("manifest.json", "result.json", "layout.json")
FILES = {f"{ROOT}/{p}/{name}" for p in LANES for name in (*INPUTS, "reference.json")}
REPORT_FIELDS = (
    "precision", "positions", "selections", "fed_back_tokens", "last_selection_fed_back",
    "last_generated_id", "stop_reason", "eos_id", "elements", "differing_binary32", "requests",
    "logits_sha256", "native_comparison", "state_comparison", "measured_hardware", "v01_loadable",
)
SCRIPTS = {"siant-qwen-generate": "apps/simulator/siant_qwen_generate.py",
           "siant_qwen_layer.py": "apps/simulator/siant_qwen_layer.py",
           "siant_image.py": "tools/models/siant_image.py"}
RUNTIME = SCRIPTS.keys() | {"siant_qwen.py", "siant-qwen-prefix-engine"}


def pins():
    items = {}
    for line in (HERE/"qwen.sha256").read_text("ascii").splitlines():
        value, sep, name = line.partition("  ")
        require(sep and re.fullmatch("[a-f0-9]{64}", value) and name in FILES and name not in items,
                "unexpected Qwen input")
        items[name] = value
    require(items.keys() == FILES, "incomplete Qwen inventory")
    return items


def period(ids):
    """Shortest repeating prefix with at least two cycles. Allow a partial final cycle."""
    for size in range(1, len(ids)//2+1):
        if ids[size:] == ids[:-size]:
            return size
    return None


def decode(row, token):
    a, b = struct.unpack("<ff", bytes.fromhex(row["top2_values_f32le"]))
    require(math.isfinite(a) and math.isfinite(b) and a >= b, "invalid scores")
    return dict(token=token, first=row["top1"], second=row["top2"], scores=[a, b],
                gap=a-b, sha=row["logits_sha256"], bits=row["top2_values_f32le"])


def record(runs, lane, read_file, trusted):
    base = f"{ROOT}/{lane}/"

    def read(name):
        raw = read_file(runs/(base+name))
        require(sha(raw) == trusted[base+name], "Qwen archive digest")
        return raw

    original = read("reference.json")
    trace = gate.read_json(original)
    require(replay.encode_reference(trace) == original, "noncanonical Qwen reference")
    data = {name: read(name) for name in INPUTS}
    _, _, manifest = replay.checked_record(trace, data, lane, 512)
    result, layout = (gate.read_json(data[k]) for k in INPUTS[1:])
    totals = resources.verify(manifest, result, layout)
    require(totals["requests"] == trace["requests"] and totals["objects"] == 607 and
            totals["fed_back_tokens"] == trace["fed_back_tokens"] == 507 and
            totals["selections"] == trace["selections"] == 508 and trace["elements"] == 127139840,
            "Qwen position or resource counts")
    return trace, manifest, dict(**totals, run_sha256=trace["run_sha256"]), sha(original)


def view(trace, totals, pin):
    rows = [decode(row, token) for row, token in zip(trace["steps"], trace["input_ids"], strict=True)]
    start = len(trace["prompt_ids"])-1
    narrowest = min(range(start, len(rows)), key=lambda i: rows[i]["gap"])
    return dict(rows=rows, period=period(trace["generated_ids"]), first_sample=start, closest=narrowest,
                unique_rows=len({r["sha"] for r in rows}), checked=trace["elements"], differing=trace["differing_binary32"],
                lane=trace["precision"], limits=trace["limits"], reference=pin, resources=totals,
                logits=trace["logits_sha256"], last=trace["last_generated_id"], eos=trace["eos_id"])


def collect(runs, read_file):
    trusted = pins()
    out = {}
    for lane in LANES:
        trace, _, totals, pin = record(runs, lane, read_file, trusted)
        out[lane] = view(trace, totals, pin)
    return out


def expect_replay(trace, manifest, pin, build, runtime, revision):
    replay.check_build(build)
    require(re.fullmatch("[0-9a-f]{40}", revision) and build["revision"] == revision[:12] and
            build["type"] == "Release", "unexpected Qwen build")
    require(isinstance(runtime, dict) and runtime.keys() == RUNTIME and
            all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in runtime.values()),
            "Qwen runtime inventory")
    for name, path in SCRIPTS.items():
        require(sha((SOURCE/path).read_bytes()) == runtime[name], f"Qwen runtime differs from {path}")
    # Reconstruct the complete expected trace for the new build, including
    # the changed manifest hash. The other two files must still match.
    # CTest logs sort JSON keys, while the generator keeps the original
    # insertion order inside manifest.build. Recreate those exact bytes.
    replay.check_build(manifest["build"])
    current = dict(manifest, build={key: build[key] for key in manifest["build"]})
    hashes = dict(trace["run_sha256"])
    hashes["manifest.json"] = sha(replay.encode_manifest(current))
    fresh = dict(trace, build=build, run_sha256=hashes)
    return dict(schema="siant-qwen-greedy-replay-1", archive_valid=True, recomputed=True,
                raw_logits_checked=True, cross_build_match=True, archive_build=trace["build"],
                archive_reference_sha256=pin, archive_manifest_sha256=trace["run_sha256"]["manifest.json"],
                build=build, runtime_sha256=runtime, reference_sha256=sha(replay.encode_reference(fresh)),
                run_sha256=hashes, **{key: trace[key] for key in REPORT_FIELDS})


def reconcile(original, archive, resources_report, live, revision):
    trace, manifest, totals, pin = original
    expected = dict(archive_valid=True, recomputed=False, raw_logits_checked=False, precision=trace["precision"],
                    positions=512, selections=508, stop_reason="max_new_tokens", archived_differing_binary32=0,
                    native_comparison=False, measured_hardware=False, v01_loadable=False)
    rebuilt = expect_replay(trace, manifest, pin, live["build"], live["runtime_sha256"], revision)
    for label, a, b in (("archive", archive, expected), ("resource", resources_report, totals),
                        ("replay", live, rebuilt)):
        require(gate.canonical(a) == gate.canonical(b), f"Qwen {label} receipt mismatch")
    return dict(reference=pin, replay=live["reference_sha256"], logits=trace["logits_sha256"],
                positions=trace["positions"], selections=trace["selections"], fed_back=trace["fed_back_tokens"],
                elements=trace["elements"], differing=trace["differing_binary32"], requests=trace["requests"],
                objects=totals["objects"], period=period(trace["generated_ids"]))


def receipts(runs, cases, revision, report, read_file):
    trusted = pins()
    checks = {}
    programs = []
    for lane in LANES:
        item = record(runs, lane, read_file, trusted)
        old, counters, current = (report(cases, key+lane)[0] for key in
                                  ("qwen_greedy_", "qwen_resources_", "qwen_greedy_replay_"))
        checks[lane] = reconcile(item, old, counters, current, revision)
        programs.append(dict(build=current["build"], runtime_sha256=current["runtime_sha256"]))
    require(gate.canonical(programs[0]) == gate.canonical(programs[1]), "different Qwen builds")
    return dict(lanes=checks, **programs[0], runtime_binaries_included=False, native_comparison=False,
                state_comparison=False, measured_hardware=False, v01_loadable=False)
