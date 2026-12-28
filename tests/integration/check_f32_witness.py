#!/usr/bin/env python3
"""Join the pinned D5 first disagreement across short, long and sequential diagnostics."""
from argparse import ArgumentParser
from fractions import Fraction
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "simulator")]
import check_native_double as double
import check_ordered_capture as interventions
import check_sequential_native as sequential
import native_long
import quality_audit_assets as lock
from quality_audit_assets import need

PINS = {
    "quality": lock.REPORTS["canonical"],
    "rounding": "70d9ce57e51adaccebedccebcf59023c0b3cabaef2eafa412870dd87cf255c19",
    "trace": "054a7f369c5f40079031f5165ddb031897a740dabd6e381fed8cca4c897d8fb2",
    "residual": "76ded1266fbf3f7413a9886ad36e4efbc0b46d507890acd99dac588683b16f41",
    "operations": "0ef33ef6b50c071af86454ef9c1a2523cb14f903796c7f5a19e5ca5bdaea4c85",
    "native": double.ORIGINAL,
    "double": "95d8d02c0994d8a6a0d2bceac1c853415a787a17ea44643a07e53783a8649447",
    "sequential": "3eadc8d5a80125450fe7b7085412517f45c01ae9c7b715924c34118a27dbc5d8",
    "uncached": "640c4fc7dea2ac61b9c2c95082cc393c2422c21eb54d4b9b6d60b83ef50c8722",
    "cached": "055f0ecaaabf6e442d70b8eba4787d9f27ffd57e7519c6a8c55feda81898febd",
}
FIELDS = ("position", "layer", "field", "index")
MATCH = (*FIELDS, "actual", "reference", "allowed", "absolute_error")
FIRST = (0, 12, "x", 116)
OFFSET = 12*3264 + 2688 + 116
SHORT_IDS = lock.PROMPT + [7042, 30]


def pick(row, keys):
    return {k: row[k] for k in keys}


def location(row):
    return tuple(row[k] for k in FIELDS)


def first_position(records):
    selected = [r for r in records if r["position"] == 0]
    indexed = {location(r): r for r in selected}
    need(len(indexed) == len(selected), "duplicate position-zero exception")
    return indexed


def exact_split(row):
    denominator = 1 << double.integer(row["denominator_power"], 256)
    terms = {k: Fraction(int(v), denominator) for k, v in row["numerators"].items()}
    inherited = terms["residual_input"] + terms["projection_input"]
    local = sum(terms.values()) - inherited
    delta = Fraction(row["actual"]) - Fraction(row["reference"])
    need(row["terms"] == {k: float(v) for k, v in terms.items()} and
         inherited + local == delta and (float(inherited), float(local), float(delta)) ==
         (row["inherited"], row["local"], row["delta"]), "residual accounting")
    a, b, x, y = (Fraction(row[k]) for k in ("eager_residual", "ordered_residual", "eager_dot", "ordered_dot"))
    need(a-b == terms["residual_input"] and Fraction(row["actual"])-a-x == terms["eager_add_rounding"]
         and b+y-Fraction(row["reference"]) == terms["ordered_add_rounding_subtracted"] and
         x-y == terms["projection_input"] + terms["eager_dot_rounding"] + terms["ordered_dot_rounding_subtracted"],
         "residual and dot contributions")
    need(row["same_input_delta"] == row["actual"] - row["ordered_on_eager_inputs"] and
         abs(local) < row["allowed"] < abs(inherited) and
         abs(row["same_input_delta"]) <= row["allowed"], "last projection diagnostic")


