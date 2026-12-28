#!/usr/bin/env python3
"""Exercise the F32 archive join without a model, simulator or historical archive."""
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_ordered_f32_512 as check
from test_ordered_greedy_512 import Synthetic, lane


class F32Join(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = check.ordered.generate(Synthetic(), 6)
        # The six-position fixture has constant 4 in h and 5 in x, all 30 layers.
        h = sha256(lane(4)*9*6).digest()
        x = sha256(lane(5)*9*6).digest()
        cls.anchors = dict(residuals_sha256=sha256((h+x)*30).hexdigest(),
                           kv_sha256=cls.result["kv_sha256"], kv_steps_sha256=cls.result["kv_steps_sha256"])

    def setUp(self):
        self.data = deepcopy(self.result)
        self.full = deepcopy(self.result)
        self.hosts = {k: deepcopy(self.result) for k in ("paired", "pipeline")}
        self.meta = {"sha256": {"keys.bin": self.result["keys_sha256"],
                                "values.bin": self.result["values_sha256"]}}

    def compare(self):
        with patch.object(check.ref, "LIMIT", 6), patch.object(check, "ANCHORS", self.anchors):
            return check.compare(self.data, self.full, self.hosts, self.meta)

    def test_small_trace(self):
        residuals = self.compare()
        self.assertEqual(residuals, self.anchors["residuals_sha256"])
        with patch.object(check.ref, "LIMIT", 6), patch.object(check.ordered, "PICKS", (0, 4, 5)):
            d = check.summarize(self.data, {}, residuals)
        self.assertEqual((d["precision"], d["selections"], d["fed_back_tokens"]), ("f32", 2, 1))
        self.assertFalse(d["native_comparison"])
        self.assertFalse(d["hardware_verified"])
        self.assertFalse(any("wave" in s for s in d["matched"]))
        self.assertEqual([s["input_id"] for s in d["samples"]], [504, 314, 19])
        self.assertTrue(set(d).isdisjoint({"steps", "kv_steps", "generated_ids", "input_ids"}))

    def test_missing_or_inconsistent_host(self):
        self.hosts["pipeline"]["steps"][4]["top2_f32le"] = "00000000"
        with self.assertRaisesRegex(ValueError, "pipeline position 4 top2_f32le"):
            self.compare()
        del self.hosts["pipeline"]
        with self.assertRaisesRegex(ValueError, "Host schedules"):
            self.compare()

    def test_wrong_feedback_and_negative_zero(self):
        self.hosts["paired"]["generated_ids"].pop()
        with self.assertRaisesRegex(ValueError, "paired generated_ids"):
            self.compare()
        self.full["steps"][5]["top1_f32le"] = "00000000"
        with self.assertRaisesRegex(ValueError, "Full position 5 top1_f32le"):
            self.compare()

    def test_residual_order_and_length(self):
        layers = self.data["residual_sha256"]
        layers[29]["h"], layers[29]["x"] = layers[29]["x"], layers[29]["h"]
        with self.assertRaisesRegex(ValueError, "residuals_sha256"):
            self.compare()
        layers.pop()
        with self.assertRaisesRegex(ValueError, "residual layer count"):
            self.compare()

    def test_two_kv_layouts(self):
        self.data["kv_steps"].reverse()
        with self.assertRaisesRegex(ValueError, "KV row order"):
            self.compare()
        self.data["kv_steps_sha256"] = sha256(b"".join(bytes.fromhex(v)
                                                     for v in self.data["kv_steps"])).hexdigest()
        with self.assertRaisesRegex(ValueError, "independent F32 archive kv_steps_sha256"):
            self.compare()
        self.meta["sha256"]["values.bin"] = self.meta["sha256"]["keys.bin"]
        with self.assertRaisesRegex(ValueError, "Full KV values.bin"):
            self.compare()

    def test_rejects_unknown_archive_after_generation_without_success_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp)/"dc076eb/long/full512.json"
            index.parent.mkdir(parents=True)
            index.write_bytes(b"{}")
            model = SimpleNamespace(precision="f32", spec={"image": {"sha256": check.IMAGE}})
            output = StringIO()
            with patch.object(sys, "argv", ["test", "--models", tmp, "--runs", tmp]), \
                 patch.object(check.assets, "locked"), patch.object(check.cpu, "Image", return_value=model), \
                 patch.object(check.ordered, "generate", return_value=self.data) as generate, \
                 redirect_stdout(output), self.assertRaisesRegex(ValueError, "reviewed full512"):
                check.main()
            generate.assert_called_once()
            self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
