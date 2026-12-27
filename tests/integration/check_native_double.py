#!/usr/bin/env python3
"""Verify the pinned, portable double-precision diagnostic against D5.

Checks the reported witnesses and bounds. Only the numerical replay can
establish that the archived extrema really cover all evaluated elements.
"""
from argparse import ArgumentParser
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path
import struct

ORIGINAL = "3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85"
CONFIG = "1d556eab73b69c7f11f64c557a2f9c6f440bd4c6b89bb2584a6b498c92603843"
FIELDS = ("q", "q_rope", "k", "v", "heads", "h", "x", "logits")
BRANCHES = ("ordered", "cached", "uncached")


def need(ok, why):
    if not ok:
        raise ValueError(why)


def load(path, digest):
    need(not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= 4 << 20, "invalid report")
    raw = path.read_bytes()
    need(sha256(raw).hexdigest() == digest, f"changed {path.name}")
    return json.loads(raw)


def real(x):
    need(type(x) is float and math.isfinite(x), "non-finite or missing score")
    return x


def integer(x, limit):
    need(type(x) is int and 0 <= x < limit, "invalid index")
    return x


def beyond(x, y):
    a, b = Fraction(real(x)), Fraction(real(y))
    return 10000*abs(a-b) > 1+10*abs(b)


def float32(x):
    need(struct.unpack("<f", struct.pack("<f", real(x)))[0] == x, "not an exact binary32")
    return x


def location(row, meta, skip):
    p = integer(row["position"], 512)
    field = row["field"]
    need(field in FIELDS, "field name")
    j = integer(row["index"], meta["field_widths"][field])
    if field == "logits":
        need(p >= skip and row["layer"] is None, "unscored or mislabelled logit")
        offset = 97920 + j
    else:
        layer = integer(row["layer"], 30)
        if field in ("k", "v"):
            head, d = divmod(j, 64)
            local = 1152 + head*128 + (64 if field == "v" else 0) + d
        else:
            local = {"q": 0, "q_rope": 576, "heads": 1536, "h": 2112, "x": 2688}[field]+j
        offset = layer*3264 + local
    need(integer(row["offset"], 147072) == offset, "coordinate disagreement")
    return p, offset


def exceptions(rows, meta, skip, radius, disagreements=False):
    indexed = {}
    for row in rows:
        key = location(row, meta, skip)
        need(key not in indexed, "duplicate witness")
        a, b = real(row["torch"]), real(row["numpy"])
        need(abs(a-b) <= radius, "double controls")
        if disagreements:
            x, y = float32(row["native"]), float32(row["ordered"])
            need(beyond(x, y), "not a native disagreement")
        else:
            x = float32(row["value"])
            need(beyond(x, a) and beyond(x, b), "not outside both controls")
        indexed[key] = row
    return indexed


def audit_points(name, part, meta, radius, ordered=None):
    skip = 4 if name == "cached" else 0
    bad = exceptions(part["exceptions"], meta, skip, radius)
    fields = Counter(row["field"] for row in bad.values())
    need(part["compared"] == 512*147072-skip*49152 and part["outside"] == len(bad)
         and part["outside_by_field"] == {k: fields[k] for k in FIELDS}
         and part["positions_outside"] == len({p for p, _ in bad}), "exception accounting")
    worst = part["worst"]
    def ratio(row):
        return abs(row["value"]-row["torch"])/(1e-4+1e-3*abs(row["torch"]))
    need(bool(bad), "missing original exception set")
    limit = max(bad.values(), key=ratio)
    need(worst == dict(position=limit["position"], offset=limit["offset"], actual=limit["value"],
                       double=limit["torch"], ratio=ratio(limit)), "incorrect worst point")
    if name == "ordered":
        return bad
    points = exceptions(part["disagreements"], meta, skip, radius, disagreements=True)
    original = meta[name]
    need(len(points) == original["outside"], "native disagreement count")
    counts = Counter((row["position"], row["field"]) for row in points.values())
    for p, old in enumerate(original["steps"]):
        for field, n in old["outside_by_field"].items():
            need(n == counts[p, field], "native disagreement by position and field")
    closer = Counter()
    for key, row in points.items():
        x, y = row["native"], row["ordered"]
        d = abs(x-row["torch"])-abs(y-row["torch"])
        e = abs(x-row["numpy"])-abs(y-row["numpy"])
        need((d > 0) == (e > 0) and (d < 0) == (e < 0), "different distance orderings")
        closer["native_closer" if d < 0 else "ordered_closer" if d > 0 else "equal_distance"] += 1
        for value, table in ((x,bad),(y,ordered)):
            for field in ("torch","numpy"):
                need(beyond(value, row[field]) == (key in table), "exception lists differ")
                if key in table:
                    need(table[key]["value"] == value and table[key][field] == row[field], "witness changed")
    need(part["original_exceptions"] == dict(outside=len(points), native_closer=closer["native_closer"],
         ordered_closer=closer["ordered_closer"], equal_distance=closer["equal_distance"]), "distance totals")
    return points


