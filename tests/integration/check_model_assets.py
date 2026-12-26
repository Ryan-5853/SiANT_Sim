"""Portable integrity tests. No model, internet or site packages required."""
import copy
import io
import json
import math
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools"/"models"))
sys.path.insert(0, str(ROOT/"tools"/"reference"))
import siant_image as image
from smollm2 import capacity, check_config, index_tensors
from tiny import Decoder, compare, generate, quantize


class TinyReference(unittest.TestCase):
    def test_zero(self):
        for precision in image.WEIGHTS:
            decoder = Decoder("tiny-zero", precision)
            for tokens in [[0], [2, 5, 7], [2, 5, 7, 7], [63]*16]:
                step = decoder.last(tokens)
                logits = step["logits"]
                self.assertEqual(logits.index(max(logits)), tokens[-1])
                self.assertAlmostEqual(max(logits), 1/math.sqrt(1/32+1e-5), delta=1e-6)
                for layer in step["layers"]:
                    self.assertFalse(any(layer["k"]+layer["v"]+layer["heads"]))
                    self.assertEqual(layer["x"], decoder.embedding(tokens[-1]))
        for ids in ([], [0]*17, [-1], [64], [2, True], [1.0]):
            with self.assertRaises(ValueError):
                decoder.last(ids)

    def test_dense(self):
        self.assertEqual(generate(True, 1, 1, 4)[0], [-8/128, 5/128, -13/128, 0])
        d = Decoder("tiny-dense", "f32")
        # First token sees one key. The two query heads of a group see the same V.
        steps = d.run([2, 5, 7, 1, 9])
        for layer in steps[0]["layers"]:
            self.assertEqual(layer["q"], layer["q_rope"])
            self.assertEqual(layer["heads"], layer["v"][:8]*2 + layer["v"][8:]*2)
        self.assertNotEqual(steps[-1]["layers"][0]["q"], steps[-1]["layers"][0]["q_rope"])
        self.assertNotEqual(d.last([9])["logits"], steps[-1]["logits"])
        for step in steps:
            self.assertEqual(step["logits"][:2], step["logits"][31:33])
        self.assertEqual([s["logits"].index(max(s["logits"])) for s in steps], [27, 5, 7, 1, 9])
        self.assertEqual(compare(steps, steps)["elements"], 2240)
        alternative = copy.deepcopy(steps)
        alternative[1]["layers"][1]["k"][10] += 0.025
        alternative[2]["logits"][0] += 0.25
        report = compare(alternative, steps)
        failure = report["first_mismatch"]
        self.assertEqual([failure[k] for k in ("field", "position", "layer", "head", "lane")],
                         ["k", 1, 1, 1, 2])
        self.assertFalse(report["numeric_valid"])
        self.assertAlmostEqual(report["max_abs_error"], 0.25)
        for invalid in [True, float("nan"), float("inf"), None, "7"]:
            alternative[0]["logits"][0] = invalid
            with self.assertRaises(ValueError):
                compare(alternative, steps)
        with self.assertRaises(ValueError):
            compare(steps[1:], steps)

    def test_quantization(self):
        self.assertEqual(quantize([0, 0]), ((0, 0), 1.0))
        self.assertEqual(quantize([-127, -2.5, -1.5, 0.5, 1.5, 2.5, 127])[0],
                         (-127, -2, -2, 0, 2, 2, 127))
        d = Decoder("tiny-dense", "w8a8")
        x = Decoder("tiny-dense", "w4a8")
        self.assertEqual(d.embedding(3), x.embedding(3))
        self.assertNotEqual(d.last([3])["logits"], x.last([3])["logits"])


class Assets(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(len(dict(image.shapes())), 272)
        for precision, expected in [("f32", 538060032), ("w8a8", 135439104), ("w4a8", 82354944)]:
            table = image.layout(precision)
            self.assertEqual(len(table), 272 if precision == "f32" else 483)
            self.assertEqual(table[0]["name"], image.EMBED)
            self.assertEqual(table[0]["dtype"], "f32" if precision == "f32" else "i8")
            self.assertEqual(table[-1]["name"], "model.norm.weight")
            self.assertEqual(table[-1]["offset"]+576*4, expected)
            self.assertEqual(image.minimum_bytes(precision), expected+23592960+131072+196608)
            capacity(precision, image.minimum_bytes(precision))
            with self.assertRaisesRegex(ValueError, "short by 1 bytes"):
                capacity(precision, image.minimum_bytes(precision)-1)
            cursor = 0
            for t in table:
                self.assertEqual(t["offset"], cursor)
                self.assertEqual(cursor % 32, 0)
                cursor += t["allocated_bytes"]
        with self.assertRaisesRegex(ValueError, "DDR"):
            capacity("f32", 512*1024*1024)
        with self.assertRaises(ValueError):
            image.layout("gguf")

    def test_metadata(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            image.read_json(b'{"name":1,"name":2}')
        with self.assertRaises(ValueError):
            image.read_json(b'{"v":NaN}')
        check_config(image.CONFIG)
        for key, value in [("rope_theta", 10000), ("tie_word_embeddings", 1), ("mlp_bias", True),
                           ("eos_token_id", False), ("num_key_value_heads", 9)]:
            with self.assertRaisesRegex(ValueError, key):
                check_config(image.CONFIG | {key: value})
        data = image.manifest("w8a8", image.DIGESTS["w8a8"])
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name)/"manifest.json"
        path.write_text(json.dumps(data))
        self.assertEqual(image.load_manifest(path, False), data)
        with self.assertRaises(OSError):
            image.load_manifest(path)
        (path.parent/"weights.bin").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "bytes"):
            image.load_manifest(path)
        for field, value in [("offset", False), ("bytes", 32), ("scale", None), ("dtype", "f32")]:
            bad = copy.deepcopy(data)
            bad["tensors"][0][field] = value
            path.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                image.load_manifest(path, False)
        for field, value in [("file", "../asset"), ("sha256", "0"*64)]:
            bad = copy.deepcopy(data)
            bad["image"][field] = value
            path.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                image.load_manifest(path, False)

    def test_container(self):
        def run(a=(0, 4), b=(4, 6), dtype="BF16", size=6):
            header = json.dumps(dict(__metadata__={"format": "pt"},
                                     x=dict(shape=[2], dtype=dtype, data_offsets=a),
                                     y=dict(shape=[1], dtype=dtype, data_offsets=b))).encode()
            header += b" " * (-len(header) % 8)
            blob = struct.pack("<Q", len(header))+header+bytes(size)
            return index_tensors(io.BytesIO(blob), len(blob), {"x": [2], "y": [1]})
        self.assertEqual(run()["x"][1], run()["y"][0])
        for bad in [dict(a=(False, 4)), dict(a=(1, 5)), dict(b=(3, 5)), dict(dtype="F16"),
                    dict(size=5), dict(size=7), dict(a=(-1, 3)), dict(b=(6, 8), size=8)]:
            with self.assertRaises(ValueError):
                run(**bad)


if __name__ == "__main__":
    unittest.main()
