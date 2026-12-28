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
import release_evidence as ev
import release
import verify_release as verify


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



class Evidence(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a, self.b = self.root/"origin", self.root/"result"
        self.a.mkdir()

    def test_board_and_host_inventory(self):
        board = ev.board_pins()
        self.assertEqual(len(board), 12)
        for group, file in [("boards/hal-tick", "board-report.json"), ("ospi/ospi", "ospi-resources.json")]:
            for rx in (0, 2):
                self.assertIn(f"{group}-rx{rx}/{file}", board)
            self.assertEqual(board[f"{group}-rx0/pinout.csv"], board[f"{group}-rx2/pinout.csv"])
        self.assertNotEqual(board["boards/hal-tick-rx0/pinout.csv"], board["ospi/ospi-rx0/pinout.csv"])
        self.assertEqual(len(ev.host_names()), 312)
        for tag in [*ev.SESSIONS, *ev.HOSTS]:
            self.assertIn(tag+"-complete.json", ev.host_names())
            self.assertIn(f"cases/{tag}/through-511/report.json", ev.host_names())
            self.assertNotIn(f"cases/{tag}/through-512/report.json", ev.host_names())
        for name in board:
            self.assertIn(Path(name).suffix, (".ioc", ".json", ".csv"))

    def test_shared_file(self):
        (self.a/"item").write_bytes(b"data")
        pins = {"item": rc.digest(self.a/"item")}
        ev.copy_pinned(self.a, self.b, pins)
        ev.copy_pinned(self.a, self.b, pins)
        self.assertEqual(ev.exact(self.b, pins), {"files": 1, "bytes": 4})
        with self.assertRaises(ValueError):
            ev.add(pins, "item", "0"*64)
        with self.assertRaises(ValueError):
            ev.copy_pinned(self.a, self.b, {"../origin/item": pins["item"]})
        (self.b/"item").write_bytes(b"lost")
        with self.assertRaises(ValueError):
            ev.copy_pinned(self.a, self.b, pins)
        self.assertEqual((self.b/"item").read_bytes(), b"lost")
        (self.a/"item").write_bytes(b"lost")
        with self.assertRaises(ValueError):
            ev.copy_pinned(self.a, self.b, pins)
        (self.b/"extra").write_bytes(b"other")
        with self.assertRaises(ValueError):
            ev.exact(self.b, {"item": rc.digest(self.a/"item")})

    def test_generation_scope(self):
        values = dict(schema="siant-generation-evidence-v1", hardware_verified=False, timed=False,
                      deployable=False, raw_checkpoints_included=False, raw_kv_included=False,
                      review_sha256="3"*64, wire_sha256="4"*64, files={"cases/part/report.json": "5"*64})
        file = self.a/"index.json"
        def lookup(**changes):
            file.write_text(json.dumps({**values, **changes}))
            return ev.generation_files(self.a, rc.digest(file))
        self.assertEqual(set(lookup()), {"index.json", "review.json", "wire.json", "cases/part/report.json"})
        for update in ({"schema": "old"}, {"timed": 0}, {"deployable": True},
                       {"raw_kv_included": True}, {"review_sha256": "0"*63},
                       {"files": {"sessions/../../report.json": "0"*64}},
                       {"files": {"sessions/hidden.csv": "2"*64}}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                lookup(**update)
        with self.assertRaises(ValueError):
            ev.generation_files(self.a, "1"*64)

    def test_final_only(self):
        (self.a/"review.json").write_text(json.dumps(dict(revision="1"*40, preview=True)))
        with self.assertRaisesRegex(ValueError, "unreleased review"):
            ev.validate_review(self.a, "1"*40, "2"*64)
        with self.assertRaisesRegex(ValueError, "unreleased review"):
            ev.validate_review(self.a, "3"*40, "2"*64)

    def test_host_snapshots(self):
        pages = []
        for i in range(32):
            name = f"through-{16*i+15:03d}"
            (self.a/name).mkdir()
            report = self.a/name/"report.json"
            report.write_bytes(str(i).encode())
            pages.append(dict(folder=name, past=16*i, count=16, report_sha256=rc.digest(report)))
        emit = lambda rows: (self.a/"report.json").write_text(json.dumps(dict(snapshots=rows)))
        check = lambda rows: ev.snapshots(self.a, "unit", {"snapshots": rows})
        emit(pages)
        check(pages)
        for bad in (pages[:-1], pages + pages[:1], pages[::-1], [{**pages[0], "past": False}, *pages[1:]]):
            with self.assertRaisesRegex(ValueError, "Host snapshots"):
                check(bad)
            emit(bad)
            with self.assertRaisesRegex(ValueError, "Host snapshots"):
                check(pages)
            emit(pages)
        (self.a/"through-511/report.json").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "Host snapshots"):
            check(pages)

    def test_unfinished_host(self):
        doc = dict(schema="siant-host-archive-v1", simulated=True, hardware_verified=False,
                   timed=False, deployable=False, files={}, sessions={})
        file = self.a/"manifest.json"
        file.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "inventory"):
            ev.host_files(self.a, rc.digest(file))
        doc["hardware_verified"] = True
        file.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "scope"):
            ev.host_files(self.a, rc.digest(file))



