"""Independent tests for the optional Linux, NumPy-based real model reference."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import numpy as np
import tokenizers

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/reference"))
from smollm2_cpu import (FIELDS, Image, Sequence, Validation, attend, checkpoint_report, cumulative,
                         decode, evaluate, f, quantize, rotate, run_metadata, silu, top2, unpack4)
from siant_image import CONTEXT, EMBED, read_json, require
from smollm2 import decode_bf16, encode_rows


def rejects(call, *args):
    try:
        call(*args)
    except (ValueError, OSError):
        return
    raise AssertionError(f"unexpected success: {call}")


def math_cases():
    require(np.__version__ == "1.26.4" and tokenizers.__version__ == "0.21.4", "wrong oracle wheels")
    words = [0x3f80, 0xc000, 0x8000, 1]
    got = decode_bf16(struct.pack("<4H", *words))
    np.testing.assert_array_equal(got.view("<u4"), np.array(words, dtype="<u4") << 16)
    for malformed in (b"\x00", b"\x80\x7f", b"\x80\xff", b"\xc0\x7f"):
        rejects(decode_bf16, malformed)
    a = np.array([[7, -7, 2.5, -1.5, .5], [0]*5], dtype=f)
    codes, scales = encode_rows(a, 4)
    require(codes == bytes.fromhex("97 e2 00 00 00 00") and scales == struct.pack("<ff", 1, 1),
            "packed i4, ties and zero rows")
    np.testing.assert_array_equal(unpack4(np.frombuffer(codes, np.uint8).reshape(2, 3), 5),
                                  [[7, -7, 2, -2, 0], [0]*5])
    for wrong in (0x08, 0x11, 0x80):
        rejects(unpack4, np.array([[wrong]], np.uint8), 1)
    x = np.array([0, -0., 127, -127, .5, -1.5, 2.5], dtype=f)
    code, scale = quantize(x)
    np.testing.assert_array_equal(code, [0, 0, 127, -127, 0, -2, 2])
    require(scale == 1 and quantize(x[:2])[1] == 1, "I8 scale")
    for value in (np.nan, np.inf, np.nextafter(f(0), f(1))):
        rejects(quantize, np.array([value], dtype=f))
        rejects(encode_rows, np.array([[value]], dtype=f), 8)
    require(cumulative(np.array([1e8, 1, -1e8], f)) == 0, "unordered accumulation")
    require(top2(np.array([0, 2, -1, 2], f)) == {"id": 1, "margin": 0.}, "tie break")
    np.testing.assert_array_equal(rotate(np.arange(64, dtype=f), 0), np.arange(64))
    np.testing.assert_allclose(silu(np.array([-1000, 0, 1000], f)), [0, 0, 1000])
    k, v = np.zeros(192, f), np.repeat(np.arange(3, dtype=f), 64)
    y = attend(np.ones(576, f), [(k, v), (k, v+2)])
    np.testing.assert_array_equal(y, np.repeat([1, 2, 3], 192))
    for args in (([], [], 0), ([True], [], 0), ([0], [1], 3), ([1], [], True),
                 ([1]*CONTEXT, [], 2), ([49152], [], 0)):
        rejects(next, decode(None, *args))
    seq = Sequence(None)
    seq.past = CONTEXT
    rejects(seq.step, 1)
    require(not any(seq.cache), "failed step mutated KV")


def checkpoint_cases():
    values = [dict(layer=i, **{k: np.zeros(n, f) for k, n in FIELDS.items()}) for i in range(30)]
    ref = dict(position=0, input_id=504, past_after=1, layers=values, logits=np.zeros(49152, f),
               activation_scales={EMBED: .5})
    observed = dict(ref, layers=[dict(v, producer_batch=i+9) for i, v in enumerate(values)])
    model = SimpleNamespace(tensors={EMBED+".scale": np.ones(49152, f)})
    result = checkpoint_report(observed, ref, model)
    require(result["numeric_valid"] and result["elements"] == 147072, "position dimensions")
    observed["layers"][2]["k"] = values[2]["k"].copy()
    observed["layers"][2]["k"][73] = 1
    problem = checkpoint_report(observed, ref, model)["first_mismatch"]
    require((problem["layer"], problem["head"], problem["lane"], problem["producer_batch"])
            == (2, 1, 9, 11), "first head mismatch")
    observed["layers"][2]["k"][73] = 0
    observed["logits"] = ref["logits"].copy()
    observed["logits"][32] = -1
    problem = checkpoint_report(observed, ref, model)["first_mismatch"]
    require(problem["field"] == "logits" and problem["index"] == 32 and
            problem["activation_scale"] == .5 and problem["weight_scale"] == 1., "scale diagnostics")
    observed["logits"][0] = np.nan
    rejects(checkpoint_report, observed, ref, model)
    for raw in (b'{"n":1e999}', b'{"n":NaN}', b'{"x":0,"x":1}'):
        rejects(read_json, raw)


def streaming_cases(tmp):
    path = tmp/"validation.json"
    head, tail = b'{"steps":[', b'],"executed_numeric":true}' + b"\n"
    rows = [b'{"position":%d}' % p for p in range(CONTEXT)]
    raw = head+b",\n".join(rows)+tail
    path.write_bytes(raw)
    store = Validation(path)
    require(store.small is None and len(store) == CONTEXT and store.at(511)["position"] == 511 and
            store.at(0)["position"] == 0 and store.digest == hashlib.sha256(raw).hexdigest(), "index")
    path.write_bytes(raw.replace(b'"position":0', b'"position":1'))
    rejects(store.at, 0)
    rejects(store.at, CONTEXT)
    for bad in (head+tail, head+b"{},\n", head+b"{},\n{}"+tail+b"extra", head+b"{}]",
                head+b"{},\n{}],"+head[1:]+b"{}"+tail, head+b",\n".join(rows+[b"{}"])+tail):
        path.write_bytes(bad)
        rejects(Validation, path)
    path.write_bytes(head+b'{"position":0}'+tail)
    require(Validation(path).at(0)["position"] == 0, "single step export")


def official(tmp, images, simulator):
    for precision, winner in (("f32", 808), ("w8a8", 6515), ("w4a8", 3427)):
        manifest = images/precision/"manifest.json"
        image = Image(manifest)
        exp = read_json((ROOT/f"configs/experiments/p5-smollm2-{precision}.json").read_bytes())
        exp.update(prompt_ids=[504], forced_ids=[], max_new_tokens=1,
                   hardware=os.path.relpath(ROOT/"configs/hardware/lab-4.json", tmp),
                   model=os.path.relpath(manifest, tmp))
        spec = tmp/(precision+".json")
        spec.write_text(json.dumps(exp), encoding="utf-8")
        run = tmp/precision
        subprocess.run([simulator, "--experiment", spec, "--output", run], timeout=130, check=True)
        bound = run_metadata(run, image)
        report = evaluate(image, [504], [], 1, run/"validation.json", bound)
        require(report["generated_ids"] == [winner] and report["numeric_valid"] and
                report["differing_binary32"] == 0 and report["elements"] == 147072,
                "one-token ordered decoder mismatch")
        bad = bound[1].copy()
        bad["precision"] = "wrong"
        (run/"summary.json").write_text(json.dumps(bad), encoding="utf-8")
        rejects(run_metadata, run, image)
        print(precision, "one position, 147072 binary32 values, top token", winner)
        del image


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path)
    parser.add_argument("--images", type=Path)
    args = parser.parse_args()
    require(bool(args.images) == bool(args.simulator), "provide both images and simulator")
    with tempfile.TemporaryDirectory() as tmp:
        if args.images:
            official(Path(tmp), args.images, args.simulator)
        else:
            math_cases()
            checkpoint_cases()
            streaming_cases(Path(tmp))
            print("ordered arithmetic, source mapping, diagnostics and bounded validation OK")
