#!/usr/bin/env python3
"""Audit the position of D5 errors on the pinned 13-token greedy history. No inference."""
from argparse import ArgumentParser
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_f32_witness as witness
from check_f32_witness import double, interventions, native_long, need, sequential
import resume_accounting as accounts
import resume_reference as ref

DOCUMENTS = dict(native="d5-native-512/comparison.json", double="d5-double-512/double.json",
                 sequential="d5-sequential-512/sequential.json", uncached="d5-ordered-512/uncached.json",
                 cached="d5-ordered-512/cached.json")
INDEX_PATH = "dc076eb/long/full512.json"
PERIOD, A, B = 13, 11, 12
POSITIONS = range(512)
PAIR_ROWS = range(A, 512, PERIOD)
WIDTH = ref.ROW//4
ROUTES = ("uncached", "cached", "sequential")


def load(runs):
    sources = {name: accounts.read_document(runs/path, witness.PINS[name])
               for name, path in DOCUMENTS.items()}
    return sources, ref.index(runs/INDEX_PATH, "canonical-f32")


def cycle(ids):
    need(len(ids) == 512 and all(type(x) is int and 0 <= x < ref.VOCAB for x in ids), "input coverage")
    size = next(p for p in range(1, 513) if ids[p:] == ids[:-p])
    first = ids[:size]
    need(size == PERIOD and [i for i, token in enumerate(first) if token == 198] == [A, B],
         "unexpected period or paired token")
    return first


def baseline(files, full):
    n, d, seq = (files[key] for key in ("native", "double", "sequential"))
    native_long.verify(n)
    double.verify(d, n)
    sequential.verify(seq)
    for label in interventions.LABELS:
        interventions.check(files[label], n, label)
    g = seq["routes"]["greedy"]
    need(n["firmware_sha256"] == full["checkpoints_sha256"] and
         n["image_sha256"] == seq["image_sha256"] == full["image_sha256"] and
         n["input_ids"] == full["input_ids"] and n["generated_ids"] == full["generated_ids"] and
         n["uncached"]["ordered_sha256"] == g["ordered_sha256"], "different greedy histories")
    binding = n["validation"][sequential.GREEDY]
    need(seq["archives"][sequential.GREEDY] == [512, full["validation_sha256"], full["reference_sha256"]]
         == [binding[k] for k in ("positions", "raw_sha256", "reference_sha256")], "archive identity")
    for i, (step, raw, other) in enumerate(zip(g["steps"], full["steps"], n["uncached"]["steps"], strict=True)):
        need(i == raw["position"] and raw["input_id"] == step["input_id"] == n["input_ids"][i] and
             other["ordered_sha256"] == step["ordered_sha256"] and other["ordered"] == step["ordered"] and
             all(raw[k] == step["ordered"][k] for k in ("top1", "top2", "top1_f32le", "top2_f32le")),
             f"ordered history at {i}")
    return cycle(n["input_ids"])


def width(p, cached):
    # The prefill-5 capture stores no logits for p=0..3. Their hidden states are present.
    return WIDTH-(ref.VOCAB if cached and p < 4 else 0)


def stats(counts, rows, cached):
    indices = list(rows)
    return dict(positions=len(indices), elements=sum(width(p, cached) for p in indices),
                positions_outside=sum(counts[p] > 0 for p in indices), outside=sum(counts[p] for p in indices))


def focus(counts, rows, cached):
    indices = list(rows)
    return dict(all=stats(counts, indices, cached),
                first=stats(counts, (p for p in indices if p % PERIOD == A), cached),
                second=stats(counts, (p for p in indices if p % PERIOD == B), cached))


def profile(counts, cached):
    need(len(counts) == 512 and all(type(c) is int and 0 <= c <= width(p, cached)
                                  for p, c in enumerate(counts)), "invalid position counts")
    phases = [stats(counts, range(i, 512, PERIOD), cached) for i in range(PERIOD)]
    return dict(**stats(counts, POSITIONS, cached), by_phase={k: [part[k] for part in phases]
                                                           for k in phases[0]})


def paired(counts, omit=()):
    pairs = [p for p in PAIR_ROWS if p not in omit and p+1 not in omit]
    return dict(pairs=len(pairs), elements_each=len(pairs)*WIDTH, first=sum(counts[p] for p in pairs),
                second=sum(counts[p+1] for p in pairs), first_more=sum(counts[p] > counts[p+1] for p in pairs),
                equal=sum(counts[p] == counts[p+1] for p in pairs),
                second_more=sum(counts[p] < counts[p+1] for p in pairs))


def sensitivity(counts, cached):
    # Sort each route independently, descending count then ascending position.
    heavy = sorted(POSITIONS, key=lambda p: (-counts[p], p))[:2]
    return dict(excluded=[dict(position=p, outside=counts[p]) for p in heavy],
                paired_counts=[[counts[p], counts[p+1]] for p in PAIR_ROWS],
                remaining=focus(counts, (p for p in POSITIONS if p not in heavy), cached),
                pairs=paired(counts), remaining_pairs=paired(counts, heavy),
                blocks=[dict(start=i, **focus(counts, range(i, i+128), cached)) for i in range(0, 512, 128)])


