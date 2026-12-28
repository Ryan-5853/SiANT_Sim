#!/usr/bin/env python3
"""Verify a pinned sequential report without PyTorch, model files or the raw archives.

This checks the recorded coordinates, counts, rank codes and continuity. Only a
replay with the source files can independently recover every activation.
"""
from argparse import ArgumentParser
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import struct

ROOT = Path(__file__).resolve().parents[2]
PREFIX = [504, 3575, 282, 4649, 314, 7042, 30]
FIELDS = dict(q=576, q_rope=576, k=192, v=192, heads=576, h=576, x=576, logits=49152)
SIZE = 147072
SHORT = "d4273f8/canonical/f32-forced/run"
GREEDY = "53155b3/greedy/canonical-f32/full"
FORCED = "d4273f8/contexts/canonical-f32/full"
ROUTES = dict(short=SHORT, greedy=GREEDY, forced=FORCED, forced_uncached=FORCED)


def need(test, reason):
    if not test:
        raise ValueError(reason)


def integer(value, limit):
    need(type(value) is int and 0 <= value < limit, "invalid position, ID or count")
    return value


def digest(value):
    need(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "invalid digest")


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def load(path, expected):
    need(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 8 << 20,
         "invalid report file")
    raw = path.read_bytes()
    need(sha256(raw).hexdigest() == expected, "report digest changed")
    result = json.loads(raw)
    need(raw == canonical(result)+b"\n", "expected canonical report")
    return result


def rank(row):
    codes = []
    for key in ("top1", "top2"):
        integer(row[key], FIELDS["logits"])
        code = row[key+"_f32le"]
        need(re.fullmatch("[0-9a-f]{8}", code), "bad score code")
        score = struct.unpack("<f", bytes.fromhex(code))[0]
        need(math.isfinite(score), "nonfinite score")
        codes.append(score)
    gap = codes[0]-codes[1]
    need(row["top1"] != row["top2"] and row["gap"] == gap and
         (gap > 0 or (gap == 0 and row["top1"] < row["top2"])), "incorrect top two")


def point(item, length, *, outside=True):
    p = integer(item["position"], length)
    key = item["field"]
    need(key in FIELDS, "unknown checkpoint field")
    index = integer(item["index"], FIELDS[key])
    if key == "logits":
        need(item["layer"] is None and "layer_producer_batch" not in item, "logit has a layer")
        layer = 30
    else:
        layer = integer(item["layer"], 30)
        need(integer(item["layer_producer_batch"], 1 << 63) > 0, "missing layer producer")
    if key in ("q", "q_rope", "k", "v", "heads"):
        need((item["head"], item["lane"]) == divmod(index, 64), "wrong head offset")
    x, y = item["ordered"], item["native"]
    for v in (x, y):
        need(type(v) is float and math.isfinite(v) and abs(v) <= 3.4028234663852886e38
             and struct.unpack("<f", struct.pack("<f", v))[0] == v, "not a finite binary32")
    error, allowed = abs(x-y), 0.0001+0.001*abs(x)
    need(item["absolute_error"] == error and item["allowed"] == allowed and
         item["ratio"] == error/allowed and (not outside or error > allowed),
         "threshold, difference or ratio changed")
    return p, layer, list(FIELDS).index(key), index


def separation(item):
    x, y = Fraction(item["ordered"]), Fraction(item["native"])
    return abs(x-y) - Fraction(2, 10000) - (abs(x)+abs(y))/1000


def witness(item, length):
    point(item, length)
    distance = separation(item)
    need(distance > 0 and item["gap"] == float(distance) and
         (item["gap_numerator"], item["gap_denominator"]) ==
         (distance.numerator, distance.denominator), "invalid disjoint intervals")


def history(name, route):
    n = 7 if name == "short" else 512
    cached = name != "forced_uncached"
    need(route["use_cache"] is cached and (route["calls"], route["chunk_size"]) ==
         ((n, 1) if cached else (1, n)), "unexpected forward schedule")
    raw = route["plain"]
    need(raw == route["observed"], "observation altered model outputs")
    for key in ("logits_sha256", "hidden_states_sha256"):
        digest(raw[key])
    if cached:
        digest(raw["kv_sha256"])
    else:
        need(raw["kv_sha256"] is None, "unexpected KV cache")
    ids, choices = raw["input_ids"], raw["generated_ids"]
    need(len(ids) == n and len(route["steps"]) == n and ids == [s["input_id"] for s in route["steps"]],
         "input history changed")
    for token in ids + choices:
        integer(token, 49152)
    if name == "greedy":
        need(len(choices) == 508 and ids == PREFIX[:5] + choices[:-1] and 0 not in choices[:-1]
             and route["selections"] == 508, "greedy feedback or EOS")
        for side in ("native", "ordered"):
            need(choices == [s[side]["top1"] for s in route["steps"][4:]], "greedy top1 differs")
        need(route["selection_matches"] == 508, "sampling count")
    else:
        need(ids[:7] == PREFIX and choices == [] and "selections" not in route, "wrong forced prefix")


