#!/usr/bin/env python3
"""Small CPU hook and arithmetic controls for the fixed layer-24 probe."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layer24_intervention as probe
from layer24_intervention import np, torch


class Block(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.input_layernorm = torch.nn.Identity()
        self.self_attn = torch.nn.Module()
        self.self_attn.o_proj = torch.nn.Identity()

    def forward(self, x):
        return x+self.self_attn.o_proj(self.input_layernorm(x))


class Intervention(unittest.TestCase):
    def setUp(self):
        self.block = Block()
        self.x = np.ones(576, dtype="<f4")
        self.y = np.full(576, 2, dtype="<f4")
        self.value = torch.from_numpy(self.x).view(1, 1, -1)

    def run_mode(self, mode):
        return probe.intervene(self.block, mode, self.x, self.y, lambda x: 4*x)

    def test_three_distinct_edges_and_restore(self):
        for mode, result in zip(probe.MODES, (2, 5, 3, 4, 2), strict=True):
            with self.run_mode(mode) as saved:
                output = self.block(self.value)
            self.assertTrue(torch.all(output == result).item())
            self.assertTrue((saved["norm_in"] == (2 if mode in ("B", "C") else 1)).all())
            self.assertTrue(torch.all(self.block(self.value) == 2).item())

    def test_single_substitution_and_cleanup(self):
        for bad in ("unknown", "A", "C"):
            with self.assertRaises(ValueError):
                with self.run_mode(bad):
                    self.block(self.value)
                    self.block(self.value)
            self.assertTrue(torch.all(self.block(self.value) == 2).item())
        with self.assertRaisesRegex(ValueError, "replacement input"):
            with self.run_mode("B"):
                self.block(self.value*2)
        self.assertTrue(torch.all(self.block(self.value) == 2).item())

    def test_partial_observation(self):
        with self.assertRaisesRegex(ValueError, "missing observation"):
            with self.run_mode("B"):
                pass
        self.assertTrue(torch.all(self.block(self.value) == 2).item())

    def test_current_and_historical_kv(self):
        # Two positions, each with 30 separate K and V tensors.
        prefix = np.zeros((2, probe.ref.SIZE), dtype="<f4")
        cache = [(torch.zeros((1, 3, 2, 64)), torch.zeros((1, 3, 2, 64))) for _ in range(30)]
        prefix[1, probe.ref.SLOTS["v"][-1]] = 1.
        cache[29][1][0, 2, 1, 63] = 1.
        self.assertEqual(len(probe.cache_sha(cache, prefix)), 64)
        cache[0][0][0, 0, 0, 0] = -0.
        with self.assertRaisesRegex(ValueError, "cache 0 k"):
            probe.cache_sha(cache, prefix)

    def test_late_coordinate_changes(self):
        target = np.zeros(probe.ref.SIZE, dtype="<f4")
        native = target.copy()
        trace = target.copy()
        i, j, k = probe.ref.SLOTS["h"][-3:]
        native[[i, j, 0]] = 0.001
        trace[[j, k, 0, -1]] = 0.001
        trace[probe.ref.SLOTS["x"][-1]] = 0.00009
        info = probe.summarize(trace, target, probe.mask(native, target))
        self.assertEqual(info["late_residuals"], dict(outside=2, retained=1, removed=1, introduced=1))
        self.assertEqual(info["logits"]["introduced"], 1)
        self.assertEqual(info["outside"], 4)
        self.assertEqual(info["late_offsets"], [j, k, probe.ref.SIZE-1])
        self.assertEqual(len(probe.LATE), 6912)
        for bad in (target.astype("f8"), target[:-1], np.full_like(target, np.nan)):
            with self.assertRaises(ValueError):
                probe.mask(bad, target)


if __name__ == "__main__":
    unittest.main()
