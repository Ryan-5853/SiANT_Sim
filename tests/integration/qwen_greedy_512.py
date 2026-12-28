#!/usr/bin/env python3
"""Verify bounded Qwen3.5 text generation against an independent, self-fed CPU run."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]/"tools/experiments")]
import qwen_feedback_cpu as cpu
from check_qwen_greedy_512 import (EOS, PROMPT, VOCAB, ROW_BYTES, identity, limits, metadata,
                                   options, sha, validate)
from siant_image import canonical, checked_open, require
from decoder_suite import compact_session, publish


def select(logits):
    require(logits.dtype == np.float32 and logits.shape == (VOCAB,) and
            np.isfinite(logits).all(), "invalid reference logits")
    first = int(logits.argmax())
    rest = logits.copy()
    rest[first] = -np.inf
    second = int(rest.argmax())
    return first, second


def generate(decoder, length, eos, compare, check):
    """No supplied path. The comparator is a sink, never a source of input IDs."""
    inputs, outputs, rows = [], [], []
    digest = hashlib.sha256()
    first_eight = None
    for p in range(length):
        check()
        token = PROMPT[p] if p < len(PROMPT) else outputs[-1]
        inputs.append(token)
        logits = decoder.step(token)
        best, runner = select(logits)
        raw = logits.astype("<f4", copy=False).tobytes()
        digest.update(raw)
        if p == 7:
            first_eight = digest.hexdigest()
        rows.append(dict(position=p, top1=best, top2=runner, logits_sha256=sha(raw),
                         top2_values_f32le=logits[[best, runner]].astype("<f4").tobytes().hex()))
        compare(p, raw)
        if p >= len(PROMPT)-1:
            outputs.append(best)
            if best == eos:
                break
    n = len(inputs)
    require(n == decoder.past and inputs == PROMPT+outputs[:-1], "reference feedback")
    return dict(input_ids=inputs, generated_ids=outputs, positions=n, selections=len(outputs),
                fed_back_tokens=len(outputs)-1, last_selection_fed_back=False, last_generated_id=outputs[-1],
                stop_reason="eos" if outputs[-1] == eos else "max_new_tokens", steps=rows,
                logits_sha256=digest.hexdigest(), first_eight_logits_sha256=first_eight,
                cpu_only_state=decoder.state_hashes())


def compare_row(p, got, expected):
    require(len(got) == len(expected), f"missing or truncated logits at position {p}")
    if got != expected:
        diff = np.frombuffer(got, "<u4") != np.frombuffer(expected, "<u4")
        index = int(diff.argmax())
        a = 4*index
        raise ValueError(f"logits mismatch at position {p}, ID {index}: "
                         f"simulator={got[a:a+4].hex()} CPU={expected[a:a+4].hex()} (F32LE), "
                         f"{int(diff.sum())} differing words in the first differing row")


def verify(run, source, precision, length, eos, check):
    decoder = cpu.Decoder(cpu.load(source, precision, check), length)
    # Generate from the five IDs, comparing raw words as we go. Read the simulator
    # token history and its claimed digest only *after* the independent trajectory.
    with checked_open(run/"logits.bin", limit=ROW_BYTES*length) as raw:
        def sink(position, predicted):
            compare_row(position, raw.read(ROW_BYTES), predicted)

        trace = generate(decoder, length, eos, sink, check)
        require(not raw.read(1), "extra simulator logits")
    data, docs = metadata(run)
    manifest, result = docs["manifest.json"], docs["result.json"]
    report = dict(**identity(precision), numpy=np.__version__, build=manifest["build"],
                  requests=result["device"]["requests"], limits=manifest["limits"],
                  run_sha256={k: sha(raw) for k, raw in data.items()},
                  max_new_tokens=length-len(PROMPT)+1, eos_id=eos, elements=trace["positions"]*VOCAB, **trace)
    validate(report, data, docs, precision, length, eos)
    return report, data


def run_experiment(args, commands, tmp):
    length = 8 if args.short else 512
    eos = None if args.no_eos else EOS
    run = args.run
    if args.generator:
        run = tmp/"simulator"
        cmd = [args.generator.resolve(), "--stack", args.stack.resolve(), "--context", str(length),
               "--ddr-bytes", str(limits(length, args.precision)["ddr_bytes"]),
               "--max-new-tokens", str(length-len(PROMPT)+1), "--projection", "group", "--save-logits",
               "--prompt-ids", ",".join(map(str, PROMPT)), "--output", run]
        if args.no_eos:
            cmd.append("--no-eos")
        commands.run(cmd, timeout=14400)
    return verify(run, args.source, args.precision, length, eos, commands.check)


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True, help="pinned original model source directory")
    options(cli)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument("--generator", type=Path, help="siant-qwen-generate from a Linux build")
    source.add_argument("--run", type=Path, help="read-only existing group run with logits.bin")
    cli.add_argument("--stack", type=Path, help="corresponding quantized decoder for --generator")
    cli.add_argument("--output", type=Path, required=True, help="new compact archive directory")
    args = cli.parse_args()
    if bool(args.generator) != bool(args.stack):
        cli.error("supply --stack exactly when using --generator")
    require(not os.path.lexists(args.output), "output already exists")
    with compact_session() as commands, TemporaryDirectory(dir=args.output.parent) as work:
        tmp = Path(work)
        report, data = run_experiment(args, commands, tmp)
        staged = tmp/"archive"
        staged.mkdir()
        data["reference.json"] = (canonical(report)+"\n").encode()
        for name, raw in data.items():
            (staged/name).write_bytes(raw)
        commands.check()
        publish(staged, args.output)
    summary = {k: report[k] for k in ("precision", "positions", "selections", "fed_back_tokens",
               "last_generated_id", "stop_reason", "elements", "differing_binary32", "logits_sha256")}
    print(canonical(dict(**summary, reference_sha256=sha(data["reference.json"]))))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, FloatingPointError, subprocess.SubprocessError) as exc:
        sys.exit(f"Qwen greedy verification failed: {exc}")
