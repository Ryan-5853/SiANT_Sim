#!/usr/bin/env python3
"""Small in-memory tests for the scalar SmolLM2 projection comparison."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import BytesIO, StringIO
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_quantized_projection as q


class Arithmetic(unittest.TestCase):
    def test_dynamic(self):
        self.assertEqual(q.quantize([0., -0.]), (1., (0, 0)))
        self.assertEqual(q.quantize([-127., -2.5, -.5, .5, 1.5, 127.]), (1., (-127, -2, 0, 0, 2, 127)))
        # Binary64 division alone gives 17.499999290332195. Binary32 gives 17.5.
        x = 0.13779526948928833
        self.assertEqual(q.quantize([1., x, -x]), (q.f32(1/127), (127, 18, -18)))
        for row in ([], [float("nan")], [float("inf")], [2.**-149]):
            with self.assertRaises(ValueError):
                q.quantize(row)

    def test_weights(self):
        self.assertEqual(q.decode(b"\x9f\x07", 3, "i4"), (-1, -7, 7))
        self.assertEqual(q.decode(b"\x1a\xce", 4, "i4"), (-6, 1, -2, -4))
        self.assertEqual(q.decode(b"\x81\x7f", 2, "i8"), (-127, 127))
        for raw, n, kind in ((b"\x08", 2, "i4"), (b"\x80", 2, "i4"), (b"\x10", 1, "i4"),
                             (b"\x00", 3, "i4"), (b"\x80", 1, "i8"), (b"\x01", 2, "i8")):
            with self.assertRaises(ValueError):
                q.decode(raw, n, kind)

    def test_i8_row_stride_and_signed_dot(self):
        raw = struct.pack("<8b2f", 1, -2, 3, 4, -1, 0, 1, -1, .25, .75)
        layer = q.Layer(BytesIO(raw), [
            dict(name="w", shape=[2, 4], dtype="i8", bytes=8, offset=0),
            dict(name="w.scale", shape=[2], dtype="f32", offset=8)])
        # Dynamic scale 0.5. Codes [-127, 2, 4, 0] give dots -119 and 131.
        self.assertEqual(layer.project("w", [-63.5, 1.25, 1.75, -.25]), [-14.875, 49.125])
        with self.assertRaises(ValueError):
            layer.project("w", [1., 2., 3.])

    def test_dequantize(self):
        y = q.dequantize(3, q.f32(.1), q.f32(.03))
        self.assertEqual(struct.pack("<f", y).hex(), "bd74133c")  # swapped order gives bc74133c
        self.assertEqual(q.dequantize((1 << 24)+1, 1., 1.), 1 << 24)
        self.assertEqual(q.dequantize(-(1 << 31), .5, .25), -(1 << 28))
        for args in ((1 << 31, 1., 1.), (-(1 << 31)-1, 1., 1.), (1, 0., 1.), (1, 1., float("nan"))):
            with self.assertRaises(ValueError):
                q.dequantize(*args)


def synthetic():
    """Analytic case. Alternating +127/-127 times +7/-7 contributes 889 per column."""
    trace, projections = {}, []
    for key, width, chunks, indices, batches, instructions, stride in (
        (q.Q, 576, (113, 31), (0, 112, 113, 143, 144, 575), (18, 20), (3, 1), 15),
        (q.DOWN, 1536, (42, 42, 42, 18), (0, 41, 42, 125, 126, 143, 144, 575),
         (256, 259, 259, 261), (3, 2, 7, 1), 12),
    ):
        stored = b"\x97"*(width//2)
        scales = struct.pack("<f", .5)*576
        raw = stored*576
        layer = q.Layer(BytesIO(raw+scales), [
            dict(name=key, dtype="i4", shape=[576, width], bytes=len(raw), offset=0),
            dict(name=key+".scale", dtype="f32", shape=[576], offset=len(raw))])
        layer.project(key, [127., -127.]*(width//2), trace)
        tiles = []
        first = 0
        for node in range(4):
            for rows, batch, inst in zip(chunks, batches, instructions, strict=True):
                tiles.append(dict(node=node, first=first, rows=rows, batch=batch+node*stride, instruction=inst))
                first += rows
        dot = width*889
        projections.append(dict(
            name=key, rows=576, columns=width, tiles=tiles,
            activation_f32le=struct.pack("<2f", 127., -127.).hex()*(width//2),
            activation_i8="7f81"*(width//2), activation_scale_f32le="0000803f",
            weight_scales_f32le=scales.hex(), dot_i32le=struct.pack("<i", dot).hex()*576,
            output_f32le=struct.pack("<f", dot/2).hex()*576,
            samples=[dict(row=i, stored=stored.hex(), unpacked_i8="07f9"*(width//2)) for i in indices]))
    return trace, dict(schema="siant-quant-probe-1", model_id="HuggingFaceTB/SmolLM2-135M",
                       precision="w4a8", token=504, position=0, layer=0, nodes=4, schedule="paired",
                       norm_policy="stream", workload_batches=9586, replayed_batches=304,
                       projections=projections)


class Protocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trace, cls.observed = synthetic()

    def test_full(self):
        result = q.compare(self.observed, "w4a8", self.trace)
        self.assertEqual([r["rows"] for r in result["projections"]], [576, 576])

    def test_corrupted_vectors_and_boundary_rows(self):
        for name in q.VECTORS+("stored", "unpacked_i8"):
            with self.subTest(field=name), self.assertRaisesRegex(ValueError, name):
                obs = deepcopy(self.observed)
                row = obs["projections"][1]
                if name not in q.VECTORS:
                    row = row["samples"][-1]
                raw = bytearray.fromhex(row[name])
                raw[-1 if name in ("stored", "unpacked_i8", "activation_i8") else -4] ^= 1
                row[name] = raw.hex()
                q.compare(obs, "w4a8", self.trace)

    def test_misbound_or_incomplete(self):
        for path, value in (
            (("precision",), "w8a8"), (("token",), 0), (("position",), False), (("layer",), 1),
            (("workload_batches",), 9587), (("replayed_batches",), 305),
            (("projections", 1, "samples", 0, "row"), 1), (("projections", 0, "name"), q.DOWN),
            (("projections", 0, "tiles", 2, "batch"), 32),
            (("projections", 1, "tiles", 1, "instruction"), 1),
            (("projections", 0, "tiles", 1, "first"), 112), (("projections", 0, "tiles", 1, "rows"), 32),
            (("projections", 1, "tiles", 4, "node"), 0),
            (("projections", 0, "samples"), []), (("projections", 1, "output_f32le"), ""),
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                obs = deepcopy(self.observed)
                item = obs
                for p in path[:-1]:
                    item = item[p]
                item[path[-1]] = value
                q.compare(obs, "w4a8", self.trace)

    def test_no_success_output_after_partial_failure(self):
        out = StringIO()
        args = ["check", "--models", ".", "--probe", __file__]
        with patch.object(sys, "argv", args), patch.object(q, "check", side_effect=[{}, ValueError("second")]), \
                redirect_stdout(out), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as status:
            q.main()
        self.assertEqual(status.exception.code, 1)
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
