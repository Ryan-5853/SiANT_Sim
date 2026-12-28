#!/usr/bin/env python3
"""Verify all 512 layer-0 attention queries from the two frozen SmolLM2 trajectories."""
from argparse import ArgumentParser
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_quantized_attention as old
from check_quantized_attention import BLOCK, COUNT, DIM, fields, image, lock, need

# Existing four-position probe stdout including LF, documented in quantized-attention.md.
FOUR = {
    "w8a8": "9941f389d1d3f2d1a5770666012792b3a860b60a6424629fecfb0724dcaccd3c",
    "w4a8": "4f743de3e3b75020871a7c81a946aebaf22a9bdbe5922ab2c800bfc42b471edf",
}


def original_view(obs):
    need(obs.get("schema") == "siant-attention-all-probe-1", "expected all-query probe")
    selected = obs.get("selections")
    need(type(selected) is list and len(selected) == COUNT, "expected exactly 512 queries")
    return dict(obs, schema="siant-attention-probe-1", selections=[selected[i] for i in old.POSITIONS])


def verify_query(pos, query, history):
    """Apply the same ordered arithmetic to one causal prefix without another FP64 pass."""
    where = f"layer 0 position {pos}"
    fields(query, dict(position=pos), ("q_f32le", "q_rope_f32le", "heads_f32le", "blocks"), where)
    blocks = query["blocks"]
    need(type(blocks) is list and len(blocks) == 1+pos//BLOCK, where+" block count")
    for i, block in enumerate(blocks):
        first = i*BLOCK
        location = where+f" block {i}"
        fields(block, dict(first=first, count=min(BLOCK, pos+1-first), fresh=i == 0),
               ("states_f32le", "coordinates"), location)
        coords = block["coordinates"]
        need(type(coords) is list and len(coords) == 9, location+" coordinates")
        for h, coord in enumerate(coords):
            fields(coord, old.coordinate(pos, i, h), (), location+f" head {h}")
    row = history[pos]
    rotated = old.rotate(row.q, row.rope_table)
    old.verify_vector(query, "q_f32le", row.q, where, DIM)
    old.verify_vector(query, "q_rope_f32le", rotated, where, DIM)
    states, heads = old.online(rotated, history[:pos+1])
    for i, (block, state) in enumerate(zip(blocks, states, strict=True)):
        batches = [c["batch"] for c in block["coordinates"][::3]]
        location = where+f" block {i} node batches {batches}"
        old.verify_vector(block, "states_f32le", state, location, DIM+2)
    old.verify_vector(query, "heads_f32le", heads, where, DIM)


def aggregate(precision, ids, rows, selections):
    """Bind each complete query to its image and visible KV prefix; retain no raw vectors."""
    context = dict(precision=precision, image_sha256=image.DIGESTS[precision])
    prefix = sha256(lock.canonical(context)+b"\n")
    total = sha256()
    records = []
    for pos, (token, row, query) in enumerate(zip(ids, rows, selections, strict=True)):
        prefix.update(lock.canonical([token, row])+b"\n")
        current = prefix.copy()
        current.update(lock.canonical(query)+b"\n")
        total.update(current.digest())
        # Emitted only after every vector matched byte-for-byte, including signed zeros.
        records.append(dict(position=pos, input_id=token, batches=row["batches"],
                            att_steps=9*len(query["blocks"]), att_ends=9, max_abs_ordered=0.,
                            sha256=current.hexdigest()))
    return records, total.hexdigest()


def compare(obs, precision, ids, history):
    # The prior verifier checks all header fields, all KV/table rows, and exactly four
    # complete queries with independent FP64 diagnostics. Preserve its original source.
    sample = original_view(obs)
    report = old.compare(sample, precision, ids, history)
    wire = json.dumps(sample, separators=(",", ":"), allow_nan=False).encode()+b"\n"
    need(sha256(wire).hexdigest() == FOUR[precision], "four-query stdout changed")
    for pos, query in enumerate(obs["selections"]):
        if pos not in old.POSITIONS:
            verify_query(pos, query, history)
    records, digest = aggregate(precision, ids, obs["rows"], obs["selections"])
    steps = sum(r["att_steps"] for r in records)
    ends = sum(r["att_ends"] for r in records)
    need((steps, ends) == (report["att_steps"], report["att_ends"]), "incomplete attention coverage")
    report.update(checked_states=steps, checked_heads=ends,
                  checked_binary32=COUNT*10*DIM+steps*(DIM+2)+ends*3*DIM,
                  four_stdout_sha256=FOUR[precision], fp64_samples=report.pop("selections"),
                  positions=records, positions_sha256=digest)
    return report


def progress(*message):
    print(datetime.now(timezone.utc).isoformat(timespec="seconds"), *message, file=sys.stderr, flush=True)


def check(args, precision, plans):
    key = f"canonical-{precision}-paired"
    source = plans["cases"][key]
    ids = old.stream_timing.evidence(args.timing/"sources", key, plans)["input_ids"]
    wire = "".join(f"{i}\n" for i in ids).encode("ascii")
    progress(precision, "start, stdin SHA-256", sha256(wire).hexdigest())
    folder = args.models/precision
    history = old.history(folder/"manifest.json", precision, ids)
    raw = subprocess.check_output([args.probe, "smollm2", precision, folder/"weights.bin"], input=wire)
    report = compare(image.read_json(raw), precision, ids, history)
    report.update(manifest_sha256=lock.MANIFESTS[precision[:2]], weights_sha256=source["image_sha256"],
                  trajectory_sha256=source["vintage_host_sha256"], input_ids_sha256=source["steady"]["input_ids_sha256"],
                  probe_stdin_sha256=sha256(wire).hexdigest(), probe_stdout_sha256=sha256(raw).hexdigest())
    progress(precision, "complete, positions SHA-256", report["positions_sha256"])
    return report


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", type=Path, required=True, help="93efa2f097d5 with w8a8/ and w4a8/")
    parser.add_argument("--timing", type=Path, required=True, help="f5277be/timing with sources/")
    parser.add_argument("--probe", type=Path, required=True, help="siant-attention-all-probe executable")
    args = parser.parse_args()
    try:
        args.models = args.models.resolve(strict=True)
        args.probe = args.probe.resolve(strict=True)
        plans = old.stream_timing.read(args.timing/"sources/plans.json", old.PLANS)
        binary = image.file_digest(args.probe, args.probe.stat().st_size)
        cases = [check(args, p, plans) for p in ("w8a8", "w4a8")]
        files = [Path(p) for p in (__file__, old.__file__, old.scalar.__file__)]
        report = dict(schema="siant-quantized-attention-all-1", model_id=image.MODEL, revision=image.REVISION,
                      scope="embedding-through-layer0-heads", nodes=4, schedule="paired", norm_policy="stream",
                      layer=0, positions=COUNT, kv_block=BLOCK, query_heads=9, kv_heads=3, dim=DIM,
                      plans_sha256=old.PLANS, probe_sha256=binary,
                      reference_sha256={p.name: sha256(p.read_bytes()).hexdigest() for p in files},
                      ordered_bitwise_equal=True, measured_hardware=False, cases=cases)
        print(lock.canonical(report).decode())
    except (OSError, ValueError, OverflowError, subprocess.CalledProcessError, struct.error) as exc:
        parser.exit(1, f"all-query attention check failed: {exc}\n")


if __name__ == "__main__":
    main()
