"""Check the test-only C++ endpoint probe without model files."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

PROBE = Path(sys.argv.pop(1)).resolve()


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def quantize(values, limit):
    peak = max(map(abs, values))
    scale = f32(peak / limit) if peak else 1.0
    codes = [min(limit, max(-limit, round(f32(x / scale)))) for x in values]
    return scale, codes


def i8(codes):
    return bytes(x % 256 for x in codes).hex()


class Probe(unittest.TestCase):
    def check_projection(self, p, dense, packed, q):
        k, matrix = (32, 2) if q else (64, 8)
        path = "self_attn.q_proj" if q else "mlp.down_proj"
        self.assertEqual(p["name"], "model.layers.0." + path + ".weight")
        self.assertEqual((p["rows"], p["columns"]), (32, k))
        # Force three tiles per node, including a two-row tail. The last
        # two GEMVs in each shard share a batch, but never an instruction.
        self.assertEqual([(t["node"], t["first"], t["rows"]) for t in p["tiles"]],
                         [(node, 8 * node + off, rows) for node in range(4)
                          for off, rows in ((0, 3), (3, 3), (6, 2))])
        for base in range(0, 12, 3):
            a, b, c = p["tiles"][base:base + 3]
            self.assertLess(a["batch"], b["batch"])
            self.assertEqual(b["batch"], c["batch"])
            self.assertLess(b["instruction"], c["instruction"])
        inputs = struct.unpack(f"<{k}f", bytes.fromhex(p["activation_f32le"]))
        activation, codes = quantize(inputs, 127)
        self.assertEqual(p["activation_scale_f32le"], struct.pack("<f", activation).hex())
        self.assertEqual(p["activation_i8"], i8(codes))
        if not dense and not q:
            self.assertEqual(activation, 1)
            self.assertEqual(codes, [0] * k)

        # Both Tiny fixtures define every first-layer coefficient exactly.
        # Recompute even the rows for which no weight bytes were exported.
        samples = []
        dots, scales, result = [], [], []
        for row in range(32):
            values = [(((17 * row + 13 * col + 7 * matrix + row * col) % 31 - 15) / 128)
                      if dense else 0 for col in range(k)]
            scale, weights = quantize(values, 7 if packed else 127)
            dot = sum(w * x for w, x in zip(weights, codes))
            dots.append(dot)
            scales.append(scale)
            result.append(f32(f32(f32(dot) * scale) * activation))
            if row in (0, 2, 3, 5, 6, 7, 8, 31):
                stored = (bytes((lo & 15) | ((hi & 15) << 4)
                                for lo, hi in zip(weights[::2], weights[1::2])).hex()
                          if packed else i8(weights))
                samples.append(dict(row=row, stored=stored, unpacked_i8=i8(weights)))
        self.assertEqual(p["samples"], samples)
        self.assertEqual(p["weight_scales_f32le"], struct.pack("<32f", *scales).hex())
        self.assertEqual(p["dot_i32le"], struct.pack("<32i", *dots).hex())
        self.assertEqual(p["output_f32le"], struct.pack("<32f", *result).hex())

    def test_endpoint_values(self):
        for model in ("tiny-dense", "tiny-zero"):
            for precision in ("w4a8", "w8a8"):
                with self.subTest(model=model, precision=precision):
                    data = subprocess.check_output([PROBE, model, precision, "-"], timeout=20)
                    self.assertEqual(data.count(b"\n"), 1)
                    report = json.loads(data)
                    q, down = report.pop("projections")
                    self.assertEqual(report, dict(
                        schema="siant-quant-probe-1", model_id=model, precision=precision,
                        token=2, position=0, layer=0, nodes=4, schedule="paired",
                        norm_policy="stream", workload_batches=696, replayed_batches=320))
                    self.check_projection(q, model == "tiny-dense", precision == "w4a8", True)
                    self.check_projection(down, model == "tiny-dense", precision == "w4a8", False)

    def test_reject_without_partial_output(self):
        with tempfile.TemporaryDirectory() as folder:
            short = Path(folder).resolve() / "weights.bin"
            short.write_bytes(b"\x00" * 32)
            for args in ([], ["tiny-zero", "f32", "-"], ["tiny-dense", "w8a8", short],
                         ["other", "w4a8", "-"], ["smollm2", "w8a8", "weights.bin"],
                         ["smollm2", "w8a8", short], ["smollm2", "w4a8", folder]):
                with self.subTest(args=args):
                    proc = subprocess.run([PROBE, *args], cwd=folder, capture_output=True, timeout=20)
                    self.assertEqual(proc.returncode, 2)
                    self.assertEqual(proc.stdout, b"")
                    self.assertIn(b"quantization probe failed", proc.stderr)
            self.assertEqual(short.read_bytes(), b"\x00" * 32)
            self.assertEqual(list(short.parent.iterdir()), [short])


if __name__ == "__main__":
    unittest.main()