def summary(steps):
    return dict(elements=len(steps)*SIZE, outside=sum(s["outside"] for s in steps),
                positions_outside=sum(s["outside"] > 0 for s in steps),
                logits_outside=sum(s["outside_by_field"]["logits"] for s in steps))


def check_route(name, route):
    history(name, route)
    steps = route["steps"]
    n = len(steps)
    points = route["exceptions"]
    keys = [point(item, n) for item in points]
    need(keys == sorted(set(keys)), "unordered or repeated coordinates")
    by_position = Counter((x["position"], x["field"]) for x in points)
    by_layer = Counter(x["layer"] for x in points)
    need(route["outside_by_layer"] == [by_layer[i] for i in range(30)], "layer totals")
    need(route["outside"] == len(points) and route["numeric_valid"] is (not points), "decision")
    need(route["first"] == next(iter(points), None), "first exception")
    if points:
        need(route["worst"] == max(points, key=lambda x: x["ratio"]), "worst ratio")
    point(route["max_abs"], n, outside=False)
    need(all(x["absolute_error"] <= route["max_abs"]["absolute_error"] for x in points), "max error")
    widest = max(points, key=separation, default=None)
    w = route["disjoint_witness"]
    if widest is not None and separation(widest) > 0:
        need(isinstance(w, dict) and all(w.get(k) == v for k, v in widest.items()),
             "unreported or wrong disjoint witness")
        witness(w, n)
    else:
        need(w is None, "unexpected disjoint witness")
    need(route["fields"].keys() == FIELDS.keys(), "checkpoint fields")
    for key, width in FIELDS.items():
        expected = [x for x in points if x["field"] == key]
        actual = route["fields"][key]
        need(actual["elements"] == n*width*(1 if key == "logits" else 30)
             and actual["outside"] == len(expected) and actual["first"] == next(iter(expected), None),
             "field count or first exception")
        for which in ("worst", "max_abs"):
            item = actual[which]
            point(item, n, outside=False)
            need(item["field"] == key and (item["ratio"] > 1) == (item in expected), "field extrema")
        if expected:
            need(actual["worst"] == max(expected, key=lambda x: x["ratio"]), "worst per field")
    by_field = list(route["fields"].values())
    need(route["max_abs"] in [s["max_abs"] for s in by_field] and
         route["max_abs"]["absolute_error"] == max(s["max_abs"]["absolute_error"] for s in by_field),
         "global maximum inconsistent with fields")
    for p, s in enumerate(steps):
        counts = {field: by_position[p, field] for field in FIELDS}
        need(integer(s["position"], n) == p and s["elements"] == SIZE and
             s["outside_by_field"] == counts and s["outside"] == sum(counts.values()) <=
             integer(s["differing_binary32"], SIZE+1), "position counts")
        for side in ("native", "ordered"):
            rank(s[side])
            digest(s[side+"_sha256"])
    for side in ("native", "ordered"):
        digest(route[side+"_sha256"])
        if name == "greedy":
            minimum = min(steps[4:], key=lambda row: row[side]["gap"])
            need(route["min_"+side+"_gap"] == dict(position=minimum["position"], **minimum[side]),
                 "greedy margin")
    if name == "greedy":
        digest(route["selection_logits_sha256"])
    need(route["top1_equal"] == sum(s["native"]["top1"] == s["ordered"]["top1"]
         for s in steps) and route["scored_positions"] == n, "rank summary")
    need(all(route[k] == v for k, v in summary(steps).items()), "summary")
    expected_blocks = [dict(start=a, end=a+127, **summary(steps[a:a+128]))
                       for a in range(0, n-127, 128)]
    need(route["blocks"] == expected_blocks, "128-position blocks")
    need(route["boundary_indices"] == [p for p in (0, 4, 5, 6, 127, 128, 255, 256, 383, 384, 510, 511)
                                      if p < n], "boundary list")


