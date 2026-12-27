"""Small fixtures for the archive manifest and the distinction between runs."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_generation as review


def stamp(n):
    return sha256(bytes([n])).hexdigest()


def selection():
    base = dict(key="canonical-w4a8", schedule="paired", rx=2)
    return dict(schema="siant-hal-review-plan-v1", revision=review.REVISION,
                segments=[dict(base, spans=[[127, 2], [0, 16], [496, 16]])],
                sessions=[dict(base, session="steady4x", origin_sha256=stamp(2),
                               peer="steady4c", peer_origin_sha256=stamp(3))])


class TestInventory(unittest.TestCase):
    def test_selection(self):
        data = selection()
        groups = review.plan(data)
        self.assertEqual(list(groups), [("canonical-w4a8", "paired")])
        first, second = groups["canonical-w4a8", "paired"]
        self.assertEqual(first[2]["spans"], [(0, 16), (127, 2), (496, 16)])
        self.assertEqual(second[0], "continuous")
        for path, bad in [(("revision",), "main"), (("segments", 0, "rx"), False),
                          (("segments", 0, "spans"), []), (("segments", 0, "spans"), [[0, 16], [0, 16]]),
                          (("segments", 0, "spans"), [[1, 17]]), (("segments", 0, "spans"), [[511, 2]]),
                          (("segments", 0, "spans"), [[False, 1]]), (("segments", 0, "spans"), [[1, 1.0]]),
                          (("sessions", 0, "peer"), "steady4x"), (("sessions", 0, "session"), "../peer"),
                          (("sessions", 0, "peer_origin_sha256"), None), (("sessions", 0, "key"), "tiny")]:
            copy = deepcopy(data)
            target = copy
            for item in path[:-1]:
                target = target[item]
            target[path[-1]] = bad
            with self.subTest(key=path, value=bad), self.assertRaises(ValueError):
                review.plan(copy)
        data["sessions"] *= 2
        with self.assertRaisesRegex(ValueError, "repeated"):
            review.plan(data)
        data.update(segments=[], sessions=[])
        with self.assertRaisesRegex(ValueError, "empty"):
            review.plan(data)

    def test_digest_and_scope(self):
        source = dict(image_sha256=stamp(1), steps=[dict(sha256=stamp(i % 256)) for i in range(512)])
        old = dict(schedule="paired", steps=[dict(batches=17)]*512)
        images = {"2": dict(elf_sha256=stamp(2))}
        def row(kind, start, count, meta, frames):
            return review.source_record(source, old, images, 2, "canonical-w4a8", start, count, kind,
                                        stamp(5), meta, frames, count*17, count*7)

        sample = row("segment", 127, 2, stamp(4), 900)
        expected = sha256(sha256(bytes([127])).digest()+sha256(bytes([128])).digest()).hexdigest()
        self.assertEqual((sample["first"], sample["last"], sample["steps_sha256"]), (127, 128, expected))
        for incorrect in [("continuous", 0, 16, None, 0), ("continuous", 0, 512, stamp(4), 0),
                          ("segment", 0, 512, stamp(4), 0), ("segment", 0, 1, None, 0),
                          ("segment", 129, 1, stamp(4), 900), ("segment", 128, 2, stamp(4), 1800)]:
            with self.subTest(invalid=incorrect), self.assertRaises(ValueError):
                row(*incorrect)
        self.assertIsNone(row("continuous", 0, 512, None, 0)["restore_sha256"])
        self.assertEqual(row("segment", 0, 1, stamp(4), 0)["kind"], "segment")

    def test_seams(self):
        def part(i):
            return dict(past=480+i*16, count=16, metadata_sha256=stamp(i), initial_kv_sha256={"K": stamp(i)},
                        next_metadata_sha256=stamp(i+1) if i == 0 else None, final_kv_sha256={"K": stamp(i+1)})

        review.merged_history([part(0), part(1)])
        for change in (dict(metadata_sha256=stamp(3)), dict(initial_kv_sha256={"K": stamp(2)}),
                       dict(next_metadata_sha256=stamp(0))):
            with self.subTest(field=list(change)), self.assertRaises(ValueError):
                review.merged_history([part(0), dict(part(1), **change)])

    def test_no_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"review.json"
            first = review.publish(out, {"sample": 7})
            with self.assertRaises(FileExistsError):
                review.publish(out, {"sample": 8})
            self.assertEqual(first, sha256(out.read_bytes()).hexdigest())
            self.assertEqual(review.acc.read_document(out), {"sample": 7})


if __name__ == "__main__":
    unittest.main()
