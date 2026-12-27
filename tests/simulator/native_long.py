#!/usr/bin/env python3
"""Recheck D5 summaries with the standard library. No model or framework imports."""
import argparse
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path
import struct

PROMPT = [504, 3575, 282, 4649, 314]
WIDTHS = dict(q=576, q_rope=576, k=192, v=192, heads=576, h=576, x=576, logits=49152)
PER_ROW = 147072
ORIGINAL = "ad690a5197995d1ac471d87cbcaa595edc8470b1af78598ec05bcb1fd011effd"
ORDERED = "f40262732a0984880b3c3e33d39673014515b45551097a944d8ed55772d5d2d1"
SCORES = {"cached": "92cd1521038088ce38857499f7856fc480c3a4982c95c2ad22a39bbc0af8b226",
          "uncached": "e100cc1eb65c991a47d50b6904db9efbcc525fa1df1a952fda57daa52da9ebcf"}


def check(condition, why):
    if not condition:
        raise ValueError(why)


def scalar(value):
    return type(value) is float and math.isfinite(value) and struct.unpack("<f", struct.pack("<f", value))[0] == value


def point(row, p, field=None, *, failed=False):
    check(row["position"] == p and row["field"] in WIDTHS and
          (field is None or row["field"] == field), "bad location")
    field = row["field"]
    index = row["index"]
    check(type(index) is int and 0 <= index < WIDTHS[field], "bad index")
    if field == "logits":
        check(row["layer"] is None, "logits have no layer")
    else:
        check(type(row["layer"]) is int and 0 <= row["layer"] < 30 and
              type(row["layer_producer_batch"]) is int and row["layer_producer_batch"] >= 0, "bad layer")
        if field in ("q", "q_rope", "k", "v", "heads"):
            check(divmod(index, 64) == (row["head"], row["lane"]), "bad head / lane")
    a, b = row["ordered"], row["native"]
    check(scalar(a) and scalar(b), "values must be exact finite binary32")
    delta, limit = abs(a-b), 0.0001+0.001*abs(a)
    check(row["absolute_error"] == delta and row["allowed"] == limit and row["ratio"] == delta/limit
          and (not failed or delta > limit), "wrong tolerance or failure")


def rank(r):
    x, y = [struct.unpack("<f", bytes.fromhex(r[f"top{i}_f32le"]))[0] for i in (1, 2)]
    check(all(type(r[k]) is int and 0 <= r[k] < 49152 for k in ("top1", "top2")) and
          r["top1"] != r["top2"] and math.isfinite(x) and math.isfinite(y) and
          r["gap"] == x-y >= 0 and (x > y or r["top1"] < r["top2"]), "wrong top two")


def counts(rows):
    return dict(elements=sum(r["elements"] for r in rows), outside=sum(r["outside"] for r in rows),
                positions_outside=sum(r["outside"] > 0 for r in rows),
                logits_outside=sum(r["outside_by_field"].get("logits", 0) for r in rows))


def verify_path(section, name, ids):
    rows = section["steps"]
    check(len(rows) == len(ids), "wrong input count")
    for p, (row, token) in enumerate(zip(rows, ids, strict=True)):
        omit = name == "cached" and p < 4
        outside = row["outside_by_field"]
        wanted = set(WIDTHS)-({"logits"} if omit else set())
        check(set(outside) == wanted and row["position"] == p and row["input_id"] == token and
              row["elements"] == PER_ROW-(49152 if omit else 0), "bad position or field coverage")
        check(all(type(n) is int and 0 <= n <= WIDTHS[k]*(1 if k == "logits" else 30)
                  for k, n in outside.items()) and row["outside"] == sum(outside.values()) and
              row["outside"] <= row["differing_binary32"] <= row["elements"], "bad numerical counts")
        check((row["outside"] == 0) == (row["first"] is None) == (row["worst"]["ratio"] <= 1),
              "bad failure flag")
        for tag in ("first", "worst", "max_abs"):
            if row[tag] is not None:
                point(row[tag], p, failed=(tag == "first"))
                key = row[tag]["field"]
                check(key in wanted and (row[tag]["ratio"] <= 1 or outside[key] > 0), "wrong failure field")
        rank(row["ordered"])
        check((row["native"] is None) == omit, "missing or invented logits")
        if not omit:
            rank(row["native"])
    summary = counts(rows)
    check(all(section[k] == v for k, v in summary.items()) and
          section["numeric_valid"] is (section["outside"] == 0) and
          sum(section["outside_by_layer"]) + section["logits_outside"] == section["outside"] and
          len(section["outside_by_layer"]) == 30, "wrong counters")
    check(section["first"] == next((r["first"] for r in rows if r["first"]), None) and
          section["max_abs"] == max((r["max_abs"] for r in rows), key=lambda p:p["absolute_error"]) and
          section["worst"] == max((r["worst"] for r in rows), key=lambda p:p["ratio"]), "bad extrema")
    check(set(section["fields"]) == set(WIDTHS), "missing field")
    for key, width in WIDTHS.items():
        field = section["fields"][key]
        selected = [r for r in rows if key in r["outside_by_field"]]
        check(field["elements"] == len(selected)*width*(1 if key == "logits" else 30) and
              field["outside"] == sum(r["outside_by_field"][key] for r in selected), "field counts")
        first = next((r["position"] for r in selected if r["outside_by_field"][key]), None)
        check((field["first"] is None) == (first is None), "wrong first failure")
        if first is not None:
            point(field["first"], first, key, failed=True)
        for tag in ("worst", "max_abs"):
            point(field[tag], field[tag]["position"], key)
    scored = [r for r in rows if r["native"] is not None]
    selected = rows[4:]
    for subset, n, equal in ((scored, "scored_positions", "top1_equal"),
                             (selected, "selections", "selection_matches")):
        check(section[n] == len(subset) and section[equal] ==
              sum(r["native"]["top1"] == r["ordered"]["top1"] for r in subset), "wrong top1 count")
    for side in ("ordered", "native"):
        best = min(selected, key=lambda r: r[side]["gap"])
        check(section[f"min_{side}_gap"] == dict(position=best["position"], **best[side]), "bad minimum gap")
    witness = section["disjoint_witness"]
    if witness:
        point(witness, witness["position"], failed=True)
        a, b = Fraction(witness["ordered"]), Fraction(witness["native"])
        gap = abs(a-b)-Fraction(2, 10000)-(abs(a)+abs(b))/1000
        check(gap > 0 and (witness["gap_numerator"], witness["gap_denominator"]) ==
              (gap.numerator, gap.denominator) and float(gap) == witness["gap"], "not disjoint")
    if name in SCORES:
        check(section["selection_logits_sha256"] == SCORES[name] and
              section["blocks"] == [dict(start=i, end=i+127, **counts(rows[i:i+128]))
                                    for i in range(0,512,128)] and
              section["boundary_indices"] == [0,4,5,6,127,128,255,256,383,384,510,511],
              "wrong teacher digest or block coverage")


