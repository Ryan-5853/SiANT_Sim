"""Small synthetic controls. No raw model, archived log or firmware required."""
import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kv_cross as kv


def block(field, slot, pos):
    # Identify every physical row, preserving a negative zero at the end.
    return struct.pack("<3f", field, slot, pos) + bytes(240) + b"\0\0\0\x80"


class Pool:
    """Virtual [30,3,512,64] file. Materialize only the requested slices."""

    def __init__(self, field):
        self.field = field

    def __getitem__(self, span):
        if span.start % 256 or span.stop % 256 or span.stop > 11796480:
            raise ValueError("unaligned or out-of-range cache slice")
        return b"".join(block(self.field, i//512, i % 512)
                        for i in range(span.start//256, span.stop//256))


def checkpoint(pos):
    # Construct in independent logical order, without using the slice offsets.
    layers, pairs = [], []
    for layer in range(30):
        group = b"".join(block(field, 3*layer+head, pos) for head in range(3) for field in (1, 2))
        pairs.append(group)
        h = struct.pack("<f", pos+layer)*576
        x = struct.pack("<f", -pos-layer)*576
        layers.append(bytes(2*2304)+group+bytes(2304)+h+x)
    scores = bytes(49152*4)
    raw = b"".join(layers)+scores
    return raw, b"".join(pairs), dict(sha256=kv.sha(raw), logits_sha256=kv.sha(scores))


class CacheCross(unittest.TestCase):
    def test_transpose_and_stale_rows(self):
        pools = (Pool(1), Pool(2))
        for pos in kv.ANCHORS:
            raw, pairs, expected = checkpoint(pos)
            self.assertEqual(pairs, kv.pool_row(pools, pos))
            kv.verify_row(raw, pairs, expected, f"p={pos}")
            bad = []
            kv.mutations(raw, pairs, kv.pool_row(pools, pos-1) if pos else None,
                         expected, pos, [], bad)
            self.assertEqual(len(bad), 6 if pos == 511 else int(pos in (128, 256, 384)))
        for field, file in enumerate(("keys.bin", "values.bin"), 1):
            prefix = b"".join(block(field, slot, p) for slot in range(90) for p in range(16))
            self.assertEqual(kv.snapshot_sha(pools, 16)[file], hashlib.sha256(prefix).hexdigest())
            self.assertEqual(kv.snapshot_sha(pools, 0)[file], hashlib.sha256(b"").hexdigest())
        for invalid in (True, -1, 512):
            with self.assertRaises(ValueError):
                kv.pool_row(pools, invalid)

    def test_residual_order(self):
        observed = kv.Residuals()
        for pos in (0, 1, 511):
            observed.update(checkpoint(pos)[0])
        for i, digest in enumerate(observed.digests()):
            h = b"".join(struct.pack("<f", p+i)*576 for p in (0, 1, 511))
            x = b"".join(struct.pack("<f", -p-i)*576 for p in (0, 1, 511))
            self.assertEqual(digest, dict(layer=i, h=kv.sha(h), x=kv.sha(x)))
        with self.assertRaises(ValueError):
            observed.update(b"")

    def test_pinned_prefix_ignores_later_outputs(self):
        root = Path("runtime")
        for token in (None, kv.W8_PREFIX):
            case, schedule, route, n, trust = kv.w8_route(255, token)
            self.assertEqual((case, schedule, route, n, trust),
                             ("steady8x", "paired", "rx0", 256, kv.W8_PREFIX))
            self.assertEqual(kv.review_file(root, case, n), root/"steady8x-256.json")
        for through, trusted in ((-1, None), (True, None), (14, "a"*64), (256, "a"*64),
                                 (255, "a"*64), (511, None), (511, "X"*64), (527, "a"*64)):
            with self.subTest(through=through), self.assertRaises(ValueError):
                kv.w8_route(through, trusted)
        self.assertEqual(kv.w8_route(511, "a"*64)[3], 512)
        self.assertEqual(kv.review_file(root, case, 512), root/"steady8x-complete.json")

    def test_page_backend(self):
        record = dict(schema="siant-fw-steady-snapshot-v1", stream="snapshot",
                      name="case", mode="hal", mmio="pages", rx=0, physical_protocol=None,
                      external_access=False, hardware_verified=False, deployable=False,
                      reference_compared=False, session_complete=False, restores=0,
                      sampling="host_greedy_cluster_ddr_f32le", schedule="paired", norm_policy="stream",
                      image_sha256="pinned", past=240, count=16)
        args = ("rx0", "paired", "case", "pinned", 240, "snapshot")
        kv.page_profile(record, *args)
        for field, val in (("rx", False), ("rx", 2), ("mode", "c"), ("mmio", "hooks"),
                           ("count", 15), ("past", 256), ("schedule", "pipeline"),
                           ("hardware_verified", True), ("session_complete", True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                kv.page_profile(dict(record, **{field: val}), *args)

    def test_feedback_stops_at_limit(self):
        choices = list(range(1, 509))
        good = dict(input_ids=kv.PROMPT+choices[:-1], generated_ids=choices,
                    steps=[{}]*4+[dict(top1=i) for i in choices])
        kv.feedback(good)
        for key, value in (("input_ids", kv.PROMPT+choices), ("input_ids", kv.PROMPT+choices[:-2]),
                           ("generated_ids", choices[:-1]+[0]), ("generated_ids", choices[:-1]+[True]),
                           ("generated_ids", choices[:-1]+[88])):
            with self.assertRaises(ValueError):
                kv.feedback(dict(good, **{key: value}))

    def test_output_and_failure(self):
        with tempfile.TemporaryDirectory(prefix="kv test ") as folder:
            root = Path(folder)
            path = root/"proof.json"
            raw = kv.canonical(dict(ok=True))+b"\n"
            kv.publish(path, raw)
            kv.verify_saved(path, raw)
            with self.assertRaises(FileExistsError):
                kv.publish(path, raw+b"\n")
            with self.assertRaises(ValueError):
                kv.verify_saved(path, raw[:-1])
            self.assertEqual(path.read_bytes(), raw)
            cmd = [sys.executable, "-IBS", kv.__file__, "--runs", root, "--runtime", root]
            for through, out in (("255", path), ("511", root/"new"), ("255", root/"new")):
                failed = subprocess.run([*cmd, "--through", through, "--output", out], capture_output=True)
                self.assertEqual((failed.returncode, failed.stdout), (2, b""))
                self.assertTrue(failed.stderr)
            self.assertEqual(list(root.iterdir()), [path])
            self.assertEqual(path.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
