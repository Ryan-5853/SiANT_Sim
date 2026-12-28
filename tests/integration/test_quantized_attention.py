#!/usr/bin/env python3
"""Analytic attention checks, independent of model files and the native probe."""
from copy import deepcopy
import math
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_quantized_attention as a


def encoded(x):
    return struct.pack(f"<{len(x)}f", *x).hex()


def values(groups):
    return [x for x in groups for _ in range(64)]


def uniform(groups):
    return a.Row([0.]*576, [0.]*192, [0.]*192, values(groups), [1., 0.]*32)


BASE = (1., 4., -5.)


def boundary():
    # All scores are zero. The 129th value increases the mean by exactly one.
    history = [uniform(BASE)]*128+[uniform((130., 133., 124.)), uniform((999.,)*3)]
    query = encoded([0.]*576)
    blocks = []
    for i, batches in enumerate(((117, 126, 135), (120, 129, 138))):
        coords, states = [], []
        for h in range(9):
            group = h//3
            coords.append(dict(head=h, kv_head=group, node=group, batch=batches[group],
                               instruction=2+h%3, end_instruction=None if not i else 5+h%3))
            states.extend([0., 128+i]+[(BASE[group]+i)*(128+i)]*64)
        blocks.append(dict(first=128*i, count=(128, 1)[i], fresh=not i,
                           states_f32le=encoded(states), coordinates=coords))
    output = [x+1 for x in BASE for _ in range(3*64)]
    observed = dict(position=128, q_f32le=query, q_rope_f32le=query,
                    heads_f32le=encoded(output), blocks=blocks)
    return history, observed


class Attention(unittest.TestCase):
    def test_gqa_and_causal_boundary(self):
        rows, obs = boundary()
        states, heads = a.online(rows[127].q, rows[:128])
        self.assertEqual(len(states), 1)
        self.assertEqual(heads, [x for x in BASE for _ in range(3*64)])
        result = a.selection(obs, 128, rows)
        self.assertEqual([b["count"] for b in result["blocks"]], [128, 1])
        self.assertEqual(result, a.selection(obs, 128, rows[:129]))  # row 129 cannot contribute

    def test_boundary_and_group_errors(self):
        rows, valid = boundary()
        for path, bad in (
            ((1, "first"), 127), ((1, "count"), 128), ((1, "fresh"), True),
            ((0, "fresh"), 1), ((0, "coordinates", 3, "kv_head"), 0),
            ((1, "coordinates", 6, "node"), 1), ((1, "coordinates", 3, "batch"), 126),
            ((0, "coordinates", 0, "end_instruction"), 5),
            ((1, "coordinates", 0, "end_instruction"), None),
        ):
            obs = deepcopy(valid)
            item = obs["blocks"]
            for k in path[:-1]:
                item = item[k]
            item[path[-1]] = bad
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, str(path[-1])):
                a.selection(obs, 128, rows)
        valid["blocks"].pop()
        with self.assertRaisesRegex(ValueError, "block count"):
            a.selection(valid, 128, rows)

    def test_crossed_output_and_continuation_state(self):
        rows, valid = boundary()
        obs = deepcopy(valid)
        data = bytearray.fromhex(obs["heads_f32le"])
        data[3*256:4*256] = data[2*256:3*256]
        obs["heads_f32le"] = data.hex()
        with self.assertRaisesRegex(ValueError, "head 3 lane 0"):
            a.selection(obs, 128, rows)
        # Changing an internal mass bit must fail even if final heads are untouched.
        block = valid["blocks"][1]
        data = bytearray.fromhex(block["states_f32le"])
        data[4] ^= 1
        block["states_f32le"] = data.hex()
        with self.assertRaisesRegex(ValueError, r"block 1 states_f32le\[1\]"):
            a.selection(valid, 128, rows)

    def test_relative_phase_and_stable_exponent(self):
        query = ([8.]+[0.]*63)*9
        k0 = ([0.]*32+[1200.]+[0.]*31)*3
        k1 = ([1010.]+[0.]*63)*3
        rows = [a.Row(query, k, a.rotate(k, a.angles(i)), [v]*192, a.angles(i))
                for i, (k, v) in enumerate(((k0, 2.), (k1, -1.)))]
        # Both logits exceed 1000. Direct exp(logit) would overflow.
        ratio = math.exp(1200*math.sin(1)-1010)
        expected = (2*ratio-1)/(ratio+1)
        actual, residual = a.direct64(rows, relative=True)
        self.assertAlmostEqual(actual[0], expected, places=12)
        self.assertLess(residual, 1e-15)
        rows[0].k_rope[32] = 0.  # Only the already-rotated path should change.
        self.assertEqual(actual, a.direct64(rows, relative=True)[0])
        self.assertNotEqual(actual, a.direct64(rows, relative=False)[0])

    def test_fp64_detects_f32_cancellation(self):
        rows = [uniform((v,)*3) for v in (2.**24, 1., -(2.**24))]
        _, heads = a.online(rows[-1].q, rows)
        self.assertEqual(heads, [0.]*576)
        for relative in (True, False):
            result = a.diagnostic(rows, heads, relative)
            self.assertEqual(result["max_abs"], 1/3)

    def test_wrong_history_and_counts(self):
        ids = [504]*512
        metadata = dict(schema="siant-attention-probe-1", scope="embedding-through-layer0-heads",
                        model_id="HuggingFaceTB/SmolLM2-135M", precision="w8a8", nodes=4,
                        schedule="paired", norm_policy="stream", layer=0, positions=512, kv_block=128,
                        query_heads=9, kv_heads=3, dim=64, batches=74496, att_steps=11520, att_ends=4608,
                        input_ids=ids, rows=[], selections=[])
        for name, value, message in (
            ("input_ids", ids[1:]+[3575], "trajectory"), ("input_ids", ids[:-1], "trajectory"),
            ("kv_block", 127, "kv_block"), ("att_steps", 11519, "att_steps"),
            ("batches", 74495, "batches"), ("rows", [], "KV row count"),
        ):
            with self.subTest(field=name), self.assertRaisesRegex(ValueError, message):
                a.compare({**metadata, name: value}, "w8a8", ids, [])

    def test_half_rotation_and_dimensions(self):
        x = list(range(64))
        self.assertEqual(a.rotate(x, [0., 1.]*32), [-v for v in x[32:]]+x[:32])
        self.assertEqual(a.rotate(x, a.angles(0)), x)
        for vector, table in (([], [0.]*64), (x, []), (x[:-1], a.angles(1))):
            with self.assertRaises(ValueError):
                a.rotate(vector, table)
        with self.assertRaises(ValueError):
            a.online([0.]*576, [])


if __name__ == "__main__":
    unittest.main()
