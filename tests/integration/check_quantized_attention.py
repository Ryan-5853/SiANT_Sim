#!/usr/bin/env python3
"""Check a paired SmolLM2 layer-0 attention trace from pinned weights and a recorded prefix."""
from argparse import ArgumentParser
from hashlib import sha256
import math
from pathlib import Path
import struct
import subprocess
import sys
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]/"tools/experiments")]
import check_quantized_projection as scalar
from check_quantized_projection import f32, image, lock, need, fields, packed, expf, same_hex
from board_sensitivity import PLANS
import stream_timing

POSITIONS = (1, 127, 128, 511)
COUNT, BLOCK, DIM = 512, 128, 64
K = scalar.LAYER+"self_attn.k_proj.weight"
V = scalar.LAYER+"self_attn.v_proj.weight"


class Row(NamedTuple):
    q: list
    k_raw: list
    k_rope: list
    v: list
    rope_table: list


def angles(position):
    result = []
    for j in range(32):
        theta = position * math.pow(100000, -j/32)
        result.extend((f32(math.cos(theta)), f32(math.sin(theta))))
    return result


def rotate(x, table):
    need(len(x) and len(x) % DIM == 0 and len(table) == DIM, "RoPE shape")
    out = [0.]*len(x)
    for base in range(0, len(x), DIM):
        for j in range(32):
            u, v = x[base+j], x[base+j+32]
            c, s = table[2*j:2*j+2]
            out[base+j] = f32(f32(u*c)-f32(v*s))
            out[base+j+32] = f32(f32(u*s)+f32(v*c))
    return out


def history(manifest, precision, ids):
    kind = precision[:2]
    lock.locked(manifest, lock.MANIFESTS[kind])
    spec = image.load_manifest(manifest)
    need(spec["precision"] == precision and spec["image"]["sha256"] == lock.WEIGHTS[kind],
         "different image")
    with image.checked_open(manifest.parent/"weights.bin", size=spec["image"]["bytes"]) as weights:
        layer = scalar.Layer(weights, spec["tensors"])
        scales = layer.vector(image.EMBED+".scale")
        norm = layer.vector(scalar.LAYER+"input_layernorm.weight")
        # Only the unrotated layer-0 projections are position independent.
        cache, rows = {}, []
        for pos, token in enumerate(ids):
            if token not in cache:
                _, code = layer.row(image.EMBED, token)
                need(scales[token] > 0, "embedding scale")
                x = scalar.norm([f32(v*scales[token]) for v in code], norm)
                cache[token] = tuple(layer.project(key, x) for key in (scalar.Q, K, V))
            query, raw, values = cache[token]
            table = angles(pos)
            rows.append(Row(query, raw, rotate(raw, table), values, table))
        return rows