def verify(report):
    check(report["schema"] == "siant-d5-native-long-1" and
          report["torch"] == "2.8.0+cpu" and report["transformers"] == "4.52.4" and
          report["cpu_threads"] == 1 and report["attention"] == "eager" and
          report["atol"] == 0.0001 and report["rtol"] == 0.001 and report["field_widths"] == WIDTHS and
          report["firmware_sha256"] == "8a83ae1a75569148a1673a5834dfe99f9e79f868eecd881ef452026391de68a8" and
          report["numeric_valid"] is report["uncached"]["numeric_valid"] and
          report["measured_hardware"] is False, "wrong baseline or hardware claim")
    check(report["uncached_shape"] == dict(inputs=[512], use_cache=False, logits=512) and
          report["cached_shape"] == dict(prefill=5, single_steps=507, use_cache=True, logits=508,
                                         missing_logits=[0,1,2,3]), "bad invocation shapes")
    for threads in (1, 2):
        key = f"control_{threads}"
        control = report[key]
        check(control["cpu_threads"] == threads and control["ordered_sha256"] == ORDERED and
              control["input_ids"] == PROMPT+[7042,30], "incorrect fixed control")
        verify_path(control, key, control["input_ids"])
    check(report["control_2"]["native_sha256"] == ORIGINAL and report["control_2"]["outside"] == 20,
          "original seven-position control changed")
    ids, choices = report["input_ids"], report["generated_ids"]
    check(len(ids) == 512 and len(choices) == 508 and all(type(t) is int and 0 < t < 49152 for t in ids+choices)
          and ids == PROMPT + choices[:-1], "invalid greedy feedback")
    for key in SCORES:
        verify_path(report[key], key, ids)
        check(all(r["ordered"]["top1"] == r["native"]["top1"] == t
                  for r, t in zip(report[key]["steps"][4:], choices, strict=True)), "different trajectory")
    for a, b, common in zip(report["uncached"]["steps"], report["cached"]["steps"],
                            report["common_outside_by_position"], strict=True):
        check(a["ordered"] == b["ordered"] and
              (a["position"] < 4 or a["ordered_sha256"] == b["ordered_sha256"]) and
              type(common) is int and 0 <= common <= sum(min(v, a["outside_by_field"][k])
                     for k,v in b["outside_by_field"].items()), "bad common-history comparison")


def mutations(report):
    changes = [
        (("rtol",), 0.01), (("control_2", "outside"), 19),
        (("generated_ids", -1), 0), (("input_ids", 511), True),
        (("uncached", "steps", 511, "input_id"), 49152),
        (("uncached", "steps", 510, "worst", "allowed"), 1),
        (("uncached", "steps", 128, "native", "gap"), -1),
        (("uncached", "steps", 255, "outside_by_field", "k"), 999999),
        (("uncached", "blocks", 3, "start"), 383),
        (("cached", "steps", 0, "native"), report["uncached"]["steps"][0]["native"]),
        (("cached", "steps", 384, "first"), None if report["cached"]["steps"][384]["first"]
         else report["cached"]["worst"]),
        (("cached", "steps", 256, "outside_by_field", "q"), True),
        (("cached", "steps", 127, "max_abs", "index"), -1),
        (("cached", "min_native_gap", "position"), 512),
        (("cached", "selection_logits_sha256"), "0"*64),
        (("common_outside_by_position", 511), -1)]
    for key in SCORES:
        if report[key]["disjoint_witness"]:
            changes.append(((key, "disjoint_witness", "gap_numerator"), 0))
    for path, value in changes:
        copy = deepcopy(report)
        node = copy
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        try:
            verify(copy)
        except ValueError:
            continue
        raise AssertionError(f"accepted damage at {path}")
    return len(changes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="trusted archive hash")
    parser.add_argument("--negative", action="store_true")
    args = parser.parse_args()
    with args.report.open("rb") as source:
        raw = source.read(8 << 20)
    check(len(raw) < (8 << 20) and sha256(raw).hexdigest() == args.sha256, "bad report hash")
    report = json.loads(raw)
    verify(report)
    if args.negative:
        print("corruptions rejected", mutations(report))
    print("checked two short controls and two 512-position routes")


if __name__ == "__main__":
    main()
