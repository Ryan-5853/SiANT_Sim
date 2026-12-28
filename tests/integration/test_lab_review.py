"""Offline checks of the lab and delivery reconciliation rules."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/review"))
import lab_review
import numeric_results as nr


class Views(unittest.TestCase):
    def setUp(self):
        host = dict(schema="siant-host-archive-v1", files=312, sessions=8,
                    manifest_sha256="d"*64, compared_to_original=True, bytes=100)
        copy = dict(host, compared_to_original=False)
        inputs = dict(manifest_sha256=host["manifest_sha256"], files=313)
        compact = dict(attention_format="shared", review_sha256="a"*64, segments=216, records=218)
        source = dict(compact, attention_format="original")
        proof = dict(compact, browser=deepcopy(lab_review.EXPECTED))
        self.args = [host, copy, inputs, source, compact, proof]

    def test_original_and_copy(self):
        self.assertEqual(lab_review.reconcile(*self.args)["session_files"], 312)
        for which, key, value in ((0, "sessions", 7), (0, "compared_to_original", False),
                                  (1, "bytes", 99), (1, "compared_to_original", True),
                                  (2, "manifest_sha256", "c"*64), (2, "files", 312),
                                  (3, "review_sha256", "b"*64), (3, "attention_format", "shared"),
                                  (4, "attention_format", "original"), (5, "records", 217)):
            with self.subTest(which=which, key=key), self.assertRaises(ValueError):
                args = deepcopy(self.args)
                args[which][key] = value
                lab_review.reconcile(*args)

    def test_visible_records(self):
        for key in lab_review.EXPECTED:
            with self.subTest(key=key), self.assertRaises(ValueError):
                args = deepcopy(self.args)
                args[-1]["browser"][key] = None
                lab_review.reconcile(*args)

    def test_all_widths(self):
        lines = [f"{w} OK 218 HAL sessions and segments" for w in (1440, 390, 320, 768)]
        check = lambda rows: lab_review.screens("\n".join(rows))
        self.assertEqual(check(lines), [1440, 390, 320, 768])
        for rows in (lines[1:], lines+[lines[-1]], [s.replace("218", "217") for s in lines]):
            with self.assertRaises(ValueError):
                check(rows)


class Results(unittest.TestCase):
    def test_reports(self):
        t = ET.Element("testcase", name="integration.generation_replay", status="run")
        out = ET.SubElement(t, "system-out")
        expected = '{"schema":"siant-smollm2-generation-replay-1"}'
        out.text = 'step\n{"elements":22}\n'+expected+'\n'
        self.assertEqual(nr.report([t], "generation_replay")[1], (expected+"\n").encode())
        for bad in ([], [t, t]):
            with self.assertRaises(ValueError):
                nr.report(bad, "generation_replay")
        for marker in ("skipped", "failure", "error"):
            row = deepcopy(t)
            ET.SubElement(row, marker)
            with self.assertRaises(ValueError):
                nr.report([row], "generation_replay")
        for text in ("", '{}', expected+'\n'+expected, expected[:-1]+',"schema":"other"}'):
            with self.assertRaises(ValueError):
                out.text = text
                nr.report([t], "generation_replay")

    def test_replay_digests(self):
        # All paths in a sample are recorded strings. No path is resolved or opened.
        rev = "a"*40
        record = dict(hardware="lab-4.json", model="/nonexistent/w8a8/manifest.json",
                      revision=rev[:12], wall_time_ns=18)
        def derive(data):
            return nr.replay_digests({}, dict(build={}, experiment={}), dict(n=1), {}, data, rev)

        v = derive(record)
        self.assertEqual(v["summary"], v["result"])
        updated = derive(dict(record, wall_time_ns=19))
        self.assertEqual({k for k in v if v[k] != updated[k]}, {"summary", "result", "reference-check"})
        for fields in (dict(hardware="../lab-4.json"), dict(revision="b"*12), dict(model=""),
                       dict(wall_time_ns=True), dict(wall_time_ns=0)):
            with self.assertRaises(ValueError):
                derive(dict(record, **fields))


if __name__ == "__main__":
    unittest.main()
