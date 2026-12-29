"""Regression checks for the short Qwen summaries retained by the offline release."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/review"))
import qwen_results as q
import render


class Review(unittest.TestCase):
    def test_period(self):
        for a, expected in (([1, 2, 3]*3 + [1, 2], 3), ([1]*6, 1), ([1, 2, 1, 3]*3, 4),
                            ([1, 2, 1], None), ([3], None), ([], None), ([1, 2, 3, 4, 5, 1], None)):
            self.assertEqual(q.period(a), expected)
        repeated = [1, 2, 3, 4]*127
        self.assertEqual(q.period(repeated), 4)
        repeated[-1] += 1
        self.assertIsNone(q.period(repeated))

    def test_scores(self):
        first = dict(top1=0, top2=1, top2_values_f32le="0000c03f000080bf", logits_sha256="0"*64)
        self.assertEqual(q.decode(first, 2)["scores"], [1.5, -1.0])
        self.assertEqual(q.decode(first, 2)["gap"], 2.5)
        for bits in ("000080bf0000c03f", "0000807f00000000", "0000c03f0000c07f"):
            with self.assertRaises(ValueError):
                q.decode(dict(first, top2_values_f32le=bits), 2)

    def test_receipt_scope(self):
        names = q.pins()
        self.assertEqual(len(names), 8)
        self.assertEqual(names.keys(), q.FILES)
        for lane in q.LANES:
            for k in (*q.INPUTS, "reference.json"):
                self.assertRegex(names[f"{q.ROOT}/{lane}/{k}"], "^[a-f0-9]{64}$")

    @staticmethod
    def example():
        base, rev = "0"*40, "1"*40
        old = dict(revision=base[:12], type="Release", compiler="test compiler")
        build = dict(old, revision=rev[:12])
        manifest = dict(build=old, name="test", precision="w4a8")
        run = {key: "2"*64 for key in q.INPUTS}
        run["manifest.json"] = q.sha(q.replay.encode_manifest(manifest))
        trace = dict(precision="w4a8", build=old, run_sha256=run, requests=1111,
                     positions=512, selections=508, fed_back_tokens=507, last_selection_fed_back=False,
                     last_generated_id=7, stop_reason="max_new_tokens", eos_id=248044, elements=127139840,
                     generated_ids=[7]*508, differing_binary32=0, logits_sha256="3"*64,
                     native_comparison=False, state_comparison=False, measured_hardware=False, v01_loadable=False)
        pin = q.sha(q.replay.encode_reference(trace))
        original = (trace, manifest, dict(objects=607, requests=1111), pin)
        summary = dict(archive_valid=True, recomputed=False, raw_logits_checked=False,
                       precision="w4a8", positions=512, selections=508, stop_reason="max_new_tokens",
                       archived_differing_binary32=0, native_comparison=False, measured_hardware=False,
                       v01_loadable=False)
        runtime = {name: "4"*64 for name in q.RUNTIME}
        for name, path in q.SCRIPTS.items():
            runtime[name] = q.sha((q.SOURCE/path).read_bytes())
        live = q.expect_replay(trace, manifest, pin, build, runtime, rev)
        return original, summary, deepcopy(original[2]), live, rev

    def test_recorded_bytes(self):
        args = self.example()
        original, _, _, current, _ = args
        item = q.reconcile(*args)
        self.assertEqual(item["elements"], 127139840)
        trace, manifest, _, pin = original
        self.assertEqual(item["reference"], pin)
        self.assertNotEqual(item["replay"], pin)
        updated = dict(manifest, build=current["build"])
        payload = (json.dumps(updated, separators=(",", ":"))+"\n").encode()
        expected = dict(trace, build=current["build"], run_sha256=dict(trace["run_sha256"]))
        expected["run_sha256"]["manifest.json"] = q.sha(payload)
        self.assertEqual(item["replay"], q.sha(q.replay.encode_reference(expected)))

    def test_sorted_ctest_build_keeps_generator_order(self):
        original, summary, totals, emitted, revision = self.example()
        # The real generator writes revision, type, compiler. The CTest
        # receipt contains the same data sorted as compiler, revision, type.
        recorded = json.loads(json.dumps(emitted, sort_keys=True))
        self.assertNotEqual(list(emitted["build"]), list(recorded["build"]))
        actual = q.reconcile(original, summary, totals, recorded, revision)
        self.assertEqual(actual["replay"], emitted["reference_sha256"])
        wrong = dict(original[1], build=recorded["build"])
        recorded["run_sha256"]["manifest.json"] = q.sha(q.replay.encode_manifest(wrong))
        with self.assertRaises(ValueError):
            q.reconcile(original, summary, totals, recorded, revision)

    def test_rebound_or_partial_claim(self):
        args = self.example()
        for idx, key, value in (
                (1, "raw_logits_checked", True), (1, "archived_differing_binary32", False),
                (1, "positions", 8), (2, "objects", 606), (2, "requests", 1112),
                (3, "recomputed", False), (3, "last_selection_fed_back", True),
                (3, "reference_sha256", "0"*64), (3, "run_sha256", {}),
                (3, "archive_manifest_sha256", "0"*64), (3, "raw_logits_checked", 1),
                (3, "measured_hardware", True), (3, "state_comparison", True),
                (3, "eos_id", None), (3, "runtime_sha256", {})):
            bad = deepcopy(args)
            bad[idx][key] = value
            with self.subTest(idx=idx, key=key), self.assertRaises(ValueError):
                q.reconcile(*bad)
        for key in q.SCRIPTS:
            bad = deepcopy(args)
            bad[3]["runtime_sha256"][key] = "d"*64
            with self.assertRaises(ValueError):
                q.reconcile(*bad)
        with self.assertRaises(ValueError):
            q.reconcile(*args[:-1], "2"*40)

    def test_lanes_use_one_program(self):
        original, archive, totals, live, revision = self.example()

        def fake(_, key):
            if key.startswith("qwen_resources_"):
                return totals, b""
            if key.startswith("qwen_greedy_replay_"):
                item = deepcopy(live)
                if key.endswith("w8a8"):
                    item["runtime_sha256"]["siant-qwen-prefix-engine"] = "9"*64
                return item, b""
            return archive, b""

        with patch.object(q, "record", return_value=original), self.assertRaisesRegex(ValueError, "different Qwen"):
            q.receipts(None, [], revision, fake, render.checked_bytes)


if __name__ == "__main__":
    unittest.main()