def short_evidence(files):
    q, r, t, p, ops = (files[k] for k in ("quality", "rounding", "trace", "residual", "operations"))
    source = q["source_check"]
    need(q["prompt_ids"] + q["forced_ids"] == SHORT_IDS and
         all(x["input_ids"] == SHORT_IDS for x in (source, r, t, p, ops)), "short inputs")
    need(p["trace_sha256"] == ops["trace_sha256"] == PINS["trace"] and
         p["numeric_valid"] is t["numeric_valid"] is ops["numeric_valid"] is source["numeric_valid"] is False
         and t["ordered_matches_simulator"] and ops["diagnostic_only"], "short evidence identity")
    diffs = t["differences"]
    need(len(diffs) == len(p["differences"]) == t["comparison"]["outside"] == 20 and
         len({location(x) for x in diffs}) == 20, "short count")
    for trace, residual in zip(diffs, p["differences"], strict=True):
        need(pick(trace, MATCH) == pick(residual, MATCH) and
             trace["input_id"] == residual["input_id"] == SHORT_IDS[trace["position"]] and
             trace["producer"]["compute_batch"] == residual["compute_batch"], "residual join")
        a, b = double.float32(trace["actual"]), double.float32(trace["reference"])
        need(trace["absolute_error"] == abs(a-b) and trace["allowed"] == 1e-4 + 1e-3*abs(b)
             and double.beyond(a, b), "ordered tolerance")
        exact_split(residual)
    first = diffs[0]
    need(location(first) == FIRST and first["head"] is None and first["quantization_scale"] is None,
         "residual coordinate")
    producer = first["producer"]
    batches = [producer[k + "_batch"] for k in ("compute", "reserve", "store", "flush")]
    need((producer["tensor"], producer["stage"], producer["operation"]) ==
         ("model.layers.12.x", "ffn_residual", "ADD") and
         batches == [20789, 20790, 20791, 20792] == [x["batch"] for x in producer["transactions"]]
         and producer["offset_bytes"] == 116*4 and t["batch_count"] == 409689, "producer stages")
    comparisons = r["comparisons"]
    original = ops["variants"][0]
    need(all(pick(w, MATCH) == pick(first, MATCH) for w in (
         source["first_mismatch"], source["steps"][0]["first_mismatch"], r["first_example"],
         t["comparison"]["first_outside"], original["first_outside"])) and
         t["comparison"] == comparisons["native_eager_to_ordered"] and
         not original["changed"] and original["outside"] == 20, "short first disagreement")
    need(original["first_bit_difference"]["position"] == 0 and
         location(original["first_bit_difference"]) == (0, 0, "q", 0) and
         not double.beyond(original["first_bit_difference"]["actual"], original["first_bit_difference"]["reference"]),
         "first differing bit vs tolerance")
    return first


def high_precision(files, first):
    d, rounding = files["double"], files["rounding"]
    point = d["ordered"]["exceptions"][0]
    need(location(point) == FIRST and point["offset"] == OFFSET and point["value"] == first["reference"]
         and first["fp64"] == rounding["first_example"]["fp64"] == point["numpy"], "FP64 coordinate")
    full = first_position(files["trace"]["differences"])
    need(len(full) == 19, "short position-zero count")
    for key in ("cached", "uncached"):
        witnesses = first_position(d[key]["disagreements"])
        expected = {k for k in full if key != "cached" or k[2] != "logits"}
        need(witnesses.keys() == expected, "FP64 coverage")
        for loc, w in witnesses.items():
            t = full[loc]
            need((w["native"], w["ordered"], w["numpy"]) == (t["actual"], t["reference"], t["fp64"]) and
                 abs(w["numpy"] - w["torch"]) <= d["controls"]["max_absolute"], "FP64 value join")
        need(witnesses[FIRST]["offset"] == OFFSET and witnesses[FIRST]["torch"] == point["torch"],
             "FP64 flat offset")
    comparisons = rounding["comparisons"]
    ordered = comparisons["ordered_to_fp64"]["first_outside"]
    blas = comparisons["change_linear_only"]["first_outside"]
    need(location(ordered) == location(blas) == FIRST and
         ordered["reference"] == point["numpy"] and ordered["actual"] == first["reference"] and
         ordered["allowed"] == 1e-4 + 1e-3*abs(point["numpy"]) and
         blas["actual"] == rounding["first_example"]["blas"] and blas["reference"] == first["reference"] and
         [comparisons[k]["outside"] for k in ("ordered_to_fp64", "native_eager_to_fp64",
          "blas_to_fp64", "change_linear_only")] == [35, 0, 9, 15], "changed comparison direction")
    sequential_value = files["sequential"]["routes"]["short"]["first"]["native"]
    diagnostics = {}
    for implementation in ("numpy", "torch"):
        ref = point[implementation]
        need(double.beyond(first["reference"], ref) and not double.beyond(first["actual"], ref),
             "FP64 interpretation")
        diagnostics[implementation] = dict(value=ref, allowed=1e-4 + 1e-3*abs(ref),
                                            full_native_abs=abs(first["actual"]-ref),
                                            sequential_native_abs=abs(sequential_value-ref),
                                            ordered_abs=abs(first["reference"]-ref))
    return diagnostics