def key(row):
    return witness.location(row)  # position, layer, field, channel


def register(table, coord, value, label):
    # Equality here is exact, including the sign of zero.
    need(table.setdefault(coord, value) == value, f"{label} changed at {coord}")


def exception_sets(files):
    n, d = files["native"], files["double"]
    seq = files["sequential"]["routes"]["greedy"]
    ordered, controls, points = {}, {}, {}
    for name in ROUTES:
        sequential_route = name == "sequential"
        section = seq if sequential_route else n[name]
        rows = section["exceptions"] if sequential_route else d[name]["disagreements"]
        indexed = {}
        for row in rows:
            coord = key(row)
            need(coord not in indexed, "duplicate exception")
            x, y = double.float32(row["native"]), double.float32(row["ordered"])
            need(abs(x-y) > 1e-4+1e-3*abs(y) and double.beyond(x, y), "not outside ordered tolerance")
            register(ordered, coord, struct.pack("<f", y), "ordered value")
            if not sequential_route:
                register(controls, coord, struct.pack("<dd", row["torch"], row["numpy"]), "double control")
            indexed[coord] = row
        points[name] = indexed
        totals = Counter(c[0] for c in indexed)
        need([totals[p] for p in POSITIONS] == [s["outside"] for s in section["steps"]], "exception totals")
        if not sequential_route:
            for step in section["steps"]:
                for tag in ("first", "worst", "max_abs"):
                    sample = step[tag]
                    if sample is not None and sample["ratio"] > 1:
                        other = indexed[key(sample)]
                        need((sample["native"], sample["ordered"]) == (other["native"], other["ordered"]),
                             "native witness differs from double report")
    common = Counter(c[0] for c in points["uncached"].keys() & points["cached"].keys())
    need([common[p] for p in POSITIONS] == n["common_outside_by_position"], "coordinate intersection")
    return points


def intersection(points):
    # Compare exactly the same input history and field coverage across all three invocations.
    sets = {name: {c for c in table if c[0] >= 4 or c[2] != "logits"} for name, table in points.items()}
    groups = {}
    for size in range(1, 4):
        for names in combinations(ROUTES, size):
            shared = set.intersection(*(sets[n] for n in names))
            groups["+".join(names)] = dict(outside=len(shared), first=sum(c[0] % PERIOD == A for c in shared),
                                           second=sum(c[0] % PERIOD == B for c in shared))
    return dict(elements=sum(width(p, True) for p in POSITIONS), intersections=groups,
                union=len(set.union(*sets.values())))


def point_profile(rows, cached):
    totals = Counter(x["position"] for x in rows)
    counts = [totals[p] for p in POSITIONS]
    result = profile(counts, cached)
    first = [x for x in rows if x["position"] % PERIOD == A]
    by_field = Counter(row["field"] for row in first)
    result["first_fields"] = {field: by_field[field] for field in sequential.FIELDS}
    result["first_hidden_layers"] = [sum(x["layer"] == i for x in first) for i in range(30)]
    return result, counts


def audit(files, full):
    tokens = baseline(files, full)
    points = exception_sets(files)
    original, controls, substitutions = {}, {}, {}
    per_field = {k: len(PAIR_ROWS)*v*(1 if k == "logits" else 30) for k, v in sequential.FIELDS.items()}
    need(sum(per_field.values()) == WIDTH*len(PAIR_ROWS), "phase field coverage")
    for name, table in points.items():
        item, counts = point_profile(list(table.values()), name == "cached")
        item.update(sensitivity(counts, name == "cached"))
        original[name] = item
    for name in double.BRANCHES:
        rows = files["double"][name]["exceptions"]
        controls[name], _ = point_profile(rows, name == "cached")
    for name, record in files["uncached"]["runs"].items():
        if name.startswith(("only_", "except_")):
            substitutions[name] = dict(ordered_ops=record["ordered"],
                                       **profile(record["outside_by_position"], False))
    return dict(schema="siant-d5-native-phases-1", diagnostic_only=True, numeric_valid=False,
                hardware_verified=False, precision="f32", periods_complete=512//PERIOD, phase_tokens=tokens,
                atol=1e-4, rtol=1e-3, first_phase=A, second_phase=B, input_positions=512, selections=508,
                exclusion_rule="per native route, two highest outside counts, lower position first on ties",
                first_field_elements=per_field, first_hidden_elements_per_layer=ref.BLOCK//4*len(PAIR_ROWS),
                native_to_ordered=original, common_domain=intersection(points),
                versus_double=controls, uncached_interventions=substitutions,
                archive_sha256={INDEX_PATH: ref.INDEX, **{p: witness.PINS[k] for k, p in DOCUMENTS.items()}})


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--runs", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(audit(*load(args.runs)), allow_nan=False, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, struct.error) as exc:
        sys.exit(f"native phase evidence rejected: {exc}")
