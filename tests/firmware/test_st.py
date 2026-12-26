"""Optional offline vendor-package checks with a real Arm compiler, no probe."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
VENDOR = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(CLI.parent))
from config import Invalid  # noqa: E402
from panel import candidate  # noqa: E402
from st_check import DB, PACKAGE, compile_evidence, pins, read_db  # noqa: E402


class Vendor(unittest.TestCase):
    def test_real_headers_and_pins(self):
        for flag, path, rx, tx in (("--input", "configs/boards/h723-lab.ioc", 70, 69),
                                   ("--target", "configs/targets/node0.json", 78, 77)):
            result = subprocess.check_output([CLI, "verify-st", "--vendor-root", VENDOR, flag, ROOT / path])
            report = json.loads(result)
            self.assertTrue(report["ok"])
            self.assertFalse(report["hardware_verified"] or report["deployable"] or report["generator_verified"])
            self.assertEqual(report["part"], "STM32H723ZET6")
            self.assertEqual(report["package"], "LQFP144")
            self.assertEqual(report["package_version"], "FW.H7.1.13.1")
            self.assertEqual(report["arm"]["checks"], 68)
            table = report["pin_table"]
            for name, number in (("rx", rx), ("tx", tx)):
                pin = report["resources"]["uart"][name]["pin"]
                self.assertTrue(table[pin]["selected"])
                self.assertEqual(table[pin]["package_pin"], number)
                self.assertEqual(table[pin]["af"], "GPIO_AF7_USART3")

    def test_wrong_irq_and_af_are_detected(self):
        mcu, gpio, _ = read_db(VENDOR)
        r = candidate(dict(tx_pin="PC10", rx_pin="PC11", rx_stream=7, uart_source="PCLK1"))["resources"]
        table = pins(mcu, gpio, r)
        self.assertEqual(table["PC10"]["package_pin"], 111)
        self.assertEqual(table["PC11"]["package_pin"], 112)
        compile_evidence(VENDOR, r)
        bad = deepcopy(r)
        bad["irq"]["USART3_IRQn"]["number"] = 51
        with self.assertRaises(Invalid) as err:
            compile_evidence(VENDOR, bad)
        self.assertIn("USART3_IRQn", str(err.exception))
        bad["uart"]["rx"]["af"] = 8
        with self.assertRaisesRegex(Invalid, "ST"):
            pins(mcu, gpio, bad)

    def test_wrong_vendor_files_rejected(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            for key in DB:
                path = dest / key
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((VENDOR / key).read_bytes())
            read_db(dest)
            (dest / PACKAGE / "package.xml").write_bytes(b"<Package/>")
            with self.assertRaisesRegex(Invalid, "ST"):
                read_db(dest)
            with self.assertRaisesRegex(Invalid, "ST"):
                compile_evidence(dest, candidate({})["resources"])


if __name__ == "__main__":
    unittest.main()
