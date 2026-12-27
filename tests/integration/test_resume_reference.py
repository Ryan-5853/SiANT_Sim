"""Synthetic byte-level checks for the private oracle and the public KV inputs."""
import copy
import json
from pathlib import Path
import struct
import tempfile
import unittest

import resume_reference as ref


def fixture(token, second):
    # Same score at both indices. Smaller token wins. Distinct bytes in the last
    # layer's final KV head catch an offset off by an entire layer or lane.
    raw = bytearray(588288)
    struct.pack_into("<ff", raw, 29*13056+4608+1024, float(token), -0.0)
    struct.pack_into("<f", raw, 29*13056+4608+1280, float(second))
    for t in (token, second):
        struct.pack_into("<f", raw, 391680+4*t, 2.5)
    return bytes(raw)


def example():
    rows = [fixture(7, 30), fixture(4, 6), fixture(3, 5)]
    full = dict(input_ids=ref.PROMPT[:3], image_sha256="b"*64, steps=[])
    for i, (a, b) in enumerate(((7, 30), (4, 6), (3, 5))):
        full["steps"].append(dict(position=i, phase="prefill", input_id=ref.PROMPT[i],
                                  top1=a, top2=b, bytes=len(rows[i]),
                                  top1_f32le="00002040", top2_f32le="00002040",
                                  sha256=ref.digest(rows[i]), logits_sha256=ref.digest(rows[i][-196608:])))
    return b"".join(rows), full


class Reference(unittest.TestCase):
    def test_bounds(self):
        for past, n in [(0, 1), (0, 16), (496, 16), (511, 1)]:
            ref.interval(past, n)
        for past, n in [(-1, 2), (0, 0), (512, 1), (497, 16), (511, 2), (0, 17),
                        (True, 3), (22.0, 4), (0, True)]:
            with self.subTest(past=past, n=n), self.assertRaises(ValueError):
                ref.interval(past, n)

    def test_terminal_digest_is_not_a_packet(self):
        class Zeros:
            def __len__(self):
                return 512*588288

            def __getitem__(self, section):
                if section.stop > len(self):
                    raise IndexError
                return bytes(section.stop-section.start)

        self.assertEqual(len(ref.kv_rows(Zeros(), 512, 1)), 512*90*256)
        for past in (-1, True, 513):
            with self.assertRaisesRegex(ValueError, "history length"):
                ref.kv_rows(Zeros(), past, 0)
        with self.assertRaisesRegex(ValueError, "decoder interval"):
            ref.packet(Zeros(), "canonical-w4a8", {}, 512)

    def test_zero_and_shape(self):
        src = ref.decode(b'[-0,-0.0,0,0.0]')
        self.assertEqual(struct.pack("<4f", *src), b"\0\0\0\x80"*2 + bytes(8))
        with self.assertRaises(ValueError):
            ref.decode(b'{"steps":[],"steps":[]}')
        layer = dict(q=[1]*576, q_rope=[2]*576, k=[3]*192, v=[4]*192,
                     heads=[5]*576, h=[6]*576, x=[7]*576)
        value = dict(layers=[dict(layer, layer=i) for i in range(30)], logits=[8]*49152)
        raw = ref.binary_row(value)
        self.assertEqual(struct.unpack_from("<f", raw, 4608+2*256), (3.,))
        self.assertEqual(struct.unpack_from("<f", raw, 4608+5*256), (4.,))
        self.assertEqual(struct.unpack_from("<f", raw, 391680), (8.,))
        value["layers"][-1]["k"] = [3]*193
        with self.assertRaisesRegex(ValueError, "KV width"):
            ref.binary_row(value)

    def test_no_lookahead(self):
        raw, full = example()
        empty = ref.packet(b"", "canonical-w4a8", full, 0)
        self.assertEqual(empty["keys.bin"], b"")
        self.assertEqual(empty["values.bin"], b"")
        seed = ref.packet(raw, "canonical-w4a8", full, 2)
        self.assertEqual(seed, ref.packet(raw[:2*588288], "canonical-w4a8", full, 2))
        self.assertEqual(len(seed["keys.bin"]), 90*2*256)
        self.assertEqual(seed["keys.bin"][-512:-504], struct.pack("<ff", 7., -0.))
        self.assertEqual(seed["keys.bin"][-256:-248], struct.pack("<ff", 4., -0.))
        self.assertEqual(seed["values.bin"][-512:-508], struct.pack("<f", 30.))
        self.assertEqual(seed["values.bin"][-256:-252], struct.pack("<f", 6.))
        doc = json.loads(seed["metadata.json"])
        self.assertEqual(set(doc), {"schema", "past", "image_sha256", "name", "input_id", "sha256"})
        self.assertEqual(doc["input_id"], 282)
        need = copy.deepcopy(full)
        need["input_ids"].append(9)
        need["steps"].clear()
        self.assertEqual(seed, ref.packet(raw[:2*588288], "canonical-w4a8", need, 2))

    def test_mismatch_location(self):
        self.assertEqual(ref.coordinate(4608+5*256+28), "layer 0 v2[7]")
        self.assertEqual(ref.coordinate(391679), "layer 29 x[575]")
        self.assertEqual(ref.coordinate(588287), "logits[49151]")
        raw, full = example()
        row = bytearray(raw[:588288])
        ref.check_rows(raw, full, 0, 1, row)
        for wrong in (row[:-1], row+b"?", b""):
            with self.assertRaises(ValueError):
                ref.check_rows(raw, full, 0, 1, wrong)
        row[29*13056+4608+1024+7] ^= 128
        with self.assertRaisesRegex(ValueError, r"position 0 layer 29 k2\[1\]"):
            ref.check_rows(raw, full, 0, 1, row)
        with self.assertRaisesRegex(ValueError, "non-finite"):
            ref.score(bytes(196604) + struct.pack("<f", float("nan")))

    def test_readback(self):
        name = "canonical-w4a8"
        raw, full = example()
        with tempfile.TemporaryDirectory() as t:
            folder = Path(t)
            seed = folder/"input"
            out = folder/"result"
            out.mkdir()
            (out/"checkpoints.bin").write_bytes(raw[:2*588288])
            ref.export(seed, ref.packet(raw, name, full, 0))
            with self.assertRaises(FileExistsError):
                ref.export(seed, ref.packet(raw, name, full, 0))
            ref.export(out/"next", ref.packet(raw, name, full, 2))
            verdict = ref.check_files(raw, name, full, 0, 2, seed, out)
            self.assertEqual(verdict["steps"], full["steps"][:2])
            self.assertIs(verdict["hardware_verified"], False)
            stale = out/"next/values.bin"
            stale.write_bytes(stale.read_bytes()[::-1])
            with self.assertRaisesRegex(ValueError, "values.bin"):
                ref.check_files(raw, name, full, 0, 2, seed, out)
            (seed/"expected").write_bytes(b"extra")
            with self.assertRaisesRegex(ValueError, "only metadata"):
                ref.check_files(raw, name, full, 0, 2, seed, out)
            with self.assertRaisesRegex(ValueError, "reviewed"):
                ref.index(stale, name)


if __name__ == "__main__":
    unittest.main()
