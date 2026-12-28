"""Storage checks for published reports and their original Linux inputs."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/review"))
import raw_inputs as raw
import release_checks as qa


class GenerationFiles(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)

    def write(self, name, data):
        path = self.folder/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        return qa.digest(path)

    def test_segment_and_next_cache(self):
        d = "cases/test/000-01/"
        cache = {key: self.write(d+"next/"+key, bytes(23040)) for key in ["keys.bin", "values.bin"]}
        entry = dict(past=0, count=1, checkpoints_sha256=self.write(d+"checkpoints.bin", bytes(588288)),
                     next_metadata_sha256=self.write(d+"next/metadata.json", {}), final_kv_sha256=cache)
        name = d+"report.json"
        pins = {name: self.write(name, entry)}
        files = raw.segment_files(self.folder, pins)
        self.assertEqual(len(files), 5)
        summary = raw.totals(files)
        self.assertEqual(summary["binary_files"], 3)
        self.assertEqual(summary["binary_bytes"], 634368)
        self.assertEqual(summary, raw.totals(dict(reversed(list(files.items())))))
        self.write(d+"unrelated.txt", b"preserve")
        raw.verify(self.folder, files)
        for label in files:
            with self.subTest(label=label):
                path = self.folder/label
                actual = path.read_bytes()
                self.write(label, bytes([actual[0]^1])+actual[1:])
                with self.assertRaises(ValueError):
                    raw.verify(self.folder, files)
                self.write(label, actual)
        self.assertEqual((self.folder/d/"unrelated.txt").read_bytes(), b"preserve")

    def test_terminal_segment(self):
        name = "cases/other/510-02/report.json"
        entry = dict(past=510, count=2, checkpoints_sha256="b"*64, next_metadata_sha256=None)
        files = raw.segment_files(self.folder, {name: self.write(name, entry)})
        self.assertEqual(raw.totals(files)["binary_bytes"], 1176576)
        self.assertEqual(len(files), 2)
        for mismatch in (dict(past=511), dict(past=500), dict(count=True), dict(count=0),
                         dict(next_metadata_sha256="a"*64)):
            with self.assertRaises(ValueError):
                raw.segment_files(self.folder, {name: self.write(name, dict(entry, **mismatch))})

    def test_live_log_and_pages(self):
        items = {}
        tag = "steady4x"
        parent = "cases/"+tag
        for i in range(32):
            name = parent+f"/through-{i*16+15:03d}/report.json"
            pin = self.write(name, dict(past=i*16, count=16, checkpoints_sha256="0"*64))
            items[name] = dict(sha256=pin, bytes=(self.folder/name).stat().st_size)
        final = parent+"/report.json"
        pin = self.write(final, dict(final_kv_sha256={"keys.bin": "1"*64, "values.bin": "2"*64}))
        items[final] = dict(sha256=pin, bytes=(self.folder/final).stat().st_size)
        log = f"logs/{tag}.log"
        items[log] = dict(sha256="a"*64, bytes=333)
        original = dict(sha256="b"*64, bytes=567)
        doc = dict(files=items, sessions={tag: dict(original_log=original)})
        files = raw.session_files(self.folder, doc)
        self.assertEqual(files[log], ("b"*64, 567))
        self.assertEqual(raw.totals(files)["binary_files"], 34)
        self.assertEqual(raw.totals(files)["binary_bytes"], 512*(588288+2*23040))
        self.assertEqual(items[log]["bytes"], 333)
        items[name]["sha256"] = self.write(name, dict(past=0, count=16, checkpoints_sha256="0"*64))
        with self.assertRaises(ValueError):
            raw.session_files(self.folder, doc)

    def test_missing_short_and_repeated(self):
        files = {}
        raw.add(files, "data", self.write("data", b"1"), 1)
        with self.assertRaises(ValueError):
            raw.add(files, "data", "0"*64)
        self.write("data", b"123")
        with self.assertRaisesRegex(ValueError, "length differs"):
            raw.verify(self.folder, files)
        (self.folder/"data").unlink()
        with self.assertRaises(FileNotFoundError):
            raw.verify(self.folder, files)
        for key in ("../file", "/escaped"):
            with self.assertRaises(ValueError):
                raw.add(files, key, "a"*64)


if __name__ == "__main__":
    unittest.main()
