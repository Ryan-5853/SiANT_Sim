#!/usr/bin/env python3
"""Diagnose integer link ambiguity without changing a fit or selecting from holdout.

Only the training rows determine feasible parameter triples. Limits are those
of the fitter. Ranges require both direction histories to span at least 2:1.
No exact solution is a diagnostic for noisy data, not a calibration failure.
"""
import argparse
from pathlib import Path
import sys

import fit


def training_ranges(rows):
    """Return disjoint, inclusive rate intervals, or None for a narrow span.

    Rows are validated by the current fitter, including two lengths for each
    change value. A rate fixes each intercept, so intersections with different
    pairs of intercepts cannot contain the same rate.
    """
    fit.require(all(r["split"] == "train" for r in rows), "training rows only")
    groups = [[(r["bytes"], r["observed"]) for r in rows if r["change"] == c] for c in (0, 1)]
    if any(max(g)[0] < 2*min(g)[0] for g in groups):
        return None
    steady = list(fit.link_intervals(groups[0], fit.U32))
    switched = list(fit.link_intervals(groups[1], 2*fit.U32))
    intervals = []
    for setup, low, high in steady:
        for total, start, stop in switched:
            first, last = max(low, start), min(high, stop)
            if first <= last and 0 <= total-setup <= fit.U32:
                intervals.append(dict(min_Bps=first, max_Bps=last, setup_ns=setup,
                                      turnaround_ns=total-setup))
    return sorted(intervals, key=lambda interval: interval["min_Bps"])


def bounds(row, ranges, predicted):
    observed = row["observed"]
    result = dict(id=row["id"], bytes=row["bytes"], change=row["change"], observed_ns=observed,
                  predicted_ns=predicted, min_ns=None, max_ns=None, worst_abs_error_ns=None)
    if ranges:
        # For a fixed intercept, time never increases with rate. These
        # extrema are attained, though intermediate times may be impossible.
        def at(interval, field):
            return (interval["setup_ns"] + row["change"]*interval["turnaround_ns"]
                    + fit.ceildiv(row["bytes"]*fit.NS, interval[field]))

        low = min(at(interval, "max_Bps") for interval in ranges)
        high = max(at(interval, "min_Bps") for interval in ranges)
        result.update(min_ns=low, max_ns=high, worst_abs_error_ns=max(abs(low-observed), abs(high-observed)))
    return result


def diagnose(observations: bytes, report: bytes) -> dict:
    """Verify a calibration.json byte-for-byte and explain its fitted links."""
    fit.require(report == fit.fit(observations)["calibration.json"],
                "report must match these observations and the current fit.py output")
    calibration = fit.read_json(report)
    groups = fit.validate(fit.read_json(observations))
    links = {}
    for name in calibration["links"]:
        group = groups[name]
        ranges = training_ranges(group["train"])
        count = None if ranges is None else sum(r["max_Bps"]-r["min_Bps"]+1 for r in ranges)
        status = "incomplete" if ranges is None else ("exact" if ranges else "no_exact")
        held = [bounds(row, ranges, fit.predict(row, {}, calibration["links"]))
                for row in sorted(group["holdout"], key=lambda row: row["id"])]
        worst = max(row["worst_abs_error_ns"] for row in held) if ranges else None
        links[name] = dict(status=status, count=count, ranges=ranges or [], holdout=held,
                           worst_abs_error_ns=worst)
    return dict(schema_version=1, kind="siant-link-ambiguity-v1", id=calibration["id"],
                source=calibration["source"], measured_hardware=calibration["measured_hardware"],
                observations_sha256=fit.digest(observations), calibration_sha256=fit.digest(report), links=links)


def read(path):
    with fit.checked_open(path, limit=8 << 20) as stream:
        return stream.read()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--observations", required=True, type=Path, help="original siant-observations-v1 JSON")
    parser.add_argument("--report", required=True, type=Path,
                        help="calibration.json generated from these observations by the current fit.py")
    args = parser.parse_args()
    try:
        sys.stdout.buffer.write(fit.encoded(diagnose(read(args.observations), read(args.report))))
    except (OSError, ValueError, ArithmeticError, TypeError, KeyError) as error:
        print(f"siant-link-ambiguity: {error}", file=sys.stderr)
        sys.exit(2)
