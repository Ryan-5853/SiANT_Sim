"""Exercise the layer-0 tap with Tiny's independent projection reference."""

import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "reference"))
from tiny import Decoder, f32

PROBE = Path(sys.argv.pop(1)).resolve()
IDS = [2, 5, 7, 1, 9, 15, 17, 0, 40, 53, 2, 32, 31, 18, 8, 63]


def lines(ids):
    return b"".join(f"{i}\n".encode("ascii") for i in ids)


def vector(data, count):
    return struct.unpack(f"<{count}f", bytes.fromhex(data))


def encoded(values):
    return struct.pack(f"<{len(values)}f", *values).hex()


class LayerZero(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="layer zero ")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_probe(self, model, precision, ids=IDS):
        raw = subprocess.check_output([PROBE, model, precision, "-"], input=lines(ids),
                                      cwd=self.folder, timeout=30)
        self.assertEqual(raw.count(b"\n"), 1)
        self.assertEqual(list(self.folder.iterdir()), [])
        return json.loads(raw)

    def check_values(self, decoder, rows, selections):
        keys, values = [], []
        self.assertEqual((len(rows), len(selections)), (16, 16))
        for p, (token, row, detail) in enumerate(zip(IDS, rows, selections, strict=True)):
            with self.subTest(position=p):
                # The cache-free reference uses direct softmax. Compare
                # heads numerically, then check each projection bitwise
                # starting at its observed input to localize a bad edge.
                embedding = decoder.embedding(token)
                u = decoder.norm(embedding)
                q = decoder.rope(decoder.project(u, 2, 32), p)
                keys.append(decoder.rope(decoder.project(u, 3, 16), p))
                values.append(decoder.project(u, 4, 16))
                heads = vector(row["heads_f32le"], 32)
                for got, want in zip(heads, decoder.attention(q, keys, values), strict=True):
                    self.assertAlmostEqual(got, want, delta=1e-5 + 1e-4 * abs(want))
                o = decoder.project(heads, 5, 32)
                h = [f32(a + b) for a, b in zip(embedding, o, strict=True)]
                post = decoder.norm(h)
                gate = decoder.project(post, 6, 64)
                up = decoder.project(post, 7, 64)
                silu = vector(detail["silu_f32le"], 64)
                for got, g in zip(silu, gate, strict=True):
                    # Python rounds exp from binary64. The endpoint uses expf.
                    self.assertAlmostEqual(got, decoder.silu(g), delta=1e-6)
                product = [f32(a * b) for a, b in zip(silu, up, strict=True)]
                down = decoder.project(product, 8, 32)
                x = [f32(a + b) for a, b in zip(h, down, strict=True)]
                self.assertEqual(row, dict(
                    position=p, batches=220 + 6 * (p // 4), silu_batch=185 + 6 * (p // 4),
                    heads_f32le=encoded(heads), h_f32le=encoded(h), x_f32le=encoded(x)))
                self.assertEqual(detail, dict(
                    position=p, embedding_f32le=encoded(embedding), o_f32le=encoded(o),
                    post_norm_f32le=encoded(post), gate_f32le=encoded(gate), up_f32le=encoded(up),
                    silu_f32le=encoded(silu), product_f32le=encoded(product), down_f32le=encoded(down)))

    def test_values(self):
        for precision in ("w8a8", "w4a8"):
            for model in ("tiny-dense", "tiny-zero"):
                with self.subTest(model=model, precision=precision):
                    report = self.run_probe(model, precision)
                    rows, selections = report.pop("rows"), report.pop("selections")
                    self.assertEqual(report, dict(
                        schema="siant-layer0-probe-1", scope="embedding-through-layer0-residual",
                        model_id=model, precision=precision, nodes=4, schedule="paired",
                        norm_policy="stream", layer=0, positions=16, input_ids=IDS, kv_block=4,
                        hidden=32, intermediate=64, batches=3664))
                    self.check_values(Decoder(model, precision), rows, selections)
                    if model == "tiny-dense":
                        # Replace the first token of the third block only.
                        other = self.run_probe(model, precision, IDS[:8] + [63] + IDS[9:])
                        self.assertEqual(rows[:8], other["rows"][:8])
                        self.assertEqual(selections[:8], other["selections"][:8])
                        self.assertNotEqual(rows[8]["x_f32le"], other["rows"][8]["x_f32le"])
                        self.assertEqual(selections[9]["embedding_f32le"],
                                         other["selections"][9]["embedding_f32le"])
                        self.assertNotEqual(rows[9]["x_f32le"], other["rows"][9]["x_f32le"])

    def test_no_partial_publication(self):
        # A late invalid ID and trailing data must fail before publication,
        # even when all the earlier rows are valid.
        valid = lines(IDS)
        tiny = ["tiny-dense", "w8a8", "-"]
        short = self.folder / "short image.bin"
        short.write_bytes(b"\0" * 32)
        cases = [(tiny, data) for data in (b"", valid[:-1], valid + b"1\n", lines(IDS[:-1]),
                 lines(IDS[:-1] + [64]), valid + b"\0", valid.replace(b"63\n", b"063\n"),
                 valid.replace(b"63\n", b"-1\n"), valid.replace(b"63\n", b"6\0003\n"))]
        cases += [(args, valid) for args in ([], ["tiny-dense", "f32", "-"],
                  ["tiny-zero", "w8a8", short], ["smollm2", "w4a8", short.name])]
        cases.append((["smollm2", "w8a8", short], b"0\n" * 512))
        for args, inputs in cases:
            with self.subTest(args=args, tail=inputs[-8:]):
                proc = subprocess.run([PROBE, *args], cwd=self.folder, input=inputs,
                                      capture_output=True, timeout=20)
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertEqual(proc.stdout, b"")
                self.assertIn(b"layer-0 probe failed:", proc.stderr)
        self.assertEqual(list(self.folder.iterdir()), [short])
        self.assertEqual(short.read_bytes(), b"\0" * 32)


if __name__ == "__main__":
    unittest.main()
