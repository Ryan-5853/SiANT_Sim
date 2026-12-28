#!/usr/bin/env python3
"""Standard-library regression checks for the frozen W4 combination design."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import combined_w4_plan as plan


class Design(unittest.TestCase):
    def test_priority_and_deduplication(self):
        scores = {k: {"predictions": 129, "mean_kl": .25} for k in reversed(plan.GROUPS)}
        self.assertEqual(plan.selected(scores), "row")
        self.assertEqual(plan.reporting("row"), ["row", "both"])
        self.assertEqual(plan.reporting("both"), ["row", "both"])
        scores["ffn"]["mean_kl"] = .125
        self.assertEqual(plan.selected(scores), "ffn")
        self.assertEqual(plan.reporting("ffn"), ["row", "both", "ffn"])
        scores["qkv"]["mean_kl"] = .125
        self.assertEqual(plan.selected(scores), "qkv")

    def test_wrong_population_and_nonfinite(self):
        scores = {k: {"predictions": 129, "mean_kl": .25} for k in plan.GROUPS}
        for field, value in (("predictions", 128), ("mean_kl", float("nan")),
                             ("mean_kl", float("inf")), ("mean_kl", -.1)):
            wrong = deepcopy(scores)
            wrong["row"][field] = value
            with self.assertRaises(ValueError):
                plan.selected(wrong)
        del scores["both"]
        with self.assertRaises(ValueError):
            plan.selected(scores)

    def test_disjoint_splits_and_reuse(self):
        partitions = {"samples": (8, 74), "holdout": (24, 284), "calibration": (24, 306), "selection": (12, 129)}
        ids = {}
        index = 100
        for name, (count, size) in partitions.items():
            lengths = [size//count + int(i < size % count) for i in range(count)]
            ids[name] = [[index+i]*(length+1) for i, length in enumerate(lengths)]
            index += count
        first = plan.lock.PROMPT + [7042, 30]
        ids["samples"][1].extend([101]*(len(ids["samples"][0])-len(first)))
        ids["samples"][0] = first
        self.assertEqual(plan.overlap(ids), dict(sentences=0, equal_inputs=0, longest_common_token_span=0))
        shared = ids["selection"][0]
        self.assertEqual(len(shared), len(ids["holdout"][-1]))
        ids["holdout"][-1] = shared[:-1] + [0]
        self.assertEqual(plan.overlap(ids)["equal_inputs"], 1)
        ids["holdout"][-1] = shared
        with self.assertRaisesRegex(ValueError, "reused sentence"):
            plan.overlap(ids)

    def test_token_weighting_and_alignment(self):
        digest = "a"*64
        def record(labels, divergence=None):
            steps = [dict(top1=0, label=y, nll=1., logits_sha256=digest) for y in labels]
            if divergence is not None:
                for step in steps:
                    step["kl"] = divergence
            return dict(steps=steps, logits_sha256=digest)
        ids = [[1, 2], [3, 4, 5]]
        rows = [{plan.TEACHER: record(row[1:]), "row": record(row[1:], float(i))}
                for i, row in enumerate(ids)]
        result = plan.summarize(rows, ids, ["row"])
        self.assertEqual(result["row"]["mean_kl"], 2/3)
        self.assertEqual(result["row"]["top1_equal"], 3)
        rows[1]["row"]["steps"][0]["label"] = 3
        with self.assertRaises(ValueError):
            plan.summarize(rows, ids, ["row"])


if __name__ == "__main__":
    unittest.main()
