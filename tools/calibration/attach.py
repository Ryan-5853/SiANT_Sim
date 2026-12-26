#!/usr/bin/env python3
"""Materialize a fresh simulation-only hardware profile, with every fitted input rechecked."""
import argparse
import os
from pathlib import Path
import sys
import tempfile

from fit import LINKS, checked_open, digest, encoded, fit, identifier, read_json, require


def read(path):
    with checked_open(path, limit=8 << 20) as stream:
        return stream.read()


def materialize(base, observations, evidence, output):
    require(not os.path.lexists(output), "choose a fresh hardware directory")
    baseline = read(base)
    hw = read_json(baseline)
    samples = read(observations)
    assets = fit(samples)
    for name, payload in assets.items():
        require(read(evidence/name) == payload, "calibration changed or belongs to another source: "+name)
    doc = read_json(assets["calibration.json"])
    profile = read_json(assets["profile.json"])
    require(hw["schema_version"] == hw["isa_version"] == "0.1"
            and hw["cost"]["profile"] == "synthetic-v0.1", "a baseline hardware profile is required")
    require(hw["mcu"]["device"] == "STM32H723" and hw["mcu"]["clock_hz"] == doc["conditions"]["clock_hz"],
            "clock/device mismatch")
    old_id = identifier(hw["id"])
    hw["id"] = identifier(doc["id"])
    require(old_id != hw["id"], "choose a new scenario ID")
    hw["cost"] = {"profile": "external-v0.1", "file": "profile.json"}
    for group, factors in doc["links"].items():
        hw[group].update(factors)
    data = encoded(hw)
    attribution = dict(schema_version=1, kind="siant-cost-overlay", baseline=old_id,
                       baseline_sha256=digest(baseline), id=hw["id"], hardware_sha256=digest(data),
                       calibration_sha256=digest(assets["calibration.json"]),
                       profile_sha256=doc["profile_sha256"], observations_sha256=doc["observations_sha256"],
                       observation_source=doc["source"], cpu_source=profile["source"],
                       adjusted_op_fmt=[[r["op"], r["fmt"]] for r in profile["ops"]],
                       adjusted_links=sorted(doc["links"]), default_links=sorted(set(LINKS)-doc["links"].keys()),
                       unlisted_ops="inherited arithmetic coefficients", measured_system=False,
                       physical_validation=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)/"files"
        work.mkdir()
        for name, raw in {"hardware.json": data, "profile.json": assets["profile.json"],
                          "overlay.json": encoded(attribution)}.items():
            (work/name).write_bytes(raw)
        work.rename(output)
    return attribution


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("base", "observations", "evidence", "output"):
        parser.add_argument("--"+key, required=True, type=Path)
    args = parser.parse_args()
    try:
        result = materialize(**vars(args))
        print(result["id"], result["observation_source"], "simulation", result["hardware_sha256"])
    except (OSError, ValueError, ArithmeticError, TypeError, KeyError) as e:
        print(f"siant-cost-overlay: {e}", file=sys.stderr)
        sys.exit(2)
