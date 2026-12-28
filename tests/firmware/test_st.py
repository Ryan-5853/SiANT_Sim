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
from st_data import data_candidates, example  # noqa: E402
from st_check import DB, PACKAGE, compile_evidence, pins, read_db, stage_headers  # noqa: E402


class Vendor(unittest.TestCase):
    def test_compile_read_only_dwt_adapter(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)
            includes = stage_headers(VENDOR, dest)
            source = ROOT / "firmware/bench/dwt_cmsis.c"
            subprocess.run(["arm-none-eabi-gcc", "-std=c11", "-mcpu=cortex-m7", "-mthumb",
                            "-mfpu=fpv5-d16", "-mfloat-abi=hard", "-DSTM32H723xx", "-Os",
                            "-ffreestanding", "-Wall", "-Wextra", "-Werror", *includes,
                            "-c", source, "-o", dest / "dwt.o"], check=True)
            disassembly = subprocess.check_output(["arm-none-eabi-objdump", "-d", dest / "dwt.o"],
                                                   text=True).lower()
            for token in ("<fw_read_dwt>", "dsb", "isb"):
                self.assertIn(token, disassembly)
            self.assertNotIn("cpsid", disassembly)
            self.assertNotIn("cpsie", disassembly)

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
            data = report["data_candidates"]
            self.assertEqual(len(data["pin_options"]), 61)
            self.assertFalse(data["reserved"] or data["hardware_verified"] or data["deployable"])
            self.assertIsNone(data["physical_protocol"])
            self.assertIsNone(data["clock"]["bus_hz"])
            self.assertEqual(data["mdma"]["requests"]["OCTOSPI1"], dict(fifo_threshold=22, transfer_complete=23))
            self.assertEqual(data["mdma"]["requests"]["OCTOSPI2"], dict(fifo_threshold=32, transfer_complete=33))
            self.assertEqual(report["arm"]["data"]["cache_adapter"], "compiled_only")
            self.assertEqual(len(report["arm"]["data"]["callbacks"]), 5)
            for group in data["illustrative_pin_sets"].values():
                for mode, pins in group.items():
                    self.assertEqual(len(set(pins.values())), 10 + (mode == "octal_with_dqs"))
                    self.assertFalse(set(pins.values()) & report["resources"]["pins"].keys())
            table = report["pin_table"]
            for name, number in (("rx", rx), ("tx", tx)):
                pin = report["resources"]["uart"][name]["pin"]
                self.assertTrue(table[pin]["selected"])
                self.assertEqual(table[pin]["package_pin"], number)
                self.assertEqual(table[pin]["af"], "GPIO_AF7_USART3")

    def test_reserved_uart_options_are_not_assignments(self):
        # Both automatic and explicit assignment, including a user-provided
        # label that happens to have the same spelling as an internal owner.
        path = ROOT/"configs/targets/node0.json"
        target = json.loads(path.read_bytes())
        board = json.loads((path.parent/target["board"]).read_bytes())
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base/"firmware.json").write_bytes((path.parent/target["firmware"]).read_bytes())
            target.update(board="board.json", firmware="firmware.json")
            (base/"target.json").write_text(json.dumps(target))
            board["command"]["rx"]["pin"] = "auto"
            for name in ("led", "command.tx"):
                board["reserved_pins"] = {"PC10": name, "PD9": "console.rx"}
                (base/"board.json").write_text(json.dumps(board))
                raw = subprocess.check_output([CLI, "verify-st", "--vendor-root", VENDOR,
                                               "--target", base/"target.json"])
                report = json.loads(raw)
                pins = report["pin_table"]
                chosen = {pin: item["signal"] for pin, item in pins.items()
                          if item["selected"] and item["signal"].startswith("USART3_")}
                self.assertEqual(chosen, {"PD8": "USART3_TX", "PB11": "USART3_RX"})
                for pin, owner in board["reserved_pins"].items():
                    self.assertEqual(report["resources"]["pins"][pin], owner)
                    self.assertFalse(pins[pin]["selected"])
                blocked = [p["blocked_by"] for p in report["data_candidates"]["pin_options"] if p["pin"] == "PC10"]
                self.assertEqual(blocked, [name])

    def test_uart_claim_must_match_assignment(self):
        mcu, gpio, _ = read_db(VENDOR)
        for tx in ("PD8", "PB10", "PC10"):
            for rx in ("PD9", "PB11", "PC11"):
                r = candidate(dict(tx_pin=tx, rx_pin=rx))["resources"]
                table = pins(mcu, gpio, r)
                self.assertEqual({p for p, item in table.items()
                                  if item["selected"] and item["signal"].startswith("USART3_")}, {tx, rx})
                r["pins"][tx] = "led"
                with self.assertRaises(Invalid):
                    pins(mcu, gpio, r)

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

    def test_data_candidates_and_ownership(self):
        mcu, gpio, _ = read_db(VENDOR)
        r = candidate(dict(tx_pin="PC10", rx_pin="PC11"))["resources"]
        data = data_candidates(mcu, gpio, r)
        blocked = {(p["pin"], p["signal"]): p["blocked_by"] for p in data["pin_options"] if p["blocked_by"]}
        self.assertEqual(blocked[("PC10", "OCTOSPIM_P1_IO1")], "command.tx")
        self.assertEqual(blocked[("PC11", "OCTOSPIM_P1_NCS")], "command.rx")
        self.assertEqual(blocked[("PC3_C", "OCTOSPIM_P1_IO0")], "analog_switch_unverified")
        r["pins"]["PG10"] = "other"
        self.assertIsNone(data_candidates(mcu, gpio, r)["illustrative_pin_sets"]["P2"]["octal"])
        bad = deepcopy(data)
        bad["mdma"]["requests"]["OCTOSPI2"]["transfer_complete"] = 32
        with self.assertRaises(Invalid) as err:
            compile_evidence(VENDOR, r, bad)
        self.assertIn("MDMA_REQUEST_OCTOSPI2_TC", str(err.exception))

    def test_pin_assignment_handles_shared_candidates(self):
        pads = [dict(pin=p, signal=s, blocked_by=None) for p, s in
                (("A", "IO0"), ("B", "IO0"), ("A", "IO1"), ("C", "IO1"), ("C", "CLK"))]
        self.assertEqual(example(pads, ["IO0", "IO1", "CLK"]), {"IO0": "B", "IO1": "A", "CLK": "C"})
        self.assertIsNone(example(pads[:-1], ["IO0", "IO1", "CLK"]))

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
