"""Unit tests for independent release checks. All inputs are disposable fixtures."""
import io
import json
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/review"))
import release_checks as rc


class Release(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_paths(self):
        self.assertEqual(rc.relative("evidence/a-b/file.json").as_posix(), "evidence/a-b/file.json")
        for name in ("", ".", "a/../b", "x/./y", "..", "C:/other", "/abs", "two//parts",
                     "trailing/", "bad\\name", "extra\nline", "\r", "tab\tname", "null\0byte"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                rc.relative(name)

    def test_manifest(self):
        a, b = self.dir/"a", self.dir/"b"
        a.write_bytes(b"payload")
        sums = self.dir/"SHA256SUMS"
        sums.write_bytes(rc.manifest(self.dir))
        pin = rc.digest(sums)
        self.assertEqual(rc.check_files(self.dir, pin), 1)
        with self.assertRaises(ValueError):
            rc.check_files(self.dir, "0"*64)
        b.write_bytes(b"unexpected")
        with self.assertRaises(ValueError):
            rc.check_files(self.dir)
        b.unlink()
        a.write_bytes(b"Payload")
        with self.assertRaises(ValueError):
            rc.check_files(self.dir)
        a.unlink()
        with self.assertRaises(ValueError):
            rc.check_files(self.dir)
        with self.assertRaises(ValueError):
            rc.parse_list(sums.read_bytes()*2)
        with self.assertRaises(ValueError):
            rc.parse_list(b"x"*64+b"  name\n")

    def test_ambiguous_tree(self):
        (self.dir/"test").write_bytes(b"ok")
        if sys.platform == "linux":
            (self.dir/"other").symlink_to("test")
            with self.assertRaises(ValueError):
                rc.files(self.dir)
            (self.dir/"other").unlink()
            (self.dir/"TEST").write_bytes(b"ok")
            with self.assertRaises(ValueError):
                rc.files(self.dir)

    def test_source_inventory(self):
        file = self.dir/"sample.c"
        file.write_bytes(b"sample\n")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            tar.add(file, arcname="sample.c")
        self.assertEqual(rc.compare_source(self.dir, buffer.getvalue()), 1)
        file.write_bytes(b"sample\r\n")
        with self.assertRaises(ValueError):
            rc.compare_source(self.dir, buffer.getvalue())

    def test_json_identity(self):
        path = self.dir/"example.json"
        for raw in (b'{"k":false,"k":true}', b'{"ratio":NaN}', b'{"ratio":Infinity}'):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                rc.read(path)
        self.assertFalse(rc.identical({"pass": True}, {"pass": 1}))

    def test_receipt(self):
        names = ["p1.fill", "integration.acceptance", "integration.acceptance_cancel",
                 "integration.offline_review_guards", "p5.attention_all_probe", "p5.layer0_probe"]
        required = {"ctest.xml", "ctest.log", "configure.log", "build.log", "archive.log",
                    "export.log", "inventory.log"}
        for name in required:
            (self.dir/name).touch()
        tests = [{"name": n, "command": ["/bin/python"]} for n in names]
        (self.dir/"inventory.log").write_text(json.dumps({"tests": tests}))
        doc = ET.Element("testsuite", tests=str(len(names)))
        for name in names:
            ET.SubElement(doc, "testcase", name=name, status="run")
        def save(**extra):
            ET.ElementTree(doc).write(self.dir/"ctest.xml")
            record = dict(preset="release", revision="1"*40, source_sha256="2"*64, schema_version=1, compact=True,
                          laboratory=False, cubemx_rebuild=False, measured_hardware=False, flashed=False,
                          deployable=False, ctest_passed=len(names), python=dict(executable="/bin/python", version="3.12.1"),
                          sha256={k: rc.digest(self.dir/k) for k in required})
            record.update(extra)
            (self.dir/"acceptance.json").write_text(json.dumps(record))
        def check():
            return rc.receipt(self.dir, "release", "1"*40, "2"*64, "3"*64)
        save()
        self.assertEqual(check(), {"ctest_passed": len(names)})
        for update in (dict(deployable=True), dict(flashed=0), dict(preset="cross"), dict(compact=False),
                       dict(source_sha256="3"*64), dict(ctest_passed=7), dict(revision="4"*40)):
            save(**update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                check()
        doc[0].set("status", "notrun")
        save()
        with self.assertRaises(ValueError):
            check()
        doc[0].set("status", "run")
        doc.set("failures", "1")
        save()
        with self.assertRaises(ValueError):
            check()
        doc.set("failures", "0")
        save()
        (self.dir/"build.log").write_text("edited")
        with self.assertRaises(ValueError):
            check()


if __name__ == "__main__":
    unittest.main()
