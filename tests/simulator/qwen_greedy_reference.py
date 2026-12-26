#!/usr/bin/env python3
"""Compare generated tokens and all Qwen logits to the ordered CPU reference.
Inputs are the locked F32 snapshots and one siant-qwen-generate --save-logits run.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "reference"))
import qwen_quant as ref
from siant_image import checked_open, read_json, require

VOCAB = 248320


def metadata(path):
    with checked_open(path, limit=2 << 20) as stream:
        return read_json(stream.read())


def verify(directory, source):
    result = metadata(directory / "result.json")
    options = metadata(directory / "manifest.json")
    for key in ("model_id", "revision", "precision", "prompt_ids", "max_new_tokens",
                "eos_id", "execution", "sampling", "tile_cols", "interrupt"):
        require(result[key] == options[key], f"result disagrees with manifest at {key}")
    require(result["model_id"] == ref.MODEL and result["revision"] == ref.REV and
            result["status"] == "OK" and result["execution"] == "bounded" and
            result["sampling"] == "argmax-lowest-index" and result["logits_file"] == "logits.bin"
            and options["save_logits"] is True, "expected a bounded run with saved logits")
    sizes = result["positions"], result["max_new_tokens"]
    require(all(type(v) is int and 0 <= v <= 512 for v in sizes), "invalid length")
    positions, maximum = sizes
    prompt, inputs = result["prompt_ids"], result["input_ids"]
    generated, eos = result["generated_ids"], result["eos_id"]
    for ids in (prompt, inputs, generated, result["top1"]):
        require(type(ids) is list and all(type(t) is int and 0 <= t < VOCAB for t in ids),
                "invalid IDs")
    require(eos is None or type(eos) is int and 0 <= eos < VOCAB, "invalid EOS")
    require(prompt and inputs == prompt + generated[:-1] and positions == len(inputs)
            and positions == result["commits"] and len(prompt) + max(0, maximum - 1)
            <= options["limits"]["context"] <= 512, "invalid feedback length")
    require((maximum == len(generated) or generated and generated[-1] == eos)
            and len(generated) <= maximum and eos not in generated[:-1], "invalid EOS boundary")
    stop = "prefill_only" if not maximum else "eos" if generated[-1] == eos else "max_new_tokens"
    require(result["stop_reason"] == stop, "invalid stop reason")
    size = positions * VOCAB * 4
    with checked_open(directory / "logits.bin", size=size) as stream:
        data = stream.read()
    digest = hashlib.sha256(data).hexdigest()
    require(digest == result["logits_sha256"] and size == result["host_logits_read_bytes"],
            "invalid host read evidence")
    got = np.frombuffer(data, dtype="<f4").reshape(positions, VOCAB)
    require(np.isfinite(got).all(), "nonfinite logits")
    stack = ref.inventory(source)
    precision = result["precision"]
    tied = ref.weight_codes(ref.source(*stack[-1]), precision)
    # Prefill the entire claimed feedback prefix in the independent CPU
    # implementation. Causality means a forged token fails at its first
    # producing position, even when all later inputs depend on that token.
    x = tied[ref.EMBED][inputs].astype(ref.F) * tied[ref.EMBED + ".scale"][inputs, None]
    for binary, doc in stack[:-1]:
        weights = ref.weight_codes(ref.source(binary, doc), precision)
        x = ref.layer(x, weights, doc["layer_type"])[0]["expected_output"]
    norm = ref.rms(x, tied["model.norm.weight"])
    expected = ref.project(tied, ref.EMBED, norm, {})
    winners = expected.argmax(axis=1).tolist()
    mismatch = got.view("<u4") != expected.astype("<f4", copy=False).view("<u4")
    count = int(mismatch.sum())
    first = None
    if count:
        p, j = divmod(int(mismatch.argmax()), VOCAB)
        first = dict(position=p, index=j, actual=float(got[p, j]), expected=float(expected[p, j]))
    valid = not count and result["top1"] == winners and (not maximum or generated == winners[len(prompt)-1:])
    return dict(status="OK" if valid else "MISMATCH", schema_version="0.1", precision=precision,
                reference="ordered-binary32-cpu", f32_inventory_sha256=ref.INVENTORY,
                logits_sha256=digest, elements=expected.size, positions=positions, top1=winners,
                generated_ids=generated, mismatches=count, first_mismatch=first,
                max_abs_error=float(np.max(np.abs(got.astype("f8") - expected))),
                measured_hardware=False, v01_loadable=False)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--run", type=Path, required=True)
    cli.add_argument("--decoder", type=Path, required=True, help="pinned F32 snapshot directory")
    args = cli.parse_args()
    try:
        report = verify(args.run, args.decoder)
        print(json.dumps(report, sort_keys=True, allow_nan=False))
        sys.exit(0 if report["status"] == "OK" else 4)
    except (ValueError, OSError, KeyError, IndexError, TypeError, RecursionError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
