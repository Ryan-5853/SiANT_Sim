"""Exercise the offline receipt rules without invoking any build or browser."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools"))
import acceptance


class Receipts(unittest.TestCase):
    @staticmethod
    def receipt():
        return ET.fromstring("""<testsuite>
        <testcase name="webui.offline" status="run"><system-out>
# tests 3
# pass 3
# fail 0
# cancelled 0
# skipped 0
# todo 0
</system-out></testcase><testcase name="host" status="run"/></testsuite>""")

    def setUp(self):
        self.inventory = dict(tests=[dict(name=n) for n in ("host", "webui.offline")])
        self.xml = self.receipt()

    def test_inventory_python(self):
        row = dict(name="p1.fill", command=[sys.executable, "cli.py"])
        model = dict(name="p5.reference_decoder", command=["/other/model/python"])
        result = acceptance.check_interpreter({"tests": [row, model]})
        self.assertEqual(Path(result["executable"]), Path(sys.executable).absolute())
        self.assertEqual(result["version"], sys.version.split()[0])
        for entries in ([row, row], [model], [dict(row, command=[])], [dict(row, command=model["command"])]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                acceptance.check_interpreter({"tests": entries})

    def test_names(self):
        self.assertEqual(acceptance.reconcile(self.inventory, self.xml, True)["node"]["pass"], 3)
        with self.assertRaises(ValueError):
            acceptance.reconcile(self.inventory, self.xml, False)
        self.xml[1].set("name", "webui.offline")
        with self.assertRaises(ValueError):
            acceptance.reconcile(self.inventory, self.xml, True)
        with self.assertRaises(ValueError):
            acceptance.reconcile(dict(tests=[]), ET.Element("testsuite"), False)

    def test_ctest(self):
        for tag in ("failure", "skipped", "error"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                xml = self.receipt()
                ET.SubElement(xml[1], tag)
                acceptance.reconcile(self.inventory, xml, True)
        self.xml[1].set("status", "notrun")
        with self.assertRaises(ValueError):
            acceptance.reconcile(self.inventory, self.xml, True)

    def test_node(self):
        raw = self.xml[0][0].text
        self.assertEqual(acceptance.node_counts(raw.replace("#", "ℹ")), acceptance.node_counts(raw))
        for invalid in [raw+raw, raw[:25], raw.replace("# fail", "ℹ fail"), raw.replace("tests 3", "tests 4"), raw.replace("pass 3", "pass 2"),
                        raw.replace("fail 0", "fail 1"), raw.replace("skipped 0", "skipped 1"),
                        raw.replace("todo 0", "todo 1"), raw.replace("cancelled 0", "")]:
            with self.assertRaises(ValueError):
                acceptance.node_counts(invalid)

    def test_archive_pairs(self):
        with TemporaryDirectory() as path:
            base = Path(path)
            project = base/"hal-command-rx0/SiANT_H723ZE"
            project.mkdir(parents=True)
            raw = b"ProjectManager.CustomerFirmwarePackage=../../../STM32Cube_FW_H7_V1.13.1\n"
            (project/"SiANT_H723ZE.ioc").write_bytes(raw)
            config = {"SIANT_WEBUI_CUBES": path, "SIANT_WEBUI_CUBE_IOC": str(base/"copy.ioc")}
            (base/"copy.ioc").write_bytes(raw)
            acceptance.verify_pairs(config)
            (base/"copy.ioc").write_bytes(raw.replace(b"=../", b"=../../"))
            with self.assertRaisesRegex(ValueError, "byte-exact"):
                acceptance.verify_pairs(config)
            record = base/"acceptance.json"
            clock = base/"clock.json"
            for suffix in ("", "_ALT"):
                record.write_bytes(b"{}")
                clock.write_text(json.dumps(dict(acceptance_sha256=acceptance.digest(record))))
                values = {"SIANT_WEBUI_SUITE"+suffix: path, "SIANT_WEBUI_CLOCKS"+suffix: str(clock)}
                acceptance.verify_pairs(values)
                record.write_bytes(b"{}\n")
                with self.assertRaisesRegex(ValueError, "not bound"):
                    acceptance.verify_pairs(values)

    def test_inputs(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            profile = root/"lab.json"
            (root/"model").mkdir()
            (root/"suite").mkdir()
            table = dict(cmake=dict(MODEL_DIR="model"), web=dict(SUITE="suite"))
            profile.write_text(json.dumps(table))
            self.assertEqual(acceptance.assets(root, profile),
                             {"SIANT_MODEL_DIR": str(root/"model"), "SIANT_WEBUI_SUITE": str(root/"suite")})
            for wrong in ("../unknown", "/usr", "missing", "model;extra"):
                table["cmake"]["MODEL_DIR"] = wrong
                profile.write_text(json.dumps(table))
                with self.assertRaises(ValueError):
                    acceptance.assets(root, profile)


@unittest.skipUnless(sys.platform == "linux", "Linux acceptance runner")
class Storage(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.parent = Path(folder.name)
        self.user_file = self.parent/"outside"
        self.user_file.write_bytes(b"keep")
        self.args = SimpleNamespace(preset="release", assets=None, inputs=None, rebuild=False,
                                    jobs=1, output=self.parent/"result", compact=True)

    def fixture(self, args, output, work, ui):
        self.assertFalse(ui)
        self.assertEqual(work.parent if args.compact else work, output)
        (work/"source").mkdir()
        (work/"source"/"dependency").symlink_to(self.user_file)
        (work/"build").mkdir()
        (work/"build"/"test.o").write_bytes(b"temporary")
        (work/"source.tar").write_bytes(b"export")
        (output/"ctest.log").write_bytes(b"transcript")
        (output/"ctest.xml").write_bytes(b"test result")
        return dict(ctest_passed=1, source_sha256=acceptance.digest(work/"source.tar"))

    def test_compact_success(self):
        with patch.object(acceptance, "execute", self.fixture):
            acceptance.run(self.args)
        self.assertEqual({p.name for p in self.args.output.iterdir()},
                         {"acceptance.json", "ctest.log", "ctest.xml"})
        report = json.loads((self.args.output/"acceptance.json").read_bytes())
        self.assertTrue(report["compact"])
        self.assertEqual(self.user_file.read_bytes(), b"keep")

    def test_compact_failure(self):
        def failed(*args):
            self.fixture(*args)
            raise ValueError("test failure")

        with patch.object(acceptance, "execute", failed), self.assertRaisesRegex(ValueError, "test failure"):
            acceptance.run(self.args)
        self.assertEqual({p.name for p in self.args.output.iterdir()}, {"ctest.log", "ctest.xml"})
        self.assertEqual(self.user_file.read_bytes(), b"keep")

    def test_default_and_exclusive_output(self):
        self.args.compact = False
        with patch.object(acceptance, "execute", self.fixture):
            acceptance.run(self.args)
        for path in ("source/dependency", "build/test.o", "source.tar"):
            self.assertTrue((self.args.output/path).is_file())
        self.assertNotIn("compact", json.loads((self.args.output/"acceptance.json").read_bytes()))
        self.args.compact = True
        with patch.object(acceptance, "execute") as execute, self.assertRaises(FileExistsError):
            acceptance.run(self.args)
        execute.assert_not_called()
        self.assertEqual((self.args.output/"source.tar").read_bytes(), b"export")
        self.assertEqual(self.user_file.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
