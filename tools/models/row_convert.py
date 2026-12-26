#!/usr/bin/env python3
"""Re-encode W4 projections using the locked F32 scale table. Tied token embedding stays I8."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

import numpy as np

import siant_image as image
from channel_convert import write_weights
from siant_image import EMBED, require
from smollm2 import capacity


def scales_from_bytes(raw):
    require(hashlib.sha256(raw).hexdigest() == image.ROW_STEPS, "unknown row calibration")
    result = {}
    start = 0
    for key, shape in image.shapes():
        if len(shape) == 2 and key != EMBED:
            stop = start+4*shape[0]
            steps = np.frombuffer(raw[start:stop], dtype="<f4")
            require(len(steps) == shape[0] and np.isfinite(steps).all() and (steps > 0).all(), "invalid scales")
            result[key] = steps
            start = stop
    require(start == len(raw), "extra scales")
    return result


def encode(values, scales):
    require(values.ndim == 2 and min(values.shape) > 0 and values.shape[1] % 2 == 0 and
            values.dtype == scales.dtype == np.float32 and scales.shape == (len(values),) and
            np.isfinite(values).all() and np.isfinite(scales).all() and (scales > 0).all(),
            "bad row calibration shape or value")
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        q = np.rint(values/scales[:, None]).clip(-7, 7).astype("i1").view("u1")
    require((scales[(values == 0).all(axis=1)] == 1).all(), "non-unit zero row scale")
    packed = (q[:, 0::2] & 15) | (q[:, 1::2] << 4)
    return packed.tobytes(), scales.astype("<f4", copy=False).tobytes()


def write(base, steps, output):
    with image.checked_open(steps, limit=1 << 20) as fd:
        table = scales_from_bytes(fd.read())

    def row_encoder(key, first, values):
        return encode(values, table[key][first:first+len(values)])

    return write_weights(base, "w4a8", None, output, row_encoder=row_encoder)


def convert(base, steps, destination, ddr_bytes):
    require(not os.path.lexists(destination), "select a new output directory")
    capacity("w4a8", ddr_bytes)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        out = Path(folder)/"assets"
        out.mkdir()
        sha = write(base, steps, out/"weights.bin")
        spec = image.row_manifest("w4a8", sha)
        shutil.copyfile(base.parent/"tokenizer.json", out/"tokenizer.json")
        manifest = out/"manifest.json"
        manifest.write_text(image.canonical(spec)+"\n", encoding="utf-8")
        require(image.load_manifest(manifest) == spec, "conversion mismatch")
        out.rename(destination)
    return spec


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--base", type=Path, required=True, help="verified canonical F32 manifest.json")
    p.add_argument("--steps", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--ddr-bytes", type=int, default=1 << 30)
    args = p.parse_args()
    try:
        result = convert(args.base, args.steps, args.output, args.ddr_bytes)
        print(result["converter"], result["precision"], result["image"]["sha256"])
    except (ValueError, ArithmeticError, OSError, KeyError) as exc:
        p.error(str(exc))
