#!/usr/bin/env python3
"""Standard-library tests for the diagnostic comparison of greedy runs."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/reference"))
import smollm2_greedy as greedy


class Paths(unittest.TestCase):
    def test_stop(self):
        self.assertEqual(greedy.validate_tokens([0]), "eos")
        self.assertEqual(greedy.validate_tokens([7]*507+[0]), "eos")
        self.assertEqual(greedy.validate_tokens([49151]*508), "max_new_tokens")
        for bad in ([], [12], [False], [True, 0], [-1, 0], [49152, 0], [0, 9, 0], [1]*509):
            with self.subTest(bad=bad[:3]), self.assertRaises(ValueError):
                greedy.validate_tokens(bad)

    def test_period(self):
        for tokens, size, count in (([5, 6]*2, None, 0), ([2]*6, 1, 6),
                                    ([1, 7]+[6, 7]*3, 2, 7), ([5, 6]*6, 2, 12),
                                    ([1, 2, 3]*5+[0], None, 0)):
            with self.subTest(tokens=tokens):
                self.assertEqual(greedy.repetition(tokens), dict(period=size, suffix_tokens=count))

    def test_shared_and_distinct_histories(self):
        # After index 1 the native free sequence and the conditional prediction need not agree.
        result = greedy.compare([3, 1, 5, 0], [3, 0], [3, 0, 5, 0])
        self.assertEqual(result["common_prefix"], 1)
        self.assertEqual(result["first_difference"], dict(output_index=1, input_position=5, native=0, actual=1))
        self.assertEqual(result["teacher_top1_matches"], 3)
        self.assertIsNone(greedy.compare([0], [0], [1])["first_difference"])
        self.assertEqual(greedy.compare([0], [1, 0], [1])["common_prefix"], 0)
        for guesses in ([], [0, 1], [-1], [True], [49152]):
            with self.subTest(guesses=guesses), self.assertRaises(ValueError):
                greedy.compare([0], [0], guesses)


class Binding(unittest.TestCase):
    def fixture(self, root, run_change=None, ref_change=None):
        key = "canonical-f32"
        common = dict(schema_version=1, revision=greedy.REVISION, precision="f32", prompt_ids=greedy.PROMPT,
                      generated_ids=[7, 0], numeric_valid=True, measured_hardware=False, max_new_tokens=508,
                      image_sha256=greedy.IMAGES[key], validation_sha256="1"*64,
                      elements=882432, differing_binary32=0)
        ref = dict(common, reference="siant-numpy-ordered-binary32-v1", forced_ids=[],
                   numeric_checked=True, input_ids=greedy.PROMPT+[7])
        ref.update(ref_change or {})
        raw = json.dumps(ref).encode()
        run = dict(common, reference_sha256=sha256(raw).hexdigest(), sampling="greedy", past=6,
                   status="OK", eos_id=0, generated_count=2, position_limit=512, corpus_sha256="3"*64,
                   stop_reason="eos", timing_identical=True, overflow_position_rejected=513)
        run.update(run_change or {})
        path = root/key
        (path/"full").mkdir(parents=True, exist_ok=True)
        (path/"full/reference-check.json").write_bytes(raw)
        (path/"context-report.json").write_bytes(json.dumps(run).encode())
        return greedy.compact(root, key, "3"*64)

    def test_normal(self):
        with TemporaryDirectory() as tmp:
            ids, binding = self.fixture(Path(tmp))
            self.assertEqual(ids, [7, 0])
            self.assertEqual(binding["image_sha256"], greedy.IMAGES["canonical-f32"])

    def test_run(self):
        with TemporaryDirectory() as tmp:
            for k, v in (("image_sha256", greedy.IMAGES["balanced-w8a8"]), ("past", 7),
                         ("corpus_sha256", "4"*64), ("generated_count", 1), ("timing_identical", False),
                         ("reference_sha256", "1"*64), ("stop_reason", "max_new_tokens"), ("status", "FAIL"),
                         ("overflow_position_rejected", 512), ("eos_id", 7), ("position_limit", 6)):
                with self.subTest(k=k), self.assertRaises(ValueError):
                    self.fixture(Path(tmp), run_change={k: v})

    def test_rehashed_reference(self):
        with TemporaryDirectory() as tmp:
            for k, v in (("input_ids", greedy.PROMPT+[7, 0]), ("numeric_valid", False),
                         ("numeric_checked", False), ("validation_sha256", "4"*64),
                         ("measured_hardware", True), ("differing_binary32", 1), ("forced_ids", [7]),
                         ("generated_ids", [5, 0]), ("elements", 42), ("precision", "w8a8")):
                with self.subTest(k=k), self.assertRaises(ValueError):
                    self.fixture(Path(tmp), ref_change={k: v})


class Archives(unittest.TestCase):
    def test_timing_contract(self):
        import check_context_archive as archive
        full = dict(mode="full", executed_numeric=True, numeric_checked=False, numeric_valid=None,
                    generated_ids=[4, 5], replayed_ids=[], positions=[1, 2], wall_time_ns=10, sim_time_ns=100)
        timing = dict(full, mode="timing", executed_numeric=False, generated_ids=[], replayed_ids=[4, 5],
                      wall_time_ns=2)
        archive.trajectory(full, timing)
        for name, value in (("mode", "full"), ("executed_numeric", True), ("positions", [1, 1]),
                            ("numeric_valid", True), ("sim_time_ns", 101)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                archive.trajectory(full, dict(timing, **{name: value}))

    def test_prediction_rows(self):
        import check_context_archive as archive
        score = dict(logits_sha256="7"*64, min_gap_index=1, min_gap=0.0, exact_ties=1, top1=[5, 1])
        self.assertEqual(archive.prediction(score, 2), [5, 1])
        for name, value in (("top1", [5]), ("top1", [5, -1]), ("top1", [5, 49152]), ("min_gap", -1),
                            ("min_gap", float("inf")), ("exact_ties", 0), ("min_gap_index", 2)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                archive.prediction(dict(score, **{name: value}), 2)

    def test_feedback_offset(self):
        import check_context_archive as archive
        inputs = greedy.PROMPT+[22]
        points = [dict(position=i, input_id=value, numeric_valid=True, first_mismatch=None,
                       differing_binary32=0, elements=147072, reference_greedy=dict(id=token),
                       greedy=dict(id=token)) for i, (value, token) in
                  enumerate(zip(inputs, [10, 11, 12, 13, 22, 0], strict=True))]
        archive.samples(points, inputs, [22, 0])
        for bad in (points[:-1], points[:4]+[dict(points[4], greedy=dict(id=21))]+points[5:],
                    points[:-1]+[dict(points[-1], position=4)], points[:-1]+[dict(points[-1], differing_binary32=1)]):
            with self.assertRaises(ValueError):
                archive.samples(bad, inputs, [22, 0])


if __name__ == "__main__":
    unittest.main()
