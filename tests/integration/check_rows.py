"""Fitted W4 evidence, packing boundaries, independent reconstruction and paired execution."""
import argparse
import copy
from pathlib import Path
import tempfile

import numpy as np

from check_channels import COUNTERS, image, rejects, require, run_one
from row_convert import convert, encode, scales_from_bytes


def contract(tmp):
    scales = np.array([.5, 1], dtype="f4")
    values = np.array([[-4, -.25, .25, .75, 1.25, 4, -1.25, -1.75], [0]*8], dtype="f4")
    codes, actual = encode(values, scales)
    require(codes.hex() == "092072ce00000000" and actual.hex() == "0000003f0000803f",
            "symmetric I4, ties-to-even, low nibble first or scale order")
    for invalid in (0, -1, np.inf, np.nan, np.float32(1e-45)):
        rejects(encode, values, np.array([invalid, 1], dtype="f4"))
    rejects(encode, values, scales[::-1])
    rejects(encode, values[:, :-1], scales)
    rejects(encode, values, scales[:1])
    rejects(encode, values.astype("f8"), scales)
    rejects(encode, np.full_like(values, np.nan), scales)
    rejects(scales_from_bytes, b"x"*622080)
    path = tmp/"manifest.json"
    spec = image.row_manifest("w4a8", image.ROW_IMAGE)
    base = image.manifest("w4a8", image.DIGESTS["w4a8"])
    require(all(spec[k] == base[k] for k in ("tensors", "storage", "aliases", "source_files", "tokenizer")),
            "unexpected layout")
    path.write_text(image.canonical(spec))
    require(image.load_manifest(path, False) == spec, "row manifest round trip")
    rejects(image.row_manifest, "w8a8", image.ROW_IMAGE)
    rejects(image.row_manifest, "w4a8", image.DIGESTS["w4a8"])
    rejects(image.balanced_manifest, "w4a8", image.ROW_IMAGE)
    for key in ("version", "corpus_sha256", "steps_sha256", "source_f32_sha256", "extra"):
        bad = copy.deepcopy(spec)
        bad["row_fit"][key] = True if key == "version" else "a"*64
        path.write_text(image.canonical(bad))
        rejects(image.load_manifest, path, False)
    for key, value in (("quantization", base["quantization"]), ("converter", image.BALANCE_CONVERTER),
                       ("channel_balance", {}), ("converter", [])):
        path.write_text(image.canonical(dict(spec, **{key: value})))
        rejects(image.load_manifest, path, False)
    rejects(convert, path, path, tmp/"missing", 1 << 30)
    rejects(convert, path, path, tmp/"missing", image.minimum_bytes("w4a8")-1)
    require(not (tmp/"missing").exists(), "invalid calibration published")
    print("fitted W4 calibration and packing OK")


def asset_check(args, tmp):
    original, variant = args.canonical, args.fitted
    fmt = "w4a8"
    reencoded = tmp/"rebuild"
    rebuilt = convert(original/"f32/manifest.json", variant/"search/steps.f32", reencoded, 1 << 30)
    require(rebuilt["image"]["sha256"] == image.ROW_IMAGE and
            (reencoded/"manifest.json").read_bytes() == (variant/fmt/"manifest.json").read_bytes(),
            "different converted image")
    a, orig = run_one(args, tmp, fmt, "canonical")
    b, alt = run_one(args, tmp, fmt, "fitted")
    for key in (*COUNTERS, "batches_sha256", "batches_bytes", "input_ids", "kv_valid_range"):
        require(a[key] == b[key], "changing row scales changed resource demand at "+key)
    require(orig["validation_sha256"] != alt["validation_sha256"], "unchanged numerical result")
    print("fitted W4 re-encoding, paired replay and identical traffic OK", alt["elements"], b["batch_count"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--canonical", type=Path)
    p.add_argument("--fitted", type=Path)
    p.add_argument("--simulator", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        contract(Path(folder))
        if any(vars(args).values()):
            require(all(vars(args).values()), "provide both image roots and simulator")
            asset_check(args, Path(folder))
