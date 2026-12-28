#!/usr/bin/env python3
"""Synthetic checkpoint and archive mutation tests. No external model or saved runs."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_ordered_greedy_512 as check


def tag(layer, head, p):
    return 1+10000*layer+1000*head+p


def lane(value):
    return struct.pack("<f", value)*64


class Synthetic:
    def __init__(self, eos=None):
        self.cache = [[] for _ in range(30)]
        self.seen = []
        self.eos = eos

    def step(self, token):
        p = len(self.seen)
        self.seen.append(token)
        layers = []
        for i, history in enumerate(self.cache):
            k = np.repeat([tag(i, h, p) for h in range(3)], 64).astype("f4")
            v = -k
            history.append((k, v))
            wide = [np.full(576, z, dtype="f4") for z in (1, 2, 3, 4, 5)]
            layers.append(dict(layer=i, q=wide[0], q_rope=wide[1], k=k, v=v,
                               heads=wide[2], h=wide[3], x=wide[4]))
        logits = np.full(49152, -1, dtype="f4")
        if p == 4:
            logits[[19, 37]] = 1
        elif p == 5:
            logits[[11, 17]] = [-0., 0.]
        if p == self.eos:
            logits[0] = 2
        return dict(position=p, input_id=token, past_after=p+1, layers=layers, logits=logits)


class Ordered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seq = Synthetic()
        cls.result = check.generate(cls.seq, 6)

    def test_independent_greedy_boundary_tie_and_signed_zero(self):
        d = self.result
        self.assertEqual(self.seq.seen, [504, 3575, 282, 4649, 314, 19])
        self.assertEqual(d["generated_ids"], [19, 11])
        self.assertEqual(d["fed_back_tokens"], 1)
        self.assertIs(d["last_selection_fed_back"], False)
        self.assertEqual([r["phase"] for r in d["steps"]], ["prefill"]*5+["decode"])
        self.assertEqual([r["top2"] for r in d["steps"][4:]], [37, 17])
        self.assertEqual(d["negative_zero_locations"], [[5, 97920+11]])
        self.assertEqual(d["steps"][5]["top1_f32le"], "00000080")
        self.assertEqual(d["steps"][5]["top2_f32le"], "00000000")

    def test_archive_layout_including_hidden_state(self):
        point = Synthetic().step(504)
        raw, kv = check.pack(point)
        self.assertEqual((len(raw), len(kv)), (588288, 46080))
        first = b"".join(lane(x) for x in (1, -1, 1001, -1001, 2001, -2001))
        self.assertEqual(raw[:13056], lane(1)*9+lane(2)*9+first+lane(3)*9+lane(4)*9+lane(5)*9)
        self.assertEqual(kv[:1536], first)
        point["layers"][29]["x"][-1] = np.nextafter(np.float32(5), np.float32(6))
        changed, same = check.pack(point)
        self.assertEqual(changed[391676:391680], bytes.fromhex("0100a040"))
        self.assertNotEqual(sha256(raw).digest(), sha256(changed).digest())
        self.assertEqual(same, kv)
        self.assertEqual(changed[-196608:], raw[-196608:])

    def test_matrix_and_interleaved_history_orders(self):
        d = self.result
        for key, sign in (("keys_sha256", 1), ("values_sha256", -1)):
            expected = b"".join(lane(sign*tag(i, h, p))
                                for i in range(30) for h in range(3) for p in range(6))
            self.assertEqual(d[key], sha256(expected).hexdigest())
        rows = [b"".join(lane(s*tag(i, h, p)) for i in range(30) for h in range(3) for s in (1, -1))
                for p in range(6)]
        self.assertEqual(d["kv_sha256"], sha256(b"".join(rows)).hexdigest())
        self.assertEqual(d["kv_steps_sha256"], sha256(b"".join(sha256(r).digest() for r in rows)).hexdigest())

    def test_bad_data_and_context(self):
        for count in (4, 513):
            with self.assertRaisesRegex(ValueError, "context"):
                check.generate(Synthetic(), count)
        for p in (4, 5):
            with self.assertRaisesRegex(ValueError, "EOS"):
                check.generate(Synthetic(eos=p), 6)
        for bad in (np.full(192, np.nan, "f4"), np.zeros(192), np.zeros((3, 64), "f4")):
            point = Synthetic().step(504)
            point["layers"][0]["k"] = bad
            with self.assertRaises(ValueError):
                check.pack(point)
        with self.assertRaisesRegex(ValueError, "cache length"):
            check.cache_hashes(self.seq.cache, 5)

    def fixture(self):
        d = self.result
        wave = dict(checkpoints_sha256=d["checkpoints_sha256"], kv_sha256=d["kv_sha256"],
                    steps=[dict(row, kv_sha256=h, kv_write_bytes=46080)
                           for row, h in zip(d["steps"], d["kv_steps"], strict=True)])
        meta = {"sha256": {"keys.bin": d["keys_sha256"], "values.bin": d["values_sha256"]}}
        return dict(full=deepcopy(d), hosts={k: deepcopy(d) for k in ("pipeline", "paired")},
                    wave=deepcopy(wave), metadata=meta)

    def test_multi_source_rejections(self):
        with patch.object(check.ref, "LIMIT", 6):
            check.compare(self.result, **self.fixture())
            for path, value, message in (
                (("full", "steps", 0, "sha256"), "0"*64, "Full position 0 sha256"),
                (("full", "last_selection_fed_back"), 0, "last_selection_fed_back"),
                (("full", "negative_zero_locations"), [], "negative_zero_locations"),
                (("hosts", "paired", "steps", 5, "top1_f32le"), "00000000", "paired position 5 top1"),
                (("hosts", "pipeline", "steps", 4, "logits_sha256"), "0"*64, "pipeline position 4 logits"),
                (("hosts", "pipeline", "steps", 5, "input_id"), 11, "pipeline position 5 input"),
                (("hosts", "paired", "generated_ids"), [19], "paired generated_ids"),
                (("wave", "steps", 5, "kv_sha256"), self.result["kv_steps"][4], "wave position 5 kv"),
                (("wave", "kv_sha256"), self.result["kv_steps_sha256"], "wave kv_sha256"),
                (("wave", "steps"), [], "step count"),
                (("metadata", "sha256", "keys.bin"), self.result["values_sha256"], "Full KV keys"),
            ):
                with self.subTest(path=path):
                    fixture = self.fixture()
                    where = fixture
                    for key in path[:-1]:
                        where = where[key]
                    where[path[-1]] = value
                    with self.assertRaisesRegex(ValueError, message):
                        check.compare(self.result, **fixture)

    def test_unknown_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            index = runs/"dc076eb/long/full512.json"
            index.parent.mkdir(parents=True)
            index.write_text("{}")
            with self.assertRaisesRegex(ValueError, "reviewed full512"):
                check.verify(self.result, runs, "w8a8")


if __name__ == "__main__":
    unittest.main()