def verify(report):
    need(report["schema"] == "siant-sequential-native-v1" and
         report["revision"] == "93efa2f097d58c2a74874c7e644dbc9b0cee75a2" and
         report["image_sha256"] == "9056f31801140a6c7063b7ae535a19adf6fc5c913be712f3ba5c170c9ae3a694",
         "model identity")
    # Canonical hashes of the three original archive entries and six unconverted files.
    need(sha256(canonical(report["archives"])).hexdigest() ==
         "d8a9049dad78ca106ed483372f725b592feedf0ff282679548faa253f2f49d00" and
         sha256(canonical(report["files"])).hexdigest() ==
         "d6c02aa674672ef72a649eea90354eab00fb7b04aa1d4e86db3300001dd1e613",
         "unexpected archive or source identity")
    scripts = [Path(__file__).with_name("sequential_native.py"), ROOT/"tools/models/siant_image.py"]
    scripts.extend(ROOT/"tools/reference"/name for name in
                   ("smollm2_long.py", "smollm2_cpu.py", "smollm2_reductions.py", "smollm2_zero.py"))
    need(report["sources"] == {p.name: sha256(p.read_bytes()).hexdigest() for p in scripts},
         "recorded program differs from this checkout")
    need(report["measured_hardware"] is False and report["diagnostic_only"] is True
         and report["numeric_valid"] is False, "incorrect scope")
    need((report["reference"], report["atol"], report["rtol"]) == ("ordered-binary32", 0.0001, 0.001)
         and (report["attention"], report["dtype"]) == ("eager", "float32")
         and (report["torch"], report["transformers"], report["numpy"]) == ("2.8.0+cpu", "4.52.4", "1.26.4")
         and integer(report["cpu_threads"], 2) == integer(report["interop_threads"], 2) == 1,
         "framework, reference or tolerance changed")
    routes = report["routes"]
    need(routes.keys() == ROUTES.keys(), "missing or additional route")
    for name, path in ROUTES.items():
        need(routes[name]["archive"] == path, "wrong archive")
        check_route(name, routes[name])
    need(not all(route["numeric_valid"] for route in routes.values()), "numeric result")
    short, greedy, forced, batch = [routes[name] for name in ROUTES]
    need(short["steps"] == forced["steps"][:7] and short["steps"][:5] == greedy["steps"][:5],
         "identical sequential prefixes must agree")
    need(short["ordered_sha256"] == "f40262732a0984880b3c3e33d39673014515b45551097a944d8ed55772d5d2d1",
         "different fixed seven-position reference")
    need(forced["ordered_sha256"] == batch["ordered_sha256"], "mismatched forced references")
    for left, right in zip(forced["steps"], batch["steps"], strict=True):
        need(all(left[k] == right[k] for k in ("position", "input_id", "ordered", "ordered_sha256")),
             "forced forward references differ")


def mutations(report):
    # Exercise the semantic checks independently of the file digest. Use a fresh
    # in-memory copy each time, including for trials in the shared prefix.
    trials = [
        ("rtol", 0.01, "framework, reference or tolerance changed"),
        ("numeric_valid", True, "incorrect scope"),
        ("files/model.safetensors", "f"*64, "unexpected archive or source identity"),
        ("routes/short/chunk_size", 7, "unexpected forward schedule"),
        ("routes/short/observed/kv_sha256", "f"*64, "observation altered model outputs"),
        ("routes/short/exceptions/1/allowed", 0.1, "threshold, difference or ratio changed"),
        ("routes/short/disjoint_witness/gap_numerator", 1, "invalid disjoint intervals"),
        ("routes/short/steps/2/native_sha256", "f"*64, "identical sequential prefixes must agree"),
        ("routes/greedy/steps/511/native/top1", 0, "greedy top1 differs"),
        ("routes/greedy/steps/128/position", 127, "position counts"),
        ("routes/greedy/min_native_gap/gap", 0., "greedy margin"),
        ("routes/forced/blocks/3/outside", 0, "128-position blocks"),
        ("routes/forced/steps/511/ordered_sha256", "f"*64, "forced forward references differ"),
        ("routes/forced_uncached/use_cache", True, "unexpected forward schedule"),
        ("routes/forced_uncached/fields/logits/outside", 0, "field count or first exception"),
        ("routes/forced_uncached/steps/511/native/top2_f32le", "0000807f", "nonfinite score"),
    ]
    raw = canonical(report)
    for path, replacement, expected in trials:
        trial = json.loads(raw)
        node = trial
        *parents, leaf = path.split("/")
        for part in parents:
            node = node[int(part)] if isinstance(node, list) else node[part]
        need(node[leaf] != replacement, "mutation did not change " + path)
        node[leaf] = replacement
        try:
            verify(trial)
        except ValueError as error:
            need(str(error) == expected, "wrong rejection for " + path + " (" + str(error) + ")")
        else:
            raise ValueError("accepted changed field " + path)
    return len(trials)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--check", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    data = load(args.check, args.sha256)
    verify(data)
    count = mutations(data)
    print(json.dumps(dict(archive_valid=True, numeric_valid=data["numeric_valid"], mutations_rejected=count,
                          outside={k: data["routes"][k]["outside"] for k in ROUTES})))


if __name__ == "__main__":
    main()
