"""F64 edge cases and independent one-thread replay of the pinned diagnostics."""
from argparse import ArgumentParser
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import native_double as experiment
import check_native_double as audit
import resume_reference as ref


class Selection(unittest.TestCase):
    def test_score_order_and_open_boundary(self):
        y = np.array([-1., 7., 5., 2.])
        before = y.copy()
        same = experiment.bound(y, y)
        self.assertTrue(same["top2_match"])
        self.assertEqual((same["winner"],same["runner_up"],same["third"]), (1,2,3))
        self.assertEqual(same["pair_slack"], 2.)
        # Equal scores use the lower ID. Equality of a gap and twice the
        # radius does not prove stability under every such perturbation.
        edge = experiment.bound(np.array([-1., 6., 6., 2.]), y)
        self.assertTrue(edge["top2_match"])
        self.assertEqual(edge["slack"], 0.)
        lost = experiment.bound(np.array([-1., 5., 6., 2.]), y)
        self.assertFalse(lost["top1_match"])
        self.assertLess(lost["slack"], 0.)
        moved = experiment.bound(np.array([-1., 7., 3., 4.]), y)
        self.assertTrue(moved["top1_match"])
        self.assertFalse(moved["top2_match"])
        np.testing.assert_array_equal(y, before)

    def test_unstable_second(self):
        y = np.array([0., 10., 0.])
        row = experiment.bound(y, y)
        self.assertEqual(row["runner_up"], 0)
        self.assertGreater(row["slack"], 0.)
        self.assertEqual(row["pair_slack"], 0.)

    def test_missing_and_nonfinite(self):
        good = np.arange(3, dtype=np.float64)
        for bad in (good[:-1],good[:,None],np.array([5.,7.,np.nan]),
                    np.array([1.,3.,np.inf]),good.astype(np.int64)):
            for args in ((bad,good),(good,bad),(bad,bad)):
                with self.assertRaises(ValueError):
                    experiment.bound(*args)
        with self.assertRaises(ValueError):
            experiment.compare("empty", good, good, good, 0, [0]*508)

    def test_kv_and_field_edges(self):
        for j, field, n in ((0,"q",0),(1151,"q_rope",575),(1152,"k",0),(1216,"v",0),
                            (1471,"k",191),(1535,"v",191),(1536,"heads",0),(2112,"h",0),(3263,"x",575)):
            self.assertEqual(experiment.address(29*3264+j), dict(field=field,layer=29,index=n))
        self.assertEqual(experiment.address(147071), dict(field="logits",layer=None,index=49151))
        for bad in (-1, True,147072):
            with self.assertRaises(ValueError):
                experiment.address(bad)


def negative(plain, native):
    def changed(path, value):
        trial = deepcopy(plain)
        root = trial
        for key in path[:-1]:
            root = root[key]
        root[path[-1]] = value
        try:
            audit.verify(trial, native)
        except ValueError:
            return
        raise AssertionError(f"changed field accepted {path}")

    for x in (("measured_hardware",),("original_numeric_valid",)):
        changed(x, True)
    changed(("rtol",), 0.01)
    changed(("ranks","cached"), plain["ranks"]["cached"][:-1])
    for index, value in (("max_error",float("nan")),("position",5),("slack",0.),
                         ("second_lead",0.),("max_values",[0.,0.]),("scores",[2.,1.,1.]),
                         ("runner_up", True)):
        changed(("ranks","ordered",0,index), value)
    changed(("uncached","disagreements",0,"ordered"), 1000.)
    changed(("cached","exceptions",0,"offset"), -1)
    changed(("cached","exceptions"), [])
    changed(("witness","binary64"), 0.)
    changed(("ordered","weakest_pair","pair_slack"), 0.)
    changed(("uncached","original_exceptions","native_closer"), 0)


def run():
    parser = ArgumentParser(allow_abbrev=False)
    for key in ("source","runs","manifest","greedy","expected"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Selection)
    if not unittest.TextTestRunner().run(suite).wasSuccessful():
        raise ValueError("rank unit tests")
    case = "canonical-f32"
    old = args.runs/"d5-native-512/comparison.json"
    native = audit.load(old, audit.ORIGINAL)
    full = ref.index(args.runs/"dc076eb/long/full512.json", case)
    expected = audit.load(args.expected, args.sha256)
    audit.verify(expected, native)
    negative(expected, native)
    with TemporaryDirectory(prefix="double-diagnostic-") as tmp:
        path = Path(tmp)/"reference.bin"
        output = Path(tmp)/"new.json"
        ref.materialize(args.greedy/case/"full/validation.json", full, path)
        subprocess.run([sys.executable, "-IB", HERE/"native_double.py", "--source", args.source,
                        "--report", old, "--reference", path, "--manifest", args.manifest,
                        "--output", output], check=True)
        if args.expected.read_bytes() != output.read_bytes():
            raise ValueError("non-reproducible double diagnostics")
        audit.verify(audit.load(output, args.sha256), native)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        unittest.main()
    else:
        run()
