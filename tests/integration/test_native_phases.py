#!/usr/bin/env python3
"""Exercise exposure accounting, matched comparisons and optional pinned-data mutations."""
from argparse import ArgumentParser
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_native_phases as check

CYCLE = [504, 3575, 282, 4649, 314, 260, 3575, 282, 260, 1798, 30, 198, 198]


class Phase(unittest.TestCase):
    def test_minimal_input_period(self):
        seq = (CYCLE*40)[:512]
        self.assertEqual(check.cycle(seq), CYCLE)
        for bad in (seq[:-1], seq[:-1]+[42], [198]*512, (list(range(13))*40)[:512]):
            with self.assertRaises(ValueError):
                check.cycle(bad)

    def test_denominators_and_incomplete_prefill(self):
        counts = [0]*512
        counts[0] = 97920
        d = check.profile(counts, True)
        self.assertEqual(d["elements"], 75104256)
        self.assertEqual(d["by_phase"]["positions"], [40]*5+[39]*8)
        self.assertEqual(d["by_phase"]["elements"], [40*147072-49152]*4+[40*147072]+[5735808]*8)
        self.assertEqual(d["by_phase"]["outside"], [97920]+[0]*12)
        self.assertEqual(check.profile(counts, False)["elements"], 75300864)
        for invalid in (97921, -1, True):
            with self.assertRaises(ValueError):
                check.profile([invalid]+counts[1:], True)

    def test_excluding_rows_is_not_excluding_pairs(self):
        counts = [0]*512
        counts[11], counts[12], counts[24], counts[38] = 5, 2, 5, 5
        result = check.sensitivity(counts, False)
        self.assertEqual(result["excluded"], [{"position": 11, "outside": 5}, {"position": 24, "outside": 5}])
        self.assertEqual(result["remaining"]["all"]["outside"], 7)
        self.assertEqual(result["remaining"]["second"]["positions"], 39)
        self.assertEqual(result["remaining_pairs"], dict(pairs=37, elements_each=5441664, first=0,
                                                          second=5, first_more=0, equal=36, second_more=1))
        self.assertEqual(sum(s["all"]["elements"] for s in result["blocks"]), 75300864)

    def test_only_shared_coordinates(self):
        p0_logit, p0_hidden = (0, None, "logits", 1), (0, 0, "x", 1)
        a, b = (11, 17, "h", 95), (11, 18, "h", 95)
        sets = dict(uncached=[p0_logit, p0_hidden, a], cached=[p0_hidden, b], sequential=[p0_logit, p0_hidden, a])
        result = check.intersection(sets)
        self.assertEqual(result["union"], 3)
        self.assertEqual(result["intersections"]["uncached+cached+sequential"]["outside"], 1)
        self.assertEqual(result["intersections"]["uncached+sequential"]["first"], 1)


class Pinned(unittest.TestCase):
    runs = None

    @classmethod
    def setUpClass(cls):
        cls.files, cls.full = check.load(cls.runs)

    def test_original_scalar_evidence(self):
        report = check.audit(self.files, self.full)
        self.assertIs(report["numeric_valid"], False)
        self.assertEqual(report["common_domain"]["intersections"]["uncached+cached+sequential"]["outside"], 165)
        self.assertEqual(len(report["uncached_interventions"]), 10)
        # Additional diagnostic. The two tolerance intervals may be disjoint even after trimming.
        for name, table in check.exception_sets(self.files).items():
            removed = {x["position"] for x in report["native_to_ordered"][name]["excluded"]}
            outside = []
            for point in table.values():
                x, y = Fraction(point["native"]), Fraction(point["ordered"])
                margin = 10000*abs(x-y)-2-10*(abs(x)+abs(y))
                self.assertEqual(margin, 10000*check.sequential.separation(point))
                if margin > 0:
                    outside.append(point["position"])
            expected = dict(uncached=(27, 6), cached=(24, 4), sequential=(44, 7))
            self.assertEqual((len(outside), sum(p not in removed for p in outside)), expected[name])

    def test_damaged_join(self):
        for path, value in (
            (("native", "common_outside_by_position", 37), 0),
            (("native", "atol"), 0.0002),
            (("double", "uncached", "disagreements", 0, "offset"), 0),
            (("double", "cached", "disagreements", 0, "native"), -0.045146964490413666),
            (("sequential", "routes", "greedy", "steps", 40, "ordered_sha256"), "f"*64),
            (("uncached", "runs", "only_rms", "outside_by_position", 37), 123),
        ):
            with self.subTest(path=path):
                files = dict(self.files)
                files[path[0]] = deepcopy(files[path[0]])
                dest = files
                for part in path[:-1]:
                    dest = dest[part]
                dest[path[-1]] = value
                with self.assertRaises(ValueError):
                    check.audit(files, self.full)
        full = deepcopy(self.full)
        full["steps"][37]["top1_f32le"] = "00000000"
        with self.assertRaisesRegex(ValueError, "ordered history"):
            check.audit(self.files, full)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Phase)
    if args.runs:
        Pinned.runs = args.runs
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(Pinned))
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
