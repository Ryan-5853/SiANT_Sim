"""Small standalone tests for the offline D5 sequential archive checks."""
from argparse import ArgumentParser
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_sequential_native as check


def make_point(x, y):
    error, allowed = abs(x-y), 0.0001+0.001*abs(x)
    return dict(position=6, layer=29, field="k", index=191, head=2, lane=63, ordered=x, native=y,
                allowed=allowed, absolute_error=error, ratio=error/allowed, layer_producer_batch=1234)


def make_route(greedy=False):
    ids = check.PREFIX[:5] + [12]*507 if greedy else check.PREFIX
    raw = dict(input_ids=ids, generated_ids=[12]*508 if greedy else [], kv_sha256="1"*64,
               logits_sha256="2"*64, hidden_states_sha256="3"*64)
    steps = [dict(input_id=x, ordered=dict(top1=12), native=dict(top1=12)) for x in ids]
    route = dict(use_cache=True, calls=len(ids), chunk_size=1, plain=raw, observed=deepcopy(raw), steps=steps)
    if greedy:
        route.update(selections=508, selection_matches=508)
    return route


class Evidence(unittest.TestCase):
    def test_checkpoint_at_last_lane(self):
        item = make_point(0., -0.001953125)
        self.assertEqual(check.point(item, 7), (6, 29, 2, 191))
        for patch in (dict(index=192), dict(head=3), dict(layer=30), dict(position=7),
                      dict(lane=62), dict(index=True), dict(ordered=0.1), dict(native=float("inf")),
                      dict(layer_producer_batch=0), dict(absolute_error=0.0), dict(allowed=0.001)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                check.point(dict(item, **patch), 7)

    def test_reference_direction_and_inside(self):
        # Only the allowance based on ordered=1.0 detects this difference.
        item = make_point(1., 1.+9232*2.**-23)
        self.assertLess(item["absolute_error"], 0.0001+0.001*abs(item["native"]))
        check.point(item, 7)
        exact = make_point(-0., 0.)
        check.point(exact, 7, outside=False)
        with self.assertRaises(ValueError):
            check.point(exact, 7)

    def test_disjoint_intervals(self):
        item = make_point(0., 1.)
        item.update(gap=0.9988, gap_numerator=2497, gap_denominator=2500)
        check.witness(item, 7)
        with self.assertRaises(ValueError):
            check.witness(dict(item, gap_numerator=2496), 7)
        with self.assertRaises(ValueError):
            check.witness(make_point(0., 2.**-13), 7)

    def test_rank_codes_and_ties(self):
        tie = dict(top1=0, top2=49151, top1_f32le="00000080", top2_f32le="00000000", gap=0.)
        check.rank(tie)
        for patch in (dict(top1=1, top2=0), dict(top1=49151), dict(top1_f32le="0000807f"),
                      dict(top1_f32le="0000c07f"), dict(top2=49152), dict(gap=1.)):
            with self.assertRaises(ValueError):
                check.rank(dict(tie, **patch))

    def test_single_token_from_first_call(self):
        route = make_route()
        check.history("short", route)
        for patch in (dict(chunk_size=5), dict(use_cache=False), dict(calls=6)):
            with self.assertRaises(ValueError):
                check.history("short", dict(route, **patch))
        route["observed"]["kv_sha256"] = "4"*64
        with self.assertRaises(ValueError):
            check.history("short", route)

    def test_greedy_feedback_and_last_selection(self):
        route = make_route(True)
        check.history("greedy", route)
        route["steps"][-1]["native"]["top1"] = 9
        with self.assertRaises(ValueError):
            check.history("greedy", route)
        route = make_route(True)
        route["observed"]["generated_ids"][0] = route["plain"]["generated_ids"][0] = 0
        with self.assertRaises(ValueError):
            check.history("greedy", route)

    def test_report_digest_and_canonical_form(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/"small.json"
            path.write_bytes(b"{}\n")
            digest = check.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(check.load(path, digest), {})
            with self.assertRaises(ValueError):
                check.load(path, "0"*64)
            path.write_bytes(b"{ }\n")
            with self.assertRaises(ValueError):
                check.load(path, check.sha256(path.read_bytes()).hexdigest())


def replay():
    parser = ArgumentParser(description="Reproduce the failed F32 comparisons from BF16 weights",
                            allow_abbrev=False)
    for name in ("source", "runs"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    options = parser.parse_args(sys.argv[2:])
    worker = Path(__file__).resolve().with_name("sequential_native.py")
    with TemporaryDirectory(prefix="native-steps-") as stage:
        report = Path(stage)/"replay.json"
        subprocess.run([sys.executable, "-IB", worker, "--runs", options.runs, "--source", options.source,
                        "--output", report], check=True)
        data = check.load(report, options.sha256)
        check.verify(data)
        print("sequential archive reproduced, numeric_valid =", data["numeric_valid"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--replay"]:
        replay()
    else:
        unittest.main()