def routes(files, first):
    n, s = files["native"], files["sequential"]
    seq = s["routes"]
    full = n["control_2"]["steps"][0]
    short = seq["short"]["steps"][0]
    raw = files["trace"]["validation_sha256"]
    need(raw == n["validation"][seq["short"]["archive"]]["raw_sha256"] ==
         s["archives"][seq["short"]["archive"]][1] and
         n["uncached"]["ordered_sha256"] == seq["greedy"]["ordered_sha256"] and
         n["control_2"]["ordered_sha256"] == seq["short"]["ordered_sha256"], "archive join")
    for name, validation in n["validation"].items():
        need(s["archives"][name] == [validation[k] for k in ("positions", "raw_sha256", "reference_sha256")],
             "archive join")
    need(n["input_ids"] == [x["input_id"] for x in seq["greedy"]["steps"]] and
         n["input_ids"][:5] == SHORT_IDS[:5] and n["input_ids"][5] != SHORT_IDS[5] and
         all([x["input_id"] for x in seq[k]["steps"][:7]] == SHORT_IDS
             for k in ("short", "forced", "forced_uncached")), "input history")
    q = files["quality"]["source_check"]
    for side, source, label in (("native", "greedy", "eager"), ("ordered", "reference_greedy", "ordered")):
        rank = full[side]
        need(first["greedy"][label] == q["steps"][0][source] ==
             dict(id=rank["top1"], margin=rank["gap"]), "short rank join")
    need(q["first_mismatch"]["reference_top2"] == first["greedy"]["ordered"], "reference margin")
    last_only = files["residual"]["differences"][0]["ordered_on_eager_inputs"]
    need(last_only == seq["short"]["first"]["native"] != first["actual"] and
         full["native_sha256"] != short["native_sha256"], "distinct same-value observations")
    full_points = first_position(files["trace"]["differences"])
    for name, route in seq.items():
        observed = first_position(route["exceptions"])
        shared = set(observed) & set(full_points)
        count = sum(observed[k]["native"] == full_points[k]["actual"] for k in shared)
        cached = name != "forced_uncached"
        need(all(observed[k]["ordered"] == full_points[k]["reference"] for k in shared) and
             (len(observed), len(shared), count) == ((25, 19, 0) if cached else (19, 19, 19)),
             "same coordinates across schedules")
    result = {}
    for name in ("control_2", "control_1", "uncached", "cached", *seq):
        item = seq[name] if name in seq else n[name]
        row, step = item["first"], item["steps"][0]
        tokenwise = name in seq and name != "forced_uncached"
        actual = last_only if tokenwise else first["actual"]
        flush = first["producer"]["flush_batch"] if len(item["steps"]) == 7 else 9248
        need(location(row) == FIRST and step["input_id"] == 504 and item["numeric_valid"] is False and
             (row["native"], row["ordered"], row["absolute_error"], row["allowed"]) ==
             (actual, first["reference"], abs(actual-first["reference"]), first["allowed"]) and
             double.beyond(actual, row["ordered"]), "first coordinate or value")
        need(row["layer_producer_batch"] == flush, "layer commit batch")
        need(step["ordered"] == full["ordered"], "ordered top two")
        if name == "cached":
            need(step["native"] is None and step["elements"] == 97920 and
                 n["cached_shape"]["missing_logits"] == [0, 1, 2, 3], "uncaptured logits")
            shape = "5+507x1"
        else:
            expected = short if tokenwise else full
            need(all(step[k] == expected[k] for k in ("ordered_sha256", "native_sha256", "native")),
                 "position-zero row identity")
            shape = f"{len(item['steps'])}x1" if tokenwise else f"1x{len(item['steps'])}"
        result[name] = dict(shape=shape, threads=item.get("cpu_threads", 1), native=actual,
                            use_cache=tokenwise or name == "cached",
                            input_prefix=[x["input_id"] for x in item["steps"][:7]],
                            absolute_error=row["absolute_error"], layer_commit=flush,
                            native_gap=step["native"]["gap"] if step["native"] else None,
                            outside=item["outside"], elements=item["elements"])
    return result


def changed_arithmetic(files, first):
    n, ops = files["native"], files["operations"]
    original, linear, aligned = (ops["variants"][i] for i in (0, 1, 5))
    need(original["actual_sha256"] == n["control_2"]["native_sha256"] and
         original["ordered_sha256"] == aligned["actual_sha256"] == n["control_2"]["ordered_sha256"] and
         ops["native_restored"] is ops["aligned_bitwise"] is True and linear["changed"] == ["linear"] and
         linear["outside"] == 0 < linear["differing_binary32"] and aligned["differing_binary32"] == 0,
         "short intervention identity")
    for mode in ("cached", "uncached"):
        runs = files[mode]["runs"]
        for key in ("native", "restored"):
            need(runs[key]["first_outside"] == dict(index=OFFSET, position=0, observed=first["actual"],
                                                    reference=first["reference"]) and
                 runs[key]["outside"] == n[mode]["outside"] and runs[key]["ordered"] == [],
                 "native intervention control")
        need(runs["ordered"]["differing"] == runs["ordered"]["outside"] == 0 and
             runs["ordered"]["first_outside"] is None, "ordered diagnostic only")
    return dict(diagnostic_only=True, seven_blas=files["rounding"]["first_example"]["blas"],
                seven_ordered_linear_outside=linear["outside"],
                uncached_ordered_linear_outside=files["uncached"]["runs"]["only_linear"]["outside"],
                all_ordered_differing=aligned["differing_binary32"])


