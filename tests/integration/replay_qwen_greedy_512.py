#!/usr/bin/env python3
"""Replay one pinned Qwen text archive on a current Linux build. No retained raw logits."""
import argparse
import ast
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_qwen_greedy_512 as gate
from siant_image import canonical, checked_open, file_digest, read_json, require


def encode_manifest(doc):
    # Match the generator's insertion order, escaping, separators and final LF.
    return (json.dumps(doc, allow_nan=False, separators=(",", ":"))+"\n").encode()


def encode_reference(doc):
    return (canonical(doc)+"\n").encode()


def check_build(build):
    require(type(build) is dict and build.keys() == {"revision", "type", "compiler"} and
            all(type(v) is str and v.strip() for v in build.values()), "incomplete build identity")


def checked_record(trace, data, precision, length):
    docs = {k: read_json(raw) for k, raw in data.items()}
    gate.validate(trace, data, docs, precision, length, gate.EOS)
    check_build(trace["build"])
    manifest = docs["manifest.json"]
    require(data["manifest.json"] == encode_manifest(manifest), "original manifest encoding")
    require(trace["positions"] == length and trace["stop_reason"] == "max_new_tokens",
            "expected the complete default-EOS history")
    return trace, data, manifest


def archive(path, digest, precision, length):
    with checked_open(path/"reference.json", limit=1 << 20) as stream:
        raw = stream.read()
    require(gate.sha(raw) == digest, "untrusted reference.json")
    trace = read_json(raw)
    require(raw == encode_reference(trace), "unexpected reference encoding")
    data, _ = gate.metadata(path)
    return checked_record(trace, data, precision, length)


def compare(original, replay):
    old, raw, manifest = original
    new, current, observed = replay
    for key in ("result.json", "layout.json"):
        require(raw[key] == current[key], f"cross-build change in {key}")
    # Take only the measured build from the new manifest. Reconstruct the
    # expected bytes from the trusted record; never drop the entire digest map.
    build = observed["build"]
    changed = encode_manifest(dict(manifest, build=build))
    require(changed == current["manifest.json"], "cross-build change outside manifest.build")
    hashes = {**old["run_sha256"], "manifest.json": gate.sha(changed)}
    expected = dict(old, build=build, run_sha256=hashes)
    require(encode_reference(new) == encode_reference(expected), "cross-build change in reference.json")


def runtime(generator):
    """Read the build literal as data; do not import code from the build directory."""
    module = generator.with_name("siant_qwen.py")
    with checked_open(module, limit=1 << 20) as src:
        raw = src.read()
    entries = [stmt.value for stmt in ast.parse(raw).body if isinstance(stmt, ast.Assign)
               and any(isinstance(v, ast.Name) and v.id == "BUILD" for v in stmt.targets)]
    require(len(entries) == 1, "expected one generator BUILD")
    build = ast.literal_eval(entries[0])
    check_build(build)
    files = {module.name: gate.sha(raw)}
    for item in (generator, generator.with_name("siant-qwen-prefix-engine"),
                 generator.with_name("siant_qwen_layer.py"), generator.with_name("siant_image.py")):
        files[item.name] = file_digest(item, item.stat().st_size)
    return build, files


@contextmanager
def quiet_stdout():
    # Popen inherits fd 1, so redirecting only Python's sys.stdout would leak
    # the generator's complete ID list. Keep error diagnostics on stderr.
    sys.stdout.flush()
    previous = os.dup(1)
    try:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), 1)
            yield
            sys.stdout.flush()
    finally:
        os.dup2(previous, 1)
        os.close(previous)


def replay(args):
    length = 8 if args.short else 512
    original = archive(args.archive, args.sha256, args.precision, length)
    # Avoid a long simulator run when the original weights have not been installed.
    for name, (size, _) in gate.budget.PINS.items():
        require((args.source/name).stat().st_size == size, f"source size: {name}")
    generator = args.generator.resolve(strict=True)
    build, hashes = runtime(generator)

    from qwen_greedy_512 import compact_session, run_experiment
    # The original generator is mandatory. No precomputed --run or --no-eos path.
    with compact_session() as commands, TemporaryDirectory(prefix="siant-qwen-") as folder:
        with quiet_stdout():
            report, data = run_experiment(args, commands, Path(folder))
        actual = checked_record(report, data, args.precision, length)
        require(runtime(generator) == (build, hashes) and report["build"] == build, "generator build drift")
        compare(original, actual)
        commands.check()
    trusted = original[0]
    keys = ("precision", "positions", "selections", "fed_back_tokens", "last_selection_fed_back",
            "last_generated_id", "stop_reason", "eos_id", "elements", "differing_binary32", "requests",
            "logits_sha256", "native_comparison", "state_comparison", "measured_hardware", "v01_loadable")
    return dict(schema="siant-qwen-greedy-replay-1", archive_valid=True, recomputed=True,
                raw_logits_checked=True, cross_build_match=True, archive_build=trusted["build"],
                archive_reference_sha256=args.sha256, archive_manifest_sha256=trusted["run_sha256"]["manifest.json"],
                build=build, runtime_sha256=hashes, reference_sha256=gate.sha(encode_reference(report)),
                run_sha256=report["run_sha256"], **{k: report[k] for k in keys})


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--precision", required=True, choices=gate.IMAGES)
    for name in ("source", "stack", "generator", "archive"):
        cli.add_argument("--"+name, type=Path, required=True)
    cli.add_argument("--sha256", required=True, help="trusted archive/reference.json SHA-256")
    cli.add_argument("--short", action="store_true", help="8-position control only")
    cli.set_defaults(run=None, no_eos=False)
    print(canonical(replay(cli.parse_args())))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, IndexError, OverflowError, SyntaxError,
            FloatingPointError, subprocess.SubprocessError) as exc:
        sys.exit(f"Qwen greedy replay rejected: {exc}")