def online(query, rows):
    """One ordered binary32 recurrence per head. Snapshot every block boundary."""
    need(rows and len(query) == 9*DIM and all(len(r.k_rope) == len(r.v) == 3*DIM for r in rows),
         "attention input shape")
    states = [[] for _ in range(0, len(rows), BLOCK)]
    heads = []
    for head in range(9):
        q = query[head*DIM:(head+1)*DIM]
        start = head//3*DIM
        for i, row in enumerate(rows):
            dot = 0.
            for j, value in enumerate(q):
                dot = f32(dot + f32(value*row.k_rope[start+j]))
            score = f32(dot / 8)
            v = row.v[start:start+DIM]
            if i == 0:
                maximum, mass, z = score, 1., v
            else:
                high = max(maximum, score)
                a, b = expf(f32(maximum-high)), expf(f32(score-high))
                maximum, mass = high, f32(f32(a*mass)+b)
                z = [f32(f32(a*old)+f32(b*new)) for old, new in zip(z, v, strict=True)]
            if (i+1) % BLOCK == 0 or i+1 == len(rows):
                states[i//BLOCK].extend((maximum, mass, *z))
        heads.extend(f32(value/mass) for value in z)
    return states, heads


def direct64(rows, *, relative):
    """Full-prefix softmax, independent of the online max/sum recurrence and blocks."""
    need(rows, "empty attention history")
    position = len(rows)-1
    last = rows[-1]
    query = last.q if relative else rotate(last.q, last.rope_table)
    if relative:
        # R(p)q dot R(i)k = R(p-i)q dot k. No stored table or rotated K enters this path.
        phases = [[delta*10**(-5*j/32) for j in range(32)] for delta in range(position+1)]
    result, residual = [], 0.
    for head in range(9):
        q = query[head*DIM:(head+1)*DIM]
        start = (head*3//9)*DIM
        scores = []
        for i, row in enumerate(rows):
            if relative:
                k = row.k_raw[start:start+DIM]
                theta = phases[position-i]
                dot = math.fsum(
                    math.cos(t)*(q[j]*k[j] + q[j+32]*k[j+32])
                    + math.sin(t)*(q[j]*k[j+32] - q[j+32]*k[j])
                    for j, t in enumerate(theta))
            else:
                dot = math.fsum(q[j]*row.k_rope[start+j] for j in range(DIM))
            scores.append(dot/math.sqrt(DIM))
        high = max(scores)
        numerators = [math.exp(x-high) for x in scores]
        denominator = math.fsum(numerators)
        weights = [x/denominator for x in numerators]
        residual = max(residual, abs(math.fsum(weights)-1.))
        result.extend(math.fsum(w*row.v[start+j] for w, row in zip(weights, rows, strict=True))
                      for j in range(DIM))
    return result, residual


def diagnostic(rows, heads, relative):
    values, residual = direct64(rows, relative=relative)
    errors = [abs(x-y) for x, y in zip(heads, values, strict=True)]
    i = errors.index(max(errors))
    return dict(max_abs=errors[i], head=i//DIM, lane=i%DIM, ordered=heads[i], fp64=values[i],
                max_softmax_sum_error=residual)


# Per-position work batches of the paired, four-node stream plan.
def work_batches(pos):
    return 132 + 9*(pos//BLOCK)


def coordinate(pos, block, head):
    count, kv = 1+pos//BLOCK, head//3
    index = 2+head%3
    return dict(head=head, kv_head=kv, node=kv, batch=117+(3+3*count)*kv+3*block,
                instruction=index, end_instruction=index+3 if block+1 == count else None)


def verify_vector(obj, field, values, where, stride):
    raw = packed("f", values)
    try:
        same_hex(obj[field], raw, where+" "+field, 4)
    except ValueError as exc:
        # Report the head and column within the head for a bit mismatch.
        actual = obj[field]
        if type(actual) is str and len(actual) == 2*len(raw):
            expected = raw.hex()
            i = next(i for i, c in enumerate(actual) if c != expected[i])//8
            if field == "rope_table_f32le":
                pair = "sin" if i%2 else "cos"
                raise ValueError(f"{exc}, pair {i//2} {pair}") from exc
            raise ValueError(f"{exc}, head {i//stride} lane {i%stride}") from exc
        raise
    return raw


def selection(obs, pos, history):
    where = f"layer 0 position {pos}"
    fields(obs, dict(position=pos), ("q_f32le", "q_rope_f32le", "heads_f32le", "blocks"), where)
    rows = history[:pos+1]
    q = rows[-1].q
    rotated = rotate(q, rows[-1].rope_table)
    states, heads = online(rotated, rows)
    digests = {}
    for name, vector in (("q", q), ("q_rope", rotated), ("heads", heads)):
        raw = verify_vector(obs, name+"_f32le", vector, where, DIM)
        digests[name] = sha256(raw).hexdigest()
    blocks = obs["blocks"]
    need(type(blocks) is list and len(blocks) == len(states), where+" block count")
    ranges = []
    state_digest = sha256()
    for i, (block, expected) in enumerate(zip(blocks, states, strict=True)):
        first = i*BLOCK
        count = min(BLOCK, pos+1-first)
        location = where+f" block {i}"
        fields(block, dict(first=first, count=count, fresh=i == 0),
               ("states_f32le", "coordinates"), location)
        coords = block["coordinates"]
        need(type(coords) is list and len(coords) == 9, location+" coordinate count")
        for head, coord in enumerate(coords):
            fields(coord, coordinate(pos, i, head), (), location+f" head {head}")
        state_digest.update(verify_vector(block, "states_f32le", expected, location, DIM+2))
        ranges.append(dict(first=first, count=count, node_batches=[c["batch"] for c in coords[::3]]))
    digests["states"] = state_digest.hexdigest()
    return dict(position=pos, blocks=ranges, sha256=digests,
                direct_fp64=diagnostic(rows, heads, False), relative_angle_fp64=diagnostic(rows, heads, True))


def compare(obs, precision, ids, rows):
    batches = sum(work_batches(p) for p in range(COUNT))
    fixed = dict(schema="siant-attention-probe-1", scope="embedding-through-layer0-heads",
                 model_id=image.MODEL, precision=precision, nodes=4, schedule="paired",
                 norm_policy="stream", layer=0, positions=COUNT, kv_block=BLOCK,
                 query_heads=9, kv_heads=3, dim=DIM, batches=batches,
                 att_steps=9*sum(p//BLOCK+1 for p in range(COUNT)), att_ends=COUNT*9)
    fields(obs, fixed, ("input_ids", "rows", "selections"), precision)
    need(lock.canonical(obs["input_ids"]) == lock.canonical(ids), "wrong 512-ID trajectory")
    need(type(obs["rows"]) is list and len(obs["rows"]) == COUNT, "wrong KV row count")
    tensors = ("k_raw", "k_rope", "v", "rope_table")
    hashes = {name: sha256() for name in tensors}
    for p, (row, expected) in enumerate(zip(obs["rows"], rows, strict=True)):
        location = f"layer 0 position {p}"
        fields(row, dict(position=p, batches=work_batches(p)), [k+"_f32le" for k in tensors], location)
        for key in tensors:
            raw = verify_vector(row, key+"_f32le", getattr(expected, key), location, DIM)
            hashes[key].update(raw)
    seen = obs["selections"]
    need(type(seen) is list and len(seen) == len(POSITIONS), "selection count")
    checks = [selection(s, p, rows) for s, p in zip(seen, POSITIONS, strict=True)]
    sampled = 9*sum(len(c["blocks"]) for c in checks)
    ends = 9*len(checks)
    elements = COUNT*10*DIM + sampled*(DIM+2) + ends*3*DIM
    return dict(precision=precision, batches=batches, att_steps=fixed["att_steps"], att_ends=fixed["att_ends"],
                checked_states=sampled, checked_heads=ends, checked_binary32=elements,
                rows_sha256={k: h.hexdigest() for k, h in hashes.items()}, selections=checks)


def check(args, precision, plans):
    key = f"canonical-{precision}-paired"
    source = plans["cases"][key]
    host = stream_timing.evidence(args.timing/"sources", key, plans)
    ids = host["input_ids"]
    wire = "".join(f"{token}\n" for token in ids).encode("ascii")
    folder = args.models/precision
    rows = history(folder/"manifest.json", precision, ids)
    result = subprocess.check_output([args.probe, "smollm2", precision, folder/"weights.bin"], input=wire)
    report = compare(image.read_json(result), precision, ids, rows)
    report.update(manifest_sha256=lock.MANIFESTS[precision[:2]], weights_sha256=source["image_sha256"],
                  trajectory_sha256=source["vintage_host_sha256"], input_ids_sha256=source["steady"]["input_ids_sha256"],
                  probe_stdin_sha256=sha256(wire).hexdigest(), probe_stdout_sha256=sha256(result).hexdigest())
    return report


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", type=Path, required=True, help="93efa2f097d5 with w8a8/ and w4a8/")
    parser.add_argument("--timing", type=Path, required=True, help="f5277be/timing with sources/")
    parser.add_argument("--probe", type=Path, required=True, help="siant-attention-probe executable")
    args = parser.parse_args()
    try:
        args.models = args.models.resolve(strict=True)
        args.probe = args.probe.resolve(strict=True)
        plans = stream_timing.read(args.timing/"sources/plans.json", PLANS)
        binary = image.file_digest(args.probe, args.probe.stat().st_size)
        cases = [check(args, p, plans) for p in ("w8a8", "w4a8")]
        report = dict(schema="siant-quantized-attention-1", model_id=image.MODEL, revision=image.REVISION,
                      scope="embedding-through-layer0-heads", nodes=4, schedule="paired", norm_policy="stream",
                      layer=0, positions=COUNT, kv_block=BLOCK, query_heads=9, kv_heads=3, dim=DIM,
                      plans_sha256=PLANS, probe_sha256=binary,
                      reference_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                      projection_sha256=sha256(Path(scalar.__file__).read_bytes()).hexdigest(),
                      ordered_bitwise_equal=True, measured_hardware=False, cases=cases)
        print(lock.canonical(report).decode())
    except (OSError, ValueError, OverflowError, subprocess.CalledProcessError, struct.error) as exc:
        parser.exit(1, f"quantized attention check failed: {exc}\n")


if __name__ == "__main__":
    main()