def verify(files):
    q, n, s = files["quality"], files["native"], files["sequential"]
    need(all(files[k]["revision"] == lock.REVISION for k in
             ("quality", "trace", "rounding", "residual", "operations", "native", "sequential")) and
         q["results"]["f32"]["image_sha256"] == files["trace"]["image_sha256"] ==
         n["image_sha256"] == s["image_sha256"] == lock.WEIGHTS["f32"], "source or image")
    for doc in [q["source_check"]] + [v for k, v in files.items() if k not in ("quality", "residual")]:
        need((doc["atol"], doc["rtol"]) == (1e-4, 1e-3), "tolerance contract")
    first = short_evidence(files)
    diagnostics = high_precision(files, first)
    observations = routes(files, first)
    changes = changed_arithmetic(files, first)
    residual = files["residual"]["differences"][0]
    return dict(schema="siant-f32-first-witness-v1", diagnostic_only=True, measured_hardware=False,
                numeric_valid=False, revision=lock.REVISION, atol=1e-4, rtol=1e-3,
                first=pick(first, (*MATCH, "head", "quantization_scale", "input_id", "greedy")),
                flat_offset=OFFSET, short_producer=pick(first["producer"], ("tensor", "operation", "node",
                "compute_batch", "reserve_batch", "store_batch", "flush_batch")), routes=observations,
                fp64=diagnostics, last_projection=pick(residual, ("columns", "inherited", "local",
                "ordered_on_eager_inputs", "same_input_delta", "eager_residual", "ordered_residual",
                "eager_dot", "ordered_dot", "terms")), interventions=changes)



def mutations(files):
    # Exercise semantic links after loading the frozen bytes. Never write to an input path.
    first = files["trace"]["differences"][0]
    cases = [
        ("native/atol", .001, "tolerance contract"),
        ("quality/results/f32/image_sha256", lock.WEIGHTS["row4"], "source or image"),
        ("trace/differences/0/head", 1, "residual coordinate"),
        ("trace/differences/0/producer/flush_batch", 9248, "producer stages"),
        ("residual/differences/19/compute_batch", 20789, "residual join"),
        ("residual/differences/0/numerators/residual_input", "0", "residual accounting"),
        ("residual/differences/0/eager_dot", 0., "residual and dot contributions"),
        ("rounding/first_example/fp64", first["actual"], "FP64 coordinate"),
        ("double/cached/disagreements/0/offset", 116, "FP64 flat offset"),
        ("double/uncached/disagreements/0/numpy", first["actual"], "FP64 value join"),
        ("sequential/routes/forced/steps/5/input_id", 260, "input history"),
        ("native/control_2/steps/0/native/gap", 0., "short rank join"),
        ("native/cached/steps/0/native", first["greedy"]["eager"], "uncaptured logits"),
        ("sequential/routes/short/first/native", first["actual"], "distinct same-value observations"),
        ("sequential/routes/greedy/exceptions/0/native", first["actual"], "same coordinates across schedules"),
        ("sequential/routes/forced/first/layer_producer_batch", 20792, "layer commit batch"),
        ("operations/variants/1/differing_binary32", 0, "short intervention identity"),
        ("uncached/runs/restored/first_outside/index", 116, "native intervention control"),
        ("cached/runs/ordered/outside", 1, "ordered diagnostic only"),
    ]
    for path, value, reason in cases:
        parts, target = path.split("/"), files
        for part in parts[:-1]:
            target = target[int(part) if isinstance(target, list) else part]
        old = target[parts[-1]]
        target[parts[-1]] = value
        try:
            verify(files)
        except ValueError as error:
            need(str(error) == reason, f"wrong failure at {path}: {error}")
        else:
            raise ValueError("accepted changed witness: " + path)
        finally:
            target[parts[-1]] = old
    return len(cases)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--numeric", required=True, type=Path, help="seven-position numeric diagnostics directory")
    parser.add_argument("--ordered", required=True, type=Path, help="directory with cached.json and uncached.json")
    for key in ("native", "double", "sequential"):
        parser.add_argument("--" + key, type=Path, required=True, help=key + " report file")
    args = parser.parse_args()
    paths = {k: args.numeric / (k + ".json") for k in ("quality", "rounding", "trace", "residual", "operations")}
    paths.update({k: args.ordered / (k + ".json") for k in interventions.LABELS})
    paths.update(native=args.native, double=args.double, sequential=args.sequential)
    files = {k: json.loads(lock.locked(paths[k], digest, 2 << 20)) for k, digest in PINS.items()}
    native_long.verify(files["native"])
    double.verify(files["double"], files["native"])
    sequential.verify(files["sequential"])
    for mode in interventions.LABELS:
        interventions.check(files[mode], files["native"], mode)
    result = verify(files)
    result["mutations_rejected"] = mutations(files)
    result["input_sha256"] = PINS
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
