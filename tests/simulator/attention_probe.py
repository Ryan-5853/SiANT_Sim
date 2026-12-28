"""Tiny endpoint probes with an independent, non-streaming attention check."""
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

PROBE = Path(sys.argv.pop(1)).resolve()
LEGACY = None
if sys.argv[1:2] == ["--compare-legacy"]:
    LEGACY = Path(sys.argv[2]).resolve()
    del sys.argv[1:3]
IDS = list(range(16))
ANCHORS = [1, 3, 4, 15]


def lines(ids):
    return b"".join(f"{i}\n".encode("ascii") for i in ids)


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def vector(data, n):
    return struct.unpack(f"<{n}f", bytes.fromhex(data))


def rotate(raw, table):
    # Tiny uses four pairs drawn from the two halves of an eight-wide head.
    out = list(raw)
    for start in range(0, len(raw), 8):
        for j in range(4):
            i = start + j
            u, v = raw[i], raw[i + 4]
            c, s = table[2 * j:2 * j + 2]
            out[i] = f32(f32(u * c) - f32(v * s))
            out[i + 4] = f32(f32(u * s) + f32(v * c))
    return struct.pack(f"<{len(out)}f", *out).hex()


class Attention(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="attention probe ")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def probe(self, model, precision, ids=IDS):
        raw = subprocess.check_output([PROBE, model, precision, "-"], input=lines(ids),
                                      cwd=self.folder, timeout=30)
        self.assertEqual(raw.count(b"\n"), 1)
        self.assertEqual(list(self.folder.iterdir()), [])
        report = json.loads(raw)
        if LEGACY and ids == IDS:
            # Force the all-position projection through the original wire
            # representation, including field order, casing and final LF.
            old = subprocess.check_output([LEGACY, model, precision, "-"], input=lines(ids),
                                          cwd=self.folder, timeout=30)
            selected = [report["selections"][i] for i in ANCHORS]
            projected = dict(report, schema="siant-attention-probe-1", selections=selected)
            self.assertEqual(json.dumps(projected, separators=(",", ":")).encode() + b"\n", old)
        return report

    def check_block(self, block, position, b, query, keys, values, heads):
        first = 4 * b
        length = min(first + 4, position + 1)
        final = length == position + 1
        self.assertEqual((block["first"], block["count"]), (first, length - first))
        self.assertIs(block["fresh"], b == 0)
        state = vector(block["states_f32le"], 40)
        self.assertEqual(len(block["coordinates"]), 4)
        for h, where in enumerate(block["coordinates"]):
            kv = h // 2
            self.assertEqual(where, dict(
                head=h, kv_head=kv, node=kv, batch=95 + 3 * b + (6 + 3 * (position // 4)) * kv,
                instruction=2 + h % 2, end_instruction=4 + h % 2 if final else None))
            q = query[8*h:8*h+8]
            # Recalculate the entire visible history for every block.
            # The direct FP64 softmax does not consume any online state.
            scores = [math.fsum(q[j] * k[8*kv+j] for j in range(8)) / math.sqrt(8)
                      for k in keys[:length]]
            maximum = max(scores)
            weights = [math.exp(s - maximum) for s in scores]
            total = math.fsum(weights)
            z = [math.fsum(w * v[8*kv+j] for w, v in zip(weights, values[:length], strict=True))
                 for j in range(8)]
            actual = state[10*h:10*h+10]
            for value, expected in zip(actual, (maximum, total, *z), strict=True):
                self.assertAlmostEqual(value, expected, delta=1e-5 + 1e-4 * abs(expected))
            if final:
                for j in range(8):
                    self.assertEqual(heads[8*h+j], f32(actual[2+j] / actual[1]))
                    self.assertAlmostEqual(heads[8*h+j], z[j]/total, delta=1e-5)

    def test_visible_history(self):
        for model in ("tiny-zero", "tiny-dense"):
            for precision in ("w8a8", "w4a8"):
                with self.subTest(model=model, precision=precision):
                    report = self.probe(model, precision)
                    rows, selections = report.pop("rows"), report.pop("selections")
                    self.assertEqual(report, dict(
                        schema="siant-attention-all-probe-1" if LEGACY else "siant-attention-probe-1",
                        scope="embedding-through-layer0-heads",
                        model_id=model, precision=precision, nodes=4, schedule="paired",
                        norm_policy="stream", layer=0, positions=16, input_ids=IDS, kv_block=4,
                        query_heads=4, kv_heads=2, dim=8, batches=1808, att_steps=160, att_ends=64))
                    keys, values, tables = [], [], []
                    self.assertEqual(len(rows), 16)
                    for i, row in enumerate(rows):
                        self.assertEqual((row["position"], row["batches"]), (i, 104 + 6 * (i // 4)))
                        table = vector(row["rope_table_f32le"], 8)
                        for j in range(4):
                            angle = i / (10 ** j)
                            self.assertAlmostEqual(table[2*j], math.cos(angle), delta=1e-7)
                            self.assertAlmostEqual(table[2*j+1], math.sin(angle), delta=1e-7)
                        tables.append(table)
                        self.assertEqual(rotate(vector(row["k_raw_f32le"], 16), table),
                                         row["k_rope_f32le"])
                        keys.append(vector(row["k_rope_f32le"], 16))
                        values.append(vector(row["v_f32le"], 16))
                    expected = list(range(16)) if LEGACY else ANCHORS
                    self.assertEqual([s["position"] for s in selections], expected)
                    if LEGACY:
                        self.assertEqual(sum(len(s["blocks"]) for s in selections) * 4, report["att_steps"])
                        self.assertEqual(len(selections) * 4, report["att_ends"])
                    for selection in selections:
                        pos = selection["position"]
                        query = vector(selection["q_rope_f32le"], 32)
                        self.assertEqual(rotate(vector(selection["q_f32le"], 32), tables[pos]),
                                         selection["q_rope_f32le"])
                        heads = vector(selection["heads_f32le"], 32)
                        self.assertEqual(len(selection["blocks"]), 1 + pos // 4)
                        for b, block in enumerate(selection["blocks"]):
                            self.check_block(block, pos, b, query, keys, values, heads)

    def test_future_token_isolation(self):
        other = IDS.copy()
        other[5] = 63
        for precision in ("w8a8", "w4a8"):
            a = self.probe("tiny-dense", precision)
            b = self.probe("tiny-dense", precision, other)
            self.assertEqual(a["rows"][:5], b["rows"][:5])
            prefix = 5 if LEGACY else 3
            self.assertEqual(a["selections"][:prefix], b["selections"][:prefix])
            self.assertNotEqual(a["rows"][5], b["rows"][5])
            self.assertEqual(a["rows"][6:], b["rows"][6:])
            x, y = a["selections"][-1], b["selections"][-1]
            self.assertEqual(x["q_rope_f32le"], y["q_rope_f32le"])
            self.assertEqual(x["blocks"][0], y["blocks"][0])
            self.assertNotEqual(x["blocks"][1], y["blocks"][1])
            self.assertNotEqual(x["heads_f32le"], y["heads_f32le"])
            if LEGACY:
                self.check_block_edges(a, precision)

    def check_block_edges(self, original, precision):
        # Change one token on each side of all three block boundaries.
        # Layer zero has no previous contextual layer: later raw Q/K/V
        # stay fixed, even though later attention sees the changed prefix.
        for pos in (0, 3, 4, 7, 8, 11, 12, 15):
            with self.subTest(position=pos, precision=precision):
                ids = IDS.copy()
                ids[pos] = 63
                changed = self.probe("tiny-dense", precision, ids)
                self.assertEqual(original["rows"][:pos], changed["rows"][:pos])
                self.assertNotEqual(original["rows"][pos], changed["rows"][pos])
                self.assertEqual(original["rows"][pos+1:], changed["rows"][pos+1:])
                self.assertEqual(original["selections"][:pos], changed["selections"][:pos])
                for i in range(pos + 1, len(ids)):
                    a, b = original["selections"][i], changed["selections"][i]
                    self.assertEqual(a["q_f32le"], b["q_f32le"])
                    self.assertEqual(a["q_rope_f32le"], b["q_rope_f32le"])
                    self.assertEqual(a["blocks"][:pos//4], b["blocks"][:pos//4])
                    self.assertNotEqual(a["blocks"][pos//4], b["blocks"][pos//4])
                self.assertNotEqual(original["selections"][-1]["heads_f32le"],
                                    changed["selections"][-1]["heads_f32le"])

    def test_bad_input(self):
        valid = lines(IDS)
        args = ["tiny-dense", "w4a8", "-"]
        invalid = [b"", valid[:-1], lines(IDS[:-1]), valid + b"0\n", valid + b"\n"]
        invalid.extend(lines(IDS[:-1]) + x + b"\n" for x in
                       (b"", b"-1", b"64", b"00", b" 3", b"+2", b"7\x00", b"12345678"))
        cases = [(args, raw) for raw in invalid]
        cases += [(["tiny-zero", "f32", "-"], valid), (["smollm2", "w8a8", "-"], valid),
                  (["tiny-dense", "w8a8", "weights.bin"], valid)]
        for cmd, raw in cases:
            with self.subTest(cmd=cmd, raw=raw):
                proc = subprocess.run([PROBE, *cmd], input=raw, cwd=self.folder,
                                      capture_output=True, timeout=10)
                self.assertEqual((proc.returncode, proc.stdout), (2, b""))
                self.assertIn(b"attention probe failed", proc.stderr)
        self.assertEqual(list(self.folder.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
