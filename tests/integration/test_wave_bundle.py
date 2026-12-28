"""Wire and attention-boundary tests without any external artifacts."""
from hashlib import sha256
from pathlib import Path
from struct import pack
import sys
import unittest
from zlib import crc32

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_wave_bundle as wave

ROUTES = (0, 1, 2, 3, 128, 129, 130, 131)


def with_checksum(data):
    return data + pack("<I", crc32(data))


def pair(ep, seq, body, *, epoch=1, error=0):
    words = len(body)//32
    request = b"SA\x00\x01\x01" + pack("<BHII", ep, words, epoch, seq)
    reply = b"SA\x00\x01\x81" + pack("<BHIIHHI24x", ep, 1, epoch, seq, error, 65535, words)
    return with_checksum(request+body), with_checksum(reply)


def packets(records):
    req, rep = zip(*records, strict=True)
    return b"".join(req), b"".join(rep)


class Wave(unittest.TestCase):
    def test_compare_records_independent_of_frame_splits(self):
        bodies = {k: bytes([k+1])*32*(16 if k == 0 else 1) for k in ROUTES}
        first = packets(pair(k, 1, data) for k, data in bodies.items())
        second = packets([pair(0, 1, bodies[0][:32])] +
                         [pair(k, 1, bodies[k]) for k in reversed(ROUTES[1:])] +
                         [pair(0, 2, bodies[0][32:])])
        self.assertNotEqual(first, second)
        expected = {str(k): [len(v)//32, sha256(v).hexdigest()] for k, v in bodies.items()}
        self.assertEqual(wave.frames(wave.live.Records(), *first), expected)
        self.assertEqual(wave.frames(wave.live.Records(), *second), expected)

    def test_position_boundary_keeps_sequences(self):
        rec = wave.live.Records()
        one = packets(pair(k, 1, b"x"*32) for k in ROUTES)
        two = packets(pair(k, 2, b"y"*32) for k in ROUTES)
        wave.frames(rec, *one)
        self.assertEqual(wave.frames(rec, *two)["0"], [1, sha256(b"y"*32).hexdigest()])
        with self.assertRaises(ValueError):
            wave.frames(rec, *two)

    def test_crc_status_and_limits(self):
        payload = b"x"*32
        req, rep = pair(0, 1, payload)
        examples = [pair(0, 2, payload), pair(0, 1, payload, epoch=0), pair(8, 1, payload),
                    pair(1, 1, b""), pair(0, 1, payload*17), pair(128, 1, payload*2),
                    pair(129, 1, payload, error=1), (req, pair(1, 1, payload)[1]),
                    (req[:-1]+bytes([req[-1]^1]), rep), (req, rep[:-1]+bytes([rep[-1]^1])),
                    (req, with_checksum(rep[:-5]+b"X"))]
        for i, item in enumerate(examples):
            with self.subTest(i=i), self.assertRaises(ValueError):
                wave.live.Records().pair(*item)

    def test_stream_extent(self):
        full = [pair(k, 1, b"w"*32) for k in ROUTES]
        a, b = packets(full)
        for i, item in enumerate([(b"", b""), (a[:-1], b), (a, b[:-1]), (a+b"x", b),
                                  (a, b+b[:52]), packets(full[:-1])]):
            with self.subTest(i=i), self.assertRaises(ValueError):
                wave.frames(wave.live.Records(), *item)

    def test_block_boundaries(self):
        for fmt, expected in (("w4a8", 4599296), ("w8a8", 5274112)):
            all_steps = [wave.per_node(fmt, n) for n in range(512)]
            self.assertEqual(sum(sum(r[0].values()) for r in all_steps), expected)
            for j in (128, 256, 384):
                a, b = all_steps[j-1:j+1]
                self.assertEqual(all_steps[j-128], a)
                self.assertEqual(all_steps[j+127], b)
                self.assertEqual([hi-lo for hi, lo in zip(b[2], a[2])], [5400, 5400, 5400, 0])
                self.assertEqual(sum(b[0].values())-sum(a[0].values()), 270)
                self.assertEqual(sum(b[1].values())-sum(a[1].values()), 630)
        for fmt, pos in (("f32", 0), ("w4a8", True), ("w8a8", 512), ("w4a8", -1)):
            with self.subTest(fmt=fmt, pos=pos), self.assertRaises(ValueError):
                wave.per_node(fmt, pos)


if __name__ == "__main__":
    unittest.main()