class Package(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pkg = self.root/"package"
        self.pkg.mkdir()
        self.file = self.pkg/"test"
        self.file.write_bytes(b"original")
        self.file.chmod(0o755)
        (self.pkg/"sample.json").write_text("{}")
        (self.pkg/"SHA256SUMS").write_bytes(rc.manifest(self.pkg))
        self.status = "1"*40
        self.archive = self.root/"first.zip"
        self.fresh = self.root/"extracted"

    def pack(self):
        release.write_zip(self.pkg, self.archive, self.status, 1234567890)

    def test_reproducible(self):
        self.pack()
        second = self.root/"second.zip"
        release.write_zip(self.pkg, second, self.status, 1234567890)
        self.assertEqual(rc.digest(self.archive), rc.digest(second))
        self.assertEqual(release.roundtrip(self.pkg, self.archive, self.fresh, self.status), 2)
        self.assertEqual((self.fresh/"test").read_bytes(), b"original")
        self.assertEqual((self.fresh/"test").stat().st_mode & 0o111, self.file.stat().st_mode & 0o111)

    def test_non_overwrite(self):
        self.pack()
        before = rc.digest(self.archive)
        with self.assertRaises(FileExistsError):
            self.pack()
        with self.assertRaisesRegex(ValueError, "exists"):
            release.publish(self.pkg, self.root, self.root, self.root)
        with self.assertRaisesRegex(ValueError, "layout"):
            verify.verify(self.pkg)
        self.assertEqual(rc.digest(self.archive), before)

    def test_check_against_source(self):
        self.pack()
        with self.assertRaisesRegex(ValueError, "order"):
            release.roundtrip(self.pkg, self.archive, self.fresh, "2"*40)
        self.file.write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "readback"):
            release.roundtrip(self.pkg, self.archive, self.fresh, self.status)
        self.assertFalse((self.fresh/"test").exists())

    def test_extra_zip_entry(self):
        self.pack()
        with release.zipfile.ZipFile(self.archive, "a") as z:
            z.writestr("../unlisted", "invalid")
        with self.assertRaisesRegex(ValueError, "names"):
            release.roundtrip(self.pkg, self.archive, self.fresh, self.status)
        self.assertFalse(self.fresh.exists())

    def test_readme(self):
        obj = dict(profiles={name: {"ctest_passed": 123} for name in rc.PROFILES}, revision=self.status,
                   host=dict(manifest_sha256="1"*64), review=dict(review_sha256="2"*64, generation_sha256="3"*64))
        body = verify.readme(obj).decode()
        self.assertNotIn("@@", body)
        self.assertEqual(body.count("| 123 |"), len(rc.PROFILES))
        self.assertIn("1"*64, body)
        self.assertIn("2"*64, body)
        self.assertIn("3"*64, body)


if __name__ == "__main__":
    unittest.main()
