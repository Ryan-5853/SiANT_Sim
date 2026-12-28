#!/usr/bin/env python3
"""Tiny post-attention layer tests. Requires the project's reference NumPy environment."""
from io import BytesIO, StringIO
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_quantized_layer0 as check

# Fixed binary32 results from the existing ordered CPU Image on this two-lane fixture.
EXPECTED = {
    "embedding": "0000003f000000bf", "heads": "0000003f000000bf", "o": "0000003f000000bf",
    "h": "0000803f000080bf", "post_norm": "acff7f3facff7fbf",
    "gate": "adff7f3fadff7fbfadffff3fadffffbf", "up": "adff7f3fadff7f3fadff7fbfadff7fbf",
    "silu": "5a263b3fa4b289be907be13fe62074be", "product": "1d263b3f77b289be477be1bf9720743e",
    "down": "04aa7f3f8a4cc3bf", "x": "02d5ff3f45a621c0",
}


def tiny_layer():
    data, spec = BytesIO(), []

    def add(name, dtype, shape, values):
        raw = struct.pack(f"<{len(values)}{'b' if dtype == 'i8' else 'f'}", *values)
        spec.append(dict(name=name, dtype=dtype, shape=shape, offset=data.tell(), bytes=len(raw)))
        data.write(raw)

    add(check.image.EMBED, "i8", [1, 2], [1, -1])
    add(check.image.EMBED+".scale", "f32", [1], [.5])
    add(check.scalar.LAYER+"post_attention_layernorm.weight", "f32", [2], [1., 1.])
    for name, rows in (("o", [[1, 0], [0, 1]]),
                       ("gate", [[1, 0], [0, 1], [1, -1], [-1, 1]]),
                       ("up", [[1, 0], [1, 0], [0, 1], [0, 1]]),
                       ("down", [[1, -1, 0, 0], [0, 0, 1, 1]])):
        key = check.MATRICES[name]
        add(key, "i8", [len(rows), len(rows[0])], sum(rows, []))
        add(key+".scale", "f32", [len(rows)], [1.]*len(rows))
    return check.scalar.Layer(data, spec)


def single(raw, width, kind="i8", scale=1.):
    layer = check.scalar.Layer(BytesIO(raw+struct.pack("<f", scale)), [
        dict(name="w", shape=[1, width], dtype=kind, offset=0, bytes=len(raw)),
        dict(name="w.scale", shape=[1], dtype="f32", offset=len(raw))])
    return check.Projection(layer, "w")


