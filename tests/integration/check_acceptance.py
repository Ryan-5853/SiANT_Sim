"""Exercise the offline receipt rules without invoking any build or browser."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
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


if __name__ == "__main__":
    unittest.main()
