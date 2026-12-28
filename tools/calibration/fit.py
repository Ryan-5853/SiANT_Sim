#!/usr/bin/env python3
"""Fit an external-v0.1 cost table from explicit, disjoint training and hold-out observations."""
import argparse
from collections import defaultdict
import csv
from fractions import Fraction
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"models"))
from siant_image import checked_open, read_json, require

M, MAX_PPM = 1_000_000, 100_000_000
U32, NS = (1 << 32)-1, 1_000_000_000
LINKS = ("data", "ddr", "control")
BASE = ("dispatch", "axi", "dtcm")
TARGETS = {(18, 0), (19, 0), (35, 1), (35, 3), (42, 2), (43, 2), (43, 3), (46, 4)}
TARGETS.update((op, fmt) for op in (32, 33, 34) for fmt in (1, 2))
TARGETS.update((op, 1) for op in (36, 37, 38, 39, 40, 41, 44, 45))
OPS = {f"op-{op}-{fmt}": (op, fmt) for op, fmt in TARGETS}
FEATURES = ("arithmetic_base_cycles", "axi_bytes", "dtcm_bytes")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(doc):
    return (json.dumps(doc, indent=2, allow_nan=False, sort_keys=True)+"\n").encode("utf-8")


def integer(x, lo=1, hi=U32):
    require(type(x) is int and lo <= x <= hi, f"expected integer in [{lo},{hi}]")
    return x


def fields(row, keys):
    require(type(row) is dict and set(row) == set(keys), f"expected exactly {', '.join(keys)}")