class Arithmetic(unittest.TestCase):
    def test_every_stage_and_residual(self):
        model = check.PostAttention(tiny_layer())
        detail = {}
        got = model.step(0, [.5, -.5], detail)
        self.assertEqual(set(detail), {"o", "gate", "up", "down"})
        self.assertEqual({k: check.packed("f", values).hex() for k, values in got.items()}, EXPECTED)
        self.assertEqual(model.step(0, [.5, -.5]), got)
        with self.assertRaises(ValueError):
            model.step(1, [.5, -.5])

    def test_i32_beyond_exact_single_precision(self):
        # 24,774,017 is odd and larger than 2**24. Dequantization rounds *after* the sum.
        detail = {}
        y = single(b"\x7e"+b"\x7f"*1535, 1536).apply([127.]*1536, detail)
        self.assertEqual(detail["first_dot"], 24774017)
        self.assertEqual(y, [24774016.])
        self.assertEqual(single(b"\x97", 2, "i4", .5).apply([127., -127.]), [889.])
        self.assertEqual(single(b"\x97", 2, "i4").apply([0., 0.]), [0.])

    def test_bad_code_scale_width_and_shape(self):
        with self.assertRaisesRegex(ValueError, "I32 bound"):
            single(b"", (1 << 31)//127**2+1)
        for raw, width, kind in ((b"\x80", 1, "i8"), (b"\x80", 2, "i4"), (b"\x07", 0, "i4")):
            with self.assertRaises(ValueError):
                single(raw, width, kind)
        with self.assertRaises(ValueError):
            single(b"\x7f", 1, scale=0.).apply([1.])
        with self.assertRaises(ValueError):
            single(b"\x7f", 1).apply([])
        with self.assertRaises(ValueError):
            single(b"\x7f", 1).apply([float("inf")])

    def test_wrong_accumulator_is_detected(self):
        projection = single(b"\x07", 1)
        wrong = check.np.array([888], dtype=check.np.int32)
        with patch.object(check.np, "matmul", return_value=wrong), self.assertRaisesRegex(ValueError, "row 0 I32"):
            projection.apply([127.], {})


def blank(position):
    group = position//128
    expected = {k: [0.]*n for k, n in check.WIDTHS.items()}
    vectors = {k+"_f32le": "00000000"*len(v) for k, v in expected.items()}
    row = dict(position=position, batches=304+9*group, silu_batch=249+9*group)
    extra = dict(position=position)
    for k in ("heads_f32le", "h_f32le", "x_f32le"):
        row[k] = vectors.pop(k)
    extra.update(vectors)
    return row, extra, expected


class Trace(unittest.TestCase):
    def test_position_groups_and_coverage(self):
        for p in (*check.SAMPLES, 29, 510):
            fields = check.compare_row(p, *blank(p))
            self.assertEqual(sum(map(len, fields.values())), 10176*4)
        with self.assertRaisesRegex(ValueError, "position"):
            check.compare_row(127, *blank(128))
        for name in ("batches", "silu_batch"):
            row, middle, expected = blank(384)
            row[name] -= 9
            with self.assertRaisesRegex(ValueError, name):
                check.compare_row(384, row, middle, expected)

    def test_all_intermediate_bytes_and_signed_zero(self):
        # Position 350 is intentionally outside the set with saved diagnostics.
        for name in check.WIDTHS:
            row, middle, expected = blank(350)
            field = name+"_f32le"
            item = row if field in row else middle
            item[field] = item[field][:-8]+"00000080"
            with self.subTest(tensor=name), self.assertRaisesRegex(ValueError, name+r"\["):
                check.compare_row(350, row, middle, expected)

    def test_silu_not_overwritten_by_product(self):
        row, middle, expected = blank(12)
        expected["silu"][200] = 1.
        with self.assertRaisesRegex(ValueError, r"silu\[200\]"):
            check.compare_row(12, row, middle, expected)
        del middle["silu_f32le"]
        with self.assertRaisesRegex(ValueError, "intermediate fields"):
            check.compare_row(12, row, middle, expected)

    def test_frozen_prefix_and_full_selection_list(self):
        ids = [504]*512
        valid = dict(schema="siant-layer0-probe-1", scope="embedding-through-layer0-residual",
                     model_id="HuggingFaceTB/SmolLM2-135M", precision="w8a8", nodes=4, schedule="paired",
                     norm_policy="stream", layer=0, positions=512, kv_block=128, hidden=576, intermediate=1536,
                     batches=162560, rows=[{}]*512, selections=[{}]*512, input_ids=ids)
        check.header(valid, "w8a8", ids)
        for name, value in (("batches", 162559), ("input_ids", ids[:-1]+[3575]), ("precision", "w4a8"),
                            ("rows", [{}]*511), ("selections", [{}]*9), ("layer", False)):
            with self.subTest(field=name), self.assertRaises(ValueError):
                check.header({**valid, name: value}, "w8a8", ids)

    def test_no_partial_success(self):
        out = StringIO()
        args = ["check", "--models", ".", "--timing", ".", "--probe", __file__]
        with patch.object(sys, "argv", args), patch.object(check.attention.stream_timing, "read", return_value={}), \
                patch.object(check, "check", side_effect=[{}, ValueError("forced failure")]), \
                redirect_stdout(out), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as code:
            check.main()
        self.assertEqual(code.exception.code, 1)
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
