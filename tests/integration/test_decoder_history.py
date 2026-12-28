#!/usr/bin/env python3
"""Small counterexamples for compact decoder history and position boundaries."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_decoder_history as history


class CompactHistory(unittest.TestCase):
    def setUp(self):
        self.parts = [b'{"batch":1}\n{"batch":2}\n', b'{"batch":3}\n']
        self.raw = b"".join(self.parts)
        positions = [dict(position=i, first_batch=first, last_batch=last,
                          batch_count=last-first+1, batches_bytes=len(block),
                          batches_sha256=sha256(block).hexdigest())
                     for i, (block, first, last) in enumerate(zip(self.parts, [1, 3], [2, 3]))]
        self.row = dict(key="test", batch_count=3, batches_bytes=len(self.raw),
                        ledger_sha256=sha256(self.raw).hexdigest(), positions=positions)

    def test_small_reads(self):
        with patch.object(history, "CHUNK", 3):
            history.check_ledger(BytesIO(self.raw), self.row)

    def test_trailing_and_truncated(self):
        for value in [b"", self.raw[:-1], self.raw + b"\n", self.raw + b"x"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                history.check_ledger(BytesIO(value), self.row)

    def test_bytes_and_digest(self):
        with self.assertRaisesRegex(ValueError, "changed batches"):
            history.check_ledger(BytesIO(self.raw.replace(b":2", b":4")), self.row)
        for field, value in [("ledger_sha256", "0"*64), ("batches_bytes", 2), ("batch_count", 2)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                history.check_ledger(BytesIO(self.raw), dict(self.row, **{field: value}))

    def test_segment_fields(self):
        for key, value in (("position", 0), ("first_batch", 2), ("last_batch", 4),
                           ("batches_bytes", 0), ("batch_count", 2), ("batches_sha256", "f"*64)):
            row = deepcopy(self.row)
            row["positions"][1][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                history.check_ledger(BytesIO(self.raw), row)

    def test_cut_inside_record_even_with_new_segment_hashes(self):
        row = deepcopy(self.row)
        # Shift one byte across a boundary. Both newline counts and the complete pin still match.
        parts = [self.parts[0] + self.parts[1][:1], self.parts[1][1:]]
        for pos, block in zip(row["positions"], parts):
            pos.update(batches_bytes=len(block), batches_sha256=sha256(block).hexdigest())
        with self.assertRaisesRegex(ValueError, "batch boundary"):
            history.check_ledger(BytesIO(self.raw), row)

    def test_typed_json(self):
        for value in [1, 1.0, "true", None]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                history.compare({"valid": True}, {"valid": value}, "typed")
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            json.loads('{"x":{"key":2,"key":3}}', object_pairs_hook=history.unique)
        with self.assertRaises(ValueError):
            history.encode({"value": float("nan")})

    def test_pin_omits_only_row_build(self):
        data = dict(results=[dict(self.row, build={"revision": "old"})],
                    measured_hardware=False, native_f32_checked=False)
        pin = history.stable_pin(data)
        data["results"][0]["build"]["revision"] = "new"
        self.assertEqual(history.stable_pin(data), pin)
        for key in ("measured_hardware", "native_f32_checked"):
            self.assertNotEqual(history.stable_pin(dict(data, **{key: True})), pin)
        data["results"][0]["positions"][-1]["batch_count"] += 1
        self.assertNotEqual(history.stable_pin(data), pin)


if __name__ == "__main__":
    unittest.main()