def rank_row(row, expected, reference, token, pos):
    need(integer(row["position"],512) == pos, "missing rank row")
    winners = [integer(row[k],49152) for k in ("winner","runner_up","third")]
    need(winners == [reference[k] for k in ("winner","runner_up","third")]
         and len(set(winners)) == 3 and winners[:2] == [expected["top1"], expected["top2"]]
         and winners[0] == token, "rank or chosen token")
    scores = [real(x) for x in row["scores"]]
    need(scores == reference["scores"] and len(scores) == 3, "reference changed")
    a, b, c = scores
    first, second = a-b, b-c
    value, target = row["max_values"]
    bound = abs(float32(value)-real(target))
    need(bound == real(row["max_error"]) and bound >= 0, "maximum residual")
    at = integer(row["max_index"],49152)
    if at in winners:
        need(scores[winners.index(at)] == target, "inconsistent maximum reference score")
    for k, score in enumerate(scores[:2],1):
        current, = struct.unpack("<f", bytes.fromhex(expected[f"top{k}_f32le"]))
        need(abs(current-score) <= bound and (at != winners[k-1] or current == value), "rank residual")
    need(real(row["lead"]) == first and real(row["second_lead"]) == second
         and row["top1_match"] is row["top2_match"] is True, "reported ranks")
    need(real(row["slack"]) == first-2*bound > 0 and
         real(row["pair_slack"]) == min(first,second)-2*bound > 0, "insufficient rank margin")


def ranks(report, name, meta):
    rows = report["ranks"][name]
    ref = report["ranks"]["ordered"]
    part = report[name]
    need(len(rows) == 508 and all(type(part[k]) is int and part[k] == 508 for k in
         ("selections","equal_top1","equal_top2","certified_winners","certified_pairs")), "selection totals")
    for p, row in enumerate(rows,4):
        old = meta["uncached" if name == "ordered" else name]["steps"][p]
        proof = old["ordered" if name == "ordered" else "native"]
        rank_row(row, proof, ref[p-4], meta["generated_ids"][p-4], p)
    need(part["tightest"] == min(rows,key=lambda x:x["slack"]) and
         part["weakest_pair"] == min(rows,key=lambda x:x["pair_slack"]) and
         part["max_logit_position"] == max(rows,key=lambda x:x["max_error"])
         and part["max_logits"] >= part["max_logit_position"]["max_error"], "incorrect rank summary")


def verify(report, meta):
    need(report["schema"] == "siant-double-diagnostic-v1" and report["diagnostic_only"] is True
         and report["measured_hardware"] is report["original_numeric_valid"] is meta["numeric_valid"] is False
         and report["original_sha256"] == ORIGINAL and report["firmware_sha256"] == meta["firmware_sha256"]
         and report["cpu_threads"] == 1 and report["atol"] == meta["atol"] == 1e-4
         and report["rtol"] == meta["rtol"] == 1e-3, "scope or threshold")
    need(report["input_history"] == "fixed_original_greedy"
         and report["reference"] == "unconverted_bf16_to_torch_double"
         and report["crosscheck"] == "converted_f32_to_numpy_double"
         and report["agreement"] == "same_outside_masks_distance_signs_and_bound_conclusions"
         and report["images"] == dict(config=CONFIG, weights=meta["weights_sha256"], converted=meta["image_sha256"])
         and report["libraries"] == {k:meta[k] for k in ("numpy","torch","transformers")}, "reference inputs")
    ctl = report["controls"]
    radius = real(ctl["max_absolute"])
    need(ctl["elements"] == 512*147072 and 0 <= radius <= 1e-9 and 0 <= ctl["worst_position"] < 512
         and set(report["ranks"]) == set(BRANCHES), "control envelope")
    for label in ("torch_sha256", "numpy_sha256"):
        need(len(ctl[label]) == 64 and bytes.fromhex(ctl[label]).hex() == ctl[label], "invalid control SHA")
    ordered = None
    for name in BRANCHES:
        ranks(report, name, meta)
        rows = audit_points(name, report[name], meta, radius, ordered)
        if name == "ordered":
            ordered = rows
            continue
        original = meta[name]["disjoint_witness"]
        witness = report["witness"]
        need(all(original[k] == witness[k] for k in ("field","layer","index","position","ordered"))
             and witness[name] == original["native"], "different disjoint witness")
        z = rows[37, 28*3264+2112+199]
        need((z["native"],z["ordered"],z["torch"]) == (witness[name],witness["ordered"],witness["binary64"]),
             "different double witness")


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--check", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    report = load(args.check, args.sha256)
    verify(report, load(args.native, ORIGINAL))
    print(json.dumps(dict(checked=True, original_numeric_valid=False, diagnostic_only=True,
                          outside={k:report[k]["outside"] for k in BRANCHES},
                          minimum_pair_slack={k:report[k]["weakest_pair"]["pair_slack"] for k in BRANCHES})))


if __name__ == "__main__":
    main()