def identifier(x):
    require(type(x) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", x), "invalid ID")
    return x


def text(x, n=128):
    require(type(x) is str and x.isprintable() and 0 < len(x.strip()) <= n and x == x.strip(), "invalid text")


def validate(doc):
    fields(doc, ("schema_version", "kind", "id", "source", "measured_hardware", "conditions",
                 "provenance", "samples"))
    require(integer(doc["schema_version"]) == 1 and doc["kind"] == "siant-observations-v1",
            "normalize eligible measurements first")
    source = doc["source"]
    require(source in ("synthetic", "measured") and doc["measured_hardware"] is (source == "measured"),
            "missing or contradictory provenance")
    identifier(doc["id"])
    text(doc["provenance"], 512)
    conditions = doc["conditions"]
    fields(conditions, ("clock_hz", "board", "firmware", "compiler", "cache"))
    integer(conditions["clock_hz"], hi=550_000_000)
    for key in ("board", "firmware", "compiler", "cache"):
        text(conditions[key])
    if source == "measured":
        require(re.fullmatch("[0-9a-f]{64}", conditions["firmware"]), "measured inputs require firmware SHA-256")
    samples = doc["samples"]
    require(type(samples) is list and 1 <= len(samples) <= 12000, "invalid sample count")
    grouped, seen = defaultdict(lambda: {"train": [], "holdout": []}), set()
    for row in samples:
        require(type(row) is dict, "invalid sample")
        group = row.get("group")
        require(type(group) is str and (group in OPS or group in BASE or group in LINKS), "unknown cost group")
        keys = FEATURES if group in OPS else ("bytes", "change") if group in LINKS else (
            ("count",) if group == "dispatch" else ("bytes",))
        fields(row, ("id", "split", "group", "unit", "observed", *keys))
        sid = identifier(row["id"])
        require(sid not in seen and row["split"] in ("train", "holdout"), "duplicate ID or invalid split")
        seen.add(sid)
        require(row["unit"] == ("ns" if group in LINKS else "cycles"), "mixed units")
        integer(row["observed"], hi=10**13 if group in LINKS else U32)
        if group == "dispatch":
            integer(row["count"], hi=16)
        elif group in OPS:
            integer(row[FEATURES[0]])
            for key in FEATURES[1:]:
                integer(row[key], 0, 1 << 24)
            require(row["axi_bytes"]+row["dtcm_bytes"] > 0, "absent memory traffic")
        else:
            integer(row["bytes"], hi=1 << 28)
            if group in LINKS:
                integer(row["change"], 0, 1)
        grouped[group][row["split"]].append(row)
    require(set(BASE) <= set(grouped) and set(grouped).intersection(OPS), "missing CPU observations")
    for key, batches in grouped.items():
        train, test = batches["train"], batches["holdout"]
        require(3 <= len(train) <= 512 and test, "each fitted group requires training and holdout samples")
        # Different measurement IDs are insufficient when the same design point
        # has been duplicated on both sides of the split.
        def points(rows):
            return {tuple(sorted((k, v) for k, v in r.items() if k not in ("id", "split", "observed")))
                    for r in rows}
        require(not points(train).intersection(points(test)), f"holdout overlap: {key}")
    return grouped


def ceildiv(a, b):
    return (a+b-1)//b


def scaled(x, ppm):
    return ceildiv(x*ppm, M)


def nearest(q, lo, hi, radius=3):
    center = max(lo, min(hi, round(q)))
    return range(max(lo, center-radius), min(hi, center+radius)+1)


def proportional(rows, key):
    # Dispatch and local bus samples must already exclude the counter wrapper.
    field = "count" if key == "dispatch" else "bytes"
    xs, ys = zip(*((r[field], r["observed"]) for r in rows))
    require(len(set(xs)) >= 2, "two sizes are required")
    denom = 1 if key == "dispatch" else M
    maximum = U32 if denom == 1 else MAX_PPM
    xx = sum(x*x for x in xs)
    xy = sum(x*y for x, y in zip(xs, ys))
    center = Fraction(xy*denom, xx)
    require(0 < center <= maximum+1, "slope outside model")
    # Fit in integer ppm with the same upward rounding as the C++ runtime.
    candidates = set(nearest(center, 1, maximum))
    for x, y in zip(xs, ys):
        for z in (y-1, y):
            candidates.update(nearest(Fraction(z*denom, x), 1, maximum, 1))

    def score(a):
        residuals = [ceildiv(x*a, denom)-y for x, y in zip(xs, ys)]
        return sum(v*v for v in residuals), abs(a*xx-xy*denom), a
    return min(candidates, key=score)


def op_body(r, profile):
    return (r["arithmetic_base_cycles"],
            scaled(r["axi_bytes"], profile["axi_cycles_per_byte_ppm"]) +
            scaled(r["dtcm_bytes"], profile["dtcm_cycles_per_byte_ppm"]))


def operation(rows, profile):
    data = [(*op_body(r, profile), r["observed"]-profile["dispatch_cycles"]) for r in rows]
    # For continuous multipliers the model is piecewise linear at t_i / x_i.
    # Within each interval the active points have a common affine expression,
    # and memory-limited points only constrain the fixed cost. Score integral
    # neighborhoods with the exact ceil/max expression, never with test data.
    cuts = sorted({Fraction(1), Fraction(MAX_PPM)} |
                  {Fraction(t*M, x) for x, t, _ in data if x <= t*M <= MAX_PPM*x})
    candidates = set()
    for lo, hi in zip(cuts, cuts[1:]):
        mid = (lo+hi)/2
        n, sx, sy, xx, xy = len(data), 0, 0, 0, 0
        for x, t, y in data:
            if mid*x > t*M:
                sx += x
                xx += x*x
                xy += x*y
                sy += y
            else:
                sy += y-t
        guesses = [lo, hi]
        if xx:
            guesses.append(Fraction(xy*M, xx))
        if n*xx > sx*sx:
            guesses.append(Fraction((n*xy-sx*sy)*M, n*xx-sx*sx))
        for a in guesses:
            candidates.update(nearest(max(lo, min(hi, a)), 1, MAX_PPM, 2))

    def score(a):
        residuals = [y-max(scaled(x, a), t) for x, t, y in data]
        offset = max(0, min(U32, round(Fraction(sum(residuals), len(data)))))
        sse = sum((v-offset)**2 for v in residuals)
        continuous = sum(((y-offset)*M-max(a*x, t*M))**2 for x, t, y in data)
        return sse, continuous, offset, a
    _, _, extra, a = min(map(score, candidates))
    require(len({x for x, t, _ in data if scaled(x, a) > t}) >= 2,
            "operation needs distinct arithmetic-bound sizes")
    return dict(scale_ppm=a, extra_cycles=extra)


def link_intervals(group, maximum):
    """Return exact rate intervals for three candidate integer intercepts.

    At a true solution y = a + x*slope + e with 0 <= e < 1. The intercept
    through the two extreme lengths differs from a by (1+r)*e0 - r*e1,
    r = x0/(x1-x0). If x1 >= 2*x0, its floor is at most one away from a.
    On narrower spans this bounded search need not find every solution.
    """
    x0, y0 = min(group)
    x1, y1 = max(group)
    offset = (x1*y0 - x0*y1)//(x1-x0)
    for a in range(max(0, offset-1), min(maximum, offset+1)+1):
        lo, hi = 1, U32
        for x, y in group:
            ticks = y-a
            if ticks < 1:
                break
            # ceil(z/rate) == ticks iff (ticks-1)*rate < z <= ticks*rate.
            z = x*NS
            lo = max(lo, ceildiv(z, ticks))
            if ticks > 1:
                hi = min(hi, (z-1)//(ticks-1))
            if lo > hi:
                break
        else:
            yield a, lo, hi


def exact_link_candidates(groups, center):
    same = list(link_intervals(groups[0], U32))
    changed = list(link_intervals(groups[1], 2*U32))
    for a, low, high in same:
        for b, start, stop in changed:
            lo, hi = max(low, start), min(high, stop)
            if lo <= hi and 0 <= b-a <= U32:
                # With equal residuals the closest rate wins. Check both
                # neighbors for half-integer ties under the original score.
                for rate in (math.floor(center), math.ceil(center)):
                    yield max(lo, min(hi, rate))


def link(rows):
    # Fit one bytes slope plus two direction intercepts (same and changed).
    groups = [[(r["bytes"], r["observed"]) for r in rows if r["change"] == c] for c in range(2)]
    require(all(len(set(x for x, _ in g)) >= 2 for g in groups), "link needs both directions at two sizes")
    xx = xy = 0
    for g in groups:
        sx, sy = sum(x for x, _ in g), sum(y for _, y in g)
        xx += sum(x*x for x, _ in g)-Fraction(sx*sx, len(g))
        xy += sum(x*y for x, y in g)-Fraction(sx*sy, len(g))
    require(xy > 0 and xx > 0, "link rate cannot be identified")
    center = NS*xx/xy
    require(1 <= center <= U32, "link rate outside runtime bounds")

    def score(rate):
        diffs = [[y-ceildiv(x*NS, rate) for x, y in g] for g in groups]
        a, b = (Fraction(sum(d), len(d)) for d in diffs)
        if b < a:
            a = b = Fraction(sum(map(sum, diffs)), len(rows))
        setup = max(0, round(a))
        turn = max(0, round(b)-setup)
        cost = sum((v-setup-c*turn)**2 for c, d in enumerate(diffs) for v in d)
        return cost, abs(rate-center), setup, turn, rate
    best = min(map(score, nearest(center, 1, U32, 4)))
    if best[0] or max(best[2:4]) > U32:
        # Keep the original noisy fit unless the training data admit an
        # exact legal model. The nearest zero-error intercept can exceed
        # U32 even when a slightly different rate gives a valid one.
        exact = min(map(score, exact_link_candidates(groups, center)), default=None)
        if exact is not None and exact[0] == 0:
            best = exact
    _, _, setup, turn, rate = best
    return dict(bandwidth_Bps=rate, setup_ns=integer(setup, 0), turnaround_ns=integer(turn, 0))


def predict(row, profile, links):
    key = row["group"]
    if key in LINKS:
        p = links[key]
        return p["setup_ns"]+row["change"]*p["turnaround_ns"]+ceildiv(row["bytes"]*NS, p["bandwidth_Bps"])
    if key == "dispatch":
        return row["count"]*profile["dispatch_cycles"]
    if key in ("axi", "dtcm"):
        return scaled(row["bytes"], profile[key+"_cycles_per_byte_ppm"])
    x, traffic = op_body(row, profile)
    factor = next(r for r in profile["ops"] if (r["op"], r["fmt"]) == OPS[key])
    return profile["dispatch_cycles"]+factor["extra_cycles"]+max(scaled(x, factor["scale_ppm"]), traffic)


def describe(rows):
    n = len(rows)
    errors = sorted(abs(r["error"]) for r in rows)
    # Reproduce the original binary64 additions in sample ID order. A
    # compensated sum changes bytes that attach verifies against the source.
    relative = 0.0
    for row in rows:
        relative += abs(row["error"])/row["observed"]
    return dict(count=n, mae=sum(errors)/n, max_abs=errors[-1], p95_abs=errors[ceildiv(95*n, 100)-1],
                bias=sum(r["error"] for r in rows)/n, mape=relative/n)


def fit(raw):
    doc = read_json(raw)
    groups = validate(doc)
    profile = dict(schema_version="0.1", id=doc["id"], provenance=doc["provenance"],
                   source="fitted" if doc["measured_hardware"] else "synthetic",
                   dispatch_cycles=proportional(groups["dispatch"]["train"], "dispatch"), ops=[])
    for key in ("axi", "dtcm"):
        profile[key+"_cycles_per_byte_ppm"] = proportional(groups[key]["train"], key)
    for key in sorted(set(groups).intersection(OPS), key=OPS.get):
        op, fmt = OPS[key]
        profile["ops"].append(dict(op=op, fmt=fmt, **operation(groups[key]["train"], profile)))
    links = {k: link(groups[k]["train"]) for k in LINKS if k in groups}
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=("id", "group", "split", "unit", "observed", "predicted",
                                                "error", "count", "bytes", "change", *FEATURES), lineterminator="\n")
    writer.writeheader()
    stats = []
    for key in sorted(groups):
        item = dict(key=key, unit="ns" if key in LINKS else "cycles")
        for split in ("train", "holdout"):
            rows = []
            for r in sorted(groups[key][split], key=lambda r: r["id"]):
                p = predict(r, profile, links)
                rows.append(dict(r, predicted=p, error=p-r["observed"]))
            writer.writerows(rows)
            item[split] = describe(rows)
        stats.append(item)
    table, samples = encoded(profile), output.getvalue().encode("ascii")
    report = dict(schema_version=1, kind="siant-calibration-v1", id=doc["id"], source=doc["source"],
                  measured_hardware=doc["measured_hardware"], conditions=doc["conditions"],
                  provenance=doc["provenance"], profile_sha256=digest(table), samples_sha256=digest(samples),
                  observations_sha256=digest(raw), links=links, groups=stats)
    return {"profile.json": table, "samples.csv": samples, "calibration.json": encoded(report)}


def publish(src, dst):
    require(not os.path.lexists(dst), "choose a new output directory")
    with checked_open(src, limit=8 << 20) as f:
        assets = fit(f.read())
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dst.parent) as name:
        stage = Path(name)/"export"
        stage.mkdir()
        for key, data in assets.items():
            (stage/key).write_bytes(data)
        stage.rename(dst)
    return read_json(assets["calibration.json"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--observations", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    try:
        evidence = publish(args.observations, args.output)
        print(evidence["id"], evidence["source"], len(evidence["groups"]), "groups", evidence["profile_sha256"])
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as e:
        print(f"siant-fit: {e}", file=sys.stderr)
        sys.exit(2)
