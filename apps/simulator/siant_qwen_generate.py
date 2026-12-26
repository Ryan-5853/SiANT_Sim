#!/usr/bin/env python3
"""Run the experimental Qwen3.5 bounded W8/W4 decoder on explicit token IDs.
No tokenizer, automatic BOS, oracle comparison, timing model or board access.
"""
import argparse
from pathlib import Path
import re
import sys

from siant_image import checked_open, require
from siant_qwen import BUILD, save
from siant_qwen_layer import (ENGINE, LIMITS, VOCAB, Failure, bounded_evidence,
                              digest, info, interrupted, parameters, resources, run_prefix)

EOS = 248044  # Locked revision, config.text_config.eos_token_id


def number(value):
    if not re.fullmatch(r"0|[1-9][0-9]{0,9}", value):
        raise argparse.ArgumentTypeError("expected a nonnegative decimal integer")
    return int(value)


def parse():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--stack", required=True, type=Path,
                        help="W8A8 or W4A8 snapshot directory, only weights are used")
    parser.add_argument("--prompt-ids", required=True,
                        help="one or more comma-separated decimal token IDs without whitespace")
    parser.add_argument("--max-new-tokens", type=number, default=1,
                        help="0 for prefill, default 1, final sampled token is not fed back")
    stops = parser.add_mutually_exclusive_group()
    stops.add_argument("--eos-id", type=number, default=EOS, help=f"stop on generated ID, default {EOS}")
    stops.add_argument("--no-eos", action="store_true", help="generate the entire requested length")
    parser.add_argument("--projection", choices=("tile", "group"), default="tile",
                        help="row scales and outputs per tile (default) or AXI group")
    parser.add_argument("--tile-cols", type=number, default=32, help="8/16/32/64/128, default 32")
    for key, limit in LIMITS.items():
        parser.add_argument("--" + key.replace("_", "-"), type=number, default=limit,
                            help=f"default and maximum {limit}")
    parser.add_argument("--interrupt", help="abort and retry one prompt position, POSITION:LAYER:SITE")
    parser.add_argument("--save-logits", action="store_true",
                        help="write [positions,248320] little-endian binary32, ~1 MB per position")
    parser.add_argument("--wire-log", action="store_true", help="record frames and extensions, large")
    parser.add_argument("--output", required=True, type=Path, help="new or empty directory")
    seen = set()
    for arg in sys.argv[1:]:
        name = arg.partition("=")[0]
        if name.startswith("--"):
            if name in seen:
                parser.error(f"repeated argument {name}")
            seen.add(name)
    return parser.parse_args()


def generate(args, out):
    require(re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:,(?:0|[1-9][0-9]{0,5}))*", args.prompt_ids),
            "invalid comma-separated prompt token IDs")
    prompt = list(map(int, args.prompt_ids.split(",")))
    eos = None if args.no_eos else args.eos_id
    require(max(prompt) < VOCAB and (eos is None or 0 <= eos < VOCAB), "ID outside vocabulary")
    upper = len(prompt) + max(0, args.max_new_tokens - 1)
    require(upper <= args.context <= LIMITS["context"], "prompt and feedback exceed context")
    layers = parameters(args.stack)
    precision = layers[0][0].get("precision", "f32")
    tile = args.tile_cols
    base = info("qwen-text-greedy", precision)
    base.update(prompt_ids=prompt, max_new_tokens=args.max_new_tokens, eos_id=eos,
                tile_cols=tile, execution="bounded", interrupt=args.interrupt,
                sampling="argmax-lowest-index", numeric_checked=False, numeric_valid=None)
    manifest = dict(base, build=BUILD, save_logits=args.save_logits,
                    images=[spec["image"] for spec, _, _ in layers])
    resources(manifest, args, tile, upper)
    fault = interrupted(args.interrupt, layers, tile, positions=len(prompt))
    argv = [ENGINE.with_name("siant-qwen-prefix-engine"), args.prompt_ids, str(tile),
            *fault, precision]
    option = (args.max_new_tokens, VOCAB if eos is None else eos, int(args.save_logits))
    result = run_prefix(out, manifest, layers, argv, generation=option)
    result.update(base, status="OK", logits_file=None, logits_sha256=None)
    bounded_evidence(out, result, args.wire_log)
    size = result["positions"] * VOCAB * 4
    if result["host_logits_read_bytes"] != size:
        raise Failure(5, "unexpected host logits read count")
    if args.save_logits:
        pending = out / "logits.partial"
        with checked_open(pending, size=size) as raw:
            result.update(logits_file="logits.bin", logits_sha256=digest(raw))
        pending.rename(out / "logits.bin")
    save(out / "result.json", result)
    print(f"{precision}, {result['positions']} positions, {result['stop_reason']}, "
          f"generated IDs {result['generated_ids']}")
    return 0


def main():
    args = parse()
    out = args.output
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        print("expected a new or empty output directory", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    try:
        return generate(args, out)
    except (Failure, ValueError, RecursionError, OSError) as error:
        code = error.code if isinstance(error, Failure) else 2
        status = {2: "CONFIG", 3: "NUMERIC", 5: "INTERNAL"}[code]
        save(out / "result.json", dict(status=status, numeric_checked=False, error=str(error)))
        print(error, file=sys.stderr)
        return code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except OSError as error:
        print(f"siant-qwen-generate: {error}", file=sys.stderr)
        raise SystemExit(5)
