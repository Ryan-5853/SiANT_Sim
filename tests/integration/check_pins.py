"""Verify the H723ZE pin table rules without CubeMX, vendor data or attached hardware."""
import csv
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/boards"))
import pin_review as check


def fixture(octal):
    signals = check.COMMON | (check.OCTAL if octal else {})
    return [list(check.COLUMNS)] + [
        [str(i), name+check.ALIASES.get(i, ""), check.pin_type(name), signals.get(i, ""), ""]
        for i, name in enumerate(check.LOCATIONS, 1)]


def dump(rows):
    data = io.StringIO(newline="")
    csv.writer(data).writerows(rows)
    return data.getvalue().encode("utf-8-sig")


class Package(unittest.TestCase):
    def test_view(self):
        pins = check.table(dump(fixture(True)), True)
        self.assertEqual(len(pins), 144)
        for pos in (52, 62, 121, 131):
            self.assertEqual(pins[pos-2]["pin"], "VSS")
            self.assertEqual(pins[pos-1]["pin"], "VDD")
        for pos, pin, signal in ((1, "PE2", "OCTOSPIM_P1_IO2"), (23, "PH0-OSC_IN", "RCC_OSC_IN"),
                                 (77, "PD8", "USART3_TX"), (78, "PD9", "USART3_RX"),
                                 (91, "PG6", "OCTOSPIM_P1_NCS"), (109, "PA14", "DEBUG_JTCK-SWCLK")):
            self.assertEqual((pins[pos-1]["pin"], pins[pos-1]["signal"]), (pin, signal))
        for octal in (True, False):
            with self.assertRaises(ValueError):
                check.table(dump(fixture(octal)), not octal)

    def test_corrupt(self):
        for n, col, bad in ((0, 0, "Index"), (1, 0, "144"), (131, 1, "VSS"), (52, 1, "VSS"),
                            (62, 1, "VSS"), (121, 1, "VSS"), (77, 3, "USART3_RX"), (52, 2, "I/O"),
                            (109, 1, "PA14(x)"), (143, 4, "GPIO"), (80, 3, "OCTOSPIM_P1_IO1")):
            rows = fixture(True)
            rows[n][col] = bad
            with self.subTest(line=n, column=col), self.assertRaises(ValueError):
                check.table(dump(rows), True)
        rows = fixture(True)
        for bad in (rows[:-1], rows+rows[1:2], [*rows[:3], *rows[4:], rows[3]]):
            with self.assertRaises(ValueError):
                check.table(dump(bad), True)
        with self.assertRaises(ValueError):
            check.decode(b'{"part":1,"part":2}')

    def prepare(self, root):
        flags = dict(hardware_verified=False, flashed=False, deployable=False)
        lab = dict(**flags, kind="siant-h723-linux-lab", part=check.PART, mmio="synthetic", projects={})
        for group, file in check.FOLDERS.items():
            octal = group == "ospi/ospi"
            for rx in (0, 2):
                key = f"{group}-rx{rx}"
                folder = root/key
                folder.mkdir(parents=True)
                raw = dump(fixture(octal))
                (folder/"pinout.csv").write_bytes(raw)
                report = dict(**flags, package="LQFP144", pinout_sha256=check.sha(raw))
                if octal:
                    pins = {check.LOCATIONS[i-1]: dict(pin=check.LOCATIONS[i-1], package_pin=i,
                            port="P1", signal=check.OCTAL[i], af=af, macro=f"GPIO_AF{af}_OCTOSPIM_P1",
                            blocked_by=None) for i, (_, af) in check.PORT.items()}
                    report.update(part=check.PART, uart_tx_stream=1, uart_rx_stream=rx, controller="OCTOSPI1",
                                  manager_port=1, dqs=False, pins=pins)
                else:
                    report.update(chip=check.PART, rx_stream=rx, generator_verified=True, settings=dict(
                        rx_stream=rx, tx_stream=1, tx_pin="PD8", rx_pin="PD9", baud=3000000))
                data = json.dumps(report).encode()
                (folder/file).write_bytes(data)
                lab["projects"][key] = dict(rx_stream=rx, report_sha256=check.sha(data))
        (root/"acceptance.json").write_text(json.dumps(lab))
        return lab

    def test_chain(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            lab = self.prepare(root)
            result = check.review(root)
            self.assertEqual(result["types"], {"I/O": 114, "Power": 27, "Reset": 1, "Boot": 1, "MonoIO": 1})
            self.assertEqual(sum(bool(p["signal"]) for p in result["pins"]), 6)
            self.assertEqual(sum(bool(p["ospi_signal"]) for p in result["pins"]), 16)
            self.assertEqual((result["pins"][76]["af"], result["pins"][90]["af"]), (7, 10))
            check.export(result, root/"review")
            with self.assertRaises(FileExistsError):
                check.export(result, root/"review")
            self.assertEqual(json.loads((root/"review/pin-review.json").read_bytes()), result)
            with (root/"review/pin-review.csv").open(newline="") as f:
                self.assertEqual(len(list(csv.DictReader(f))), 144)
            key = "ospi/ospi-rx2"
            csv_file = root/key/"pinout.csv"
            raw = csv_file.read_bytes()
            csv_file.write_bytes(raw+b"\n")
            with self.assertRaisesRegex(ValueError, "unbound"):
                check.review(root)
            csv_file.write_bytes(raw)
            path = root/key/"ospi-resources.json"
            report = json.loads(path.read_bytes())
            report["pins"]["PE7"]["af"] = 9
            path.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "wrong project"):
                check.review(root)
            lab["projects"][key]["report_sha256"] = check.sha(path.read_bytes())
            (root/"acceptance.json").write_text(json.dumps(lab))
            with self.assertRaisesRegex(ValueError, "OCTOSPIM"):
                check.review(root)
            lab["hardware_verified"] = True
            (root/"acceptance.json").write_text(json.dumps(lab))
            with self.assertRaisesRegex(ValueError, "offline"):
                check.review(root)


if __name__ == "__main__":
    unittest.main()
