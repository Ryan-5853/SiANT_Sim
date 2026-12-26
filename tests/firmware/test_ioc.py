"""Import text without passing it to a tool, then rebuild only the native selection."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
FIXTURE = ROOT / "configs/boards/h723-lab.ioc"
RAW = FIXTURE.read_bytes()
TEXT = RAW.decode()
sys.path.insert(0, str(CLI.parent))
from ioc import inspect_ioc  # noqa: E402
from config import Invalid  # noqa: E402


def envelope(**data):
    return dict(schema_version=1, sample="h723-lab", **data)


def invoke(action, request, *args, status=0):
    raw = request if isinstance(request, bytes) else json.dumps(request).encode()
    with TemporaryDirectory() as work:
        result = subprocess.run([sys.executable, CLI, action, *args], input=raw, capture_output=True,
                                timeout=10, cwd=work, env=dict(os.environ, PATH=""))
        if result.returncode != status:
            raise AssertionError((action, result.returncode, result.stderr))
        if os.listdir(work):
            raise AssertionError("Unexpected files")
    if status:
        if result.stdout:
            raise AssertionError("Partial response")
        return json.loads(result.stderr)["error"]["code"]
    return result.stdout if action == "preview-project" else json.loads(result.stdout)


def error(raw):
    try:
        inspect_ioc(raw)
    except Invalid as e:
        return e.error["code"]
    raise AssertionError("Invalid input accepted")


class IOC(unittest.TestCase):
    def test_candidate_and_source_locations(self):
        report = invoke("import-ioc", envelope(ioc=TEXT))
        self.assertEqual(report, invoke("import-ioc", b"", "--input", FIXTURE))
        info = report.pop("ioc")
        self.assertEqual(info["sha256"], sha256(RAW).hexdigest())
        self.assertEqual(info["bytes"], len(RAW))
        self.assertFalse(info["generator_verified"] or report["deployable"] or report["hardware_verified"])
        self.assertIn("board.command.timeout_ms", info["assumed"])
        self.assertNotIn("board.command.baud", info["assumed"])
        self.assertEqual(report["settings"], dict(rx_pin="PB11", tx_pin="PB10", rx_stream=2,
                         tx_stream=3, uart_source="PLL2_Q", baud=921600, timeout_ms=20))
        self.assertEqual(report, invoke("preview", envelope(settings=report["settings"])))
        self.assertEqual(len(report["changes"]), 5)
        rows = info["mapped"] + info["unmapped"]
        self.assertEqual(len(rows), len(TEXT.splitlines()) - 1)
        self.assertEqual(len({row["line"] for row in rows}), len(rows))
        for row in rows:
            self.assertTrue(TEXT.splitlines()[row["line"] - 1].startswith(row["key"] + "="))
        self.assertIn(dict(key="PB11.Signal", field="board.command.rx.pin", value="PB11",
                           line=12), info["mapped"])
        self.assertEqual(RAW, FIXTURE.read_bytes())

    def test_alternate_clock_and_line_endings(self):
        text = TEXT.replace("_PLL2\n", "_D2PCLK1\n").replace("120000000", "130000000")
        raw = ("\ufeff" + text.replace("\n", "\r\n")).encode()
        report = inspect_ioc(raw)
        self.assertEqual(report["settings"]["uart_source"], "PCLK1")
        self.assertEqual(report["resources"]["clock"]["uart_hz"], 130000000)
        self.assertEqual(report["ioc"]["sha256"], sha256(raw).hexdigest())

    def test_preserves_input_and_does_not_echo_unknown_values(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "input ; sample.ioc"
            dest = Path(tmp) / "new"
            raw = RAW + b"\nProjectManager.ProjectLocation=../../private-thing; exit\n"
            path.write_bytes(raw)
            params = (b"", "--input", path, "--output", dest)
            report = invoke("import-ioc", *params)
            self.assertEqual(json.loads((dest / "board.json").read_bytes()), report["resolved"]["board"])
            self.assertEqual(json.loads((dest / "import.json").read_bytes()), report)
            self.assertNotIn("private-thing", str(report))
            self.assertEqual(report["ioc"]["unmapped"][-1]["key"], "ProjectManager.ProjectLocation")
            self.assertEqual(invoke("import-ioc", *params, status=2), "OUTPUT_CONFLICT")
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(set(Path(tmp).iterdir()), {path, dest})
            link = Path(tmp) / "link"
            link.symlink_to(path)
            self.assertEqual(invoke("import-ioc", b"", "--input", link, status=2), "INPUT")
            fifo = Path(tmp) / "fifo"
            os.mkfifo(fifo)
            self.assertEqual(invoke("import-ioc", b"", "--input", fifo, status=2), "INPUT")

    def test_conflict_and_unsupported(self):
        cases = (("Mcu.Name=STM32H723ZETx", "Mcu.Name=STM32H723ZGTx", "IOC_DEVICE"),
                 ("LQFP144", "LQFP100", "IOC_DEVICE"), ("ZET6", "ZGT6", "IOC_DEVICE"),
                 ("PB10", "PA12", "PIN"), ("PB11.Signal=USART3_RX", "", "IOC_MISSING"),
                 ("Dma.Request1=USART3_TX", "Dma.Request1=SPI2_RX", "IOC_CONFLICT"),
                 ("Instance=DMA1_Stream3", "Instance=DMA1_Stream2", "STREAM_CONFLICT"),
                 ("DMA1_Stream3", "DMA2_Stream3", "IOC_UNSUPPORTED"),
                 ("DMA1_Stream3", "DMA1_Stream8", "IOC_UNSUPPORTED"),
                 ("DMA_NORMAL", "DMA_CIRCULAR", "IOC_CONFLICT"),
                 ("PERIPH_TO_MEMORY", "MEMORY_TO_PERIPH", "IOC_CONFLICT"),
                 ("921600", "921600;exit", "IOC_FORMAT"), ("921600", "300", "IOC_UNSUPPORTED"),
                 ("120000000", "130000000", "IOC_CONFLICT"), ("DIVN1=104", "DIVN1=110", "IOC_CONFLICT"),
                 ("SOURCE_PLL2", "SOURCE_PLL3", "IOC_UNSUPPORTED"), ("true\\:5", "false\\:5", "IOC_CONFLICT"),
                 ("UART_PARITY_NONE", "UART_PARITY_EVEN", "IOC_CONFLICT"))
        for before, after, expected in cases:
            with self.subTest(before=before, after=after):
                self.assertEqual(error(TEXT.replace(before, after).encode()), expected)
        for suffix in ("Dma.ADC1.2.Instance=DMA1_Stream2", "PA13(JTMS/SWDIO).Signal=GPIO_Output",
                       "PH0-OSC_IN.Signal=GPIO_Output", "PD8.Signal=USART3_TX", "PB11-signal.Signal=GPIO"):
            self.assertEqual(error(RAW + b"\n" + suffix.encode()), "IOC_CONFLICT")

    def test_limits_and_no_paths(self):
        for suffix, code in ((b"\xff", "IOC_FORMAT"), (b"\x00", "IOC_FORMAT"),
                             (b"Mcu.Package=unknown", "IOC_DUPLICATE"), (b"k=v\\", "IOC_FORMAT"),
                             (b"k" * 129 + b"=v", "IOC_FORMAT"), (b"#\n" * 4096, "SIZE")):
            self.assertEqual(error(RAW + b"\n" + suffix), code)
        self.assertEqual(inspect_ioc(RAW.ljust(131072))["ioc"]["bytes"], 131072)
        self.assertEqual(error(RAW.ljust(131073)), "SIZE")
        for data, code in ((envelope(ioc=None), "TYPE"), (envelope(ioc=TEXT, path="x"), "UNKNOWN"),
                           (b'{"ioc":"x","ioc":"y"}', "DUPLICATE"), (b" " * 262145, "SIZE")):
            self.assertEqual(invoke("import-ioc", data, status=2), code)
        for action in ("import-ioc", "preview-project"):
            for arg in ("--output", "--target"):
                self.assertEqual(invoke(action, b"", arg, "x", status=2), "ARGUMENT")
        self.assertEqual(invoke("preview-project", envelope(settings={"rx_stream": 1}),
                                status=2), "STREAM_CONFLICT")

    def test_zip_is_closed_reproducible_and_contains_only_native_sources(self):
        report = inspect_ioc(RAW)
        settings = envelope(settings=report["settings"])
        raw = invoke("preview-project", settings)
        self.assertEqual(raw, invoke("preview-project", settings))
        pinned = dict(settings, expected_input_sha256=report["input_sha256"])
        self.assertEqual(raw, invoke("preview-project", pinned))
        self.assertEqual(invoke("preview", pinned, status=2), "UNKNOWN")
        for value in (0, None, False, "a" * 64, ""):
            self.assertEqual(invoke("preview-project", dict(pinned, expected_input_sha256=value),
                                    status=2), "STALE_PREVIEW")
        self.assertEqual(invoke("preview-project", dict(pinned, settings={}), status=2), "STALE_PREVIEW")
        with ZipFile(io.BytesIO(raw)) as archive:
            self.assertIsNone(archive.testzip())
            manifest = json.loads(archive.read("project/manifest.json"))
            self.assertEqual(manifest["build_id"], report["input_sha256"])
            expected = {"project/" + key for key in manifest["source_sha256"]}
            self.assertEqual(set(archive.namelist()), expected | {"project/manifest.json"})
            for path in archive.namelist():
                self.assertRegex(path, r"^project/[A-Za-z0-9_-][A-Za-z0-9_.-]+$")
                self.assertNotRegex(path, r"\.(ioc|hex|bin|elf|map|zip)$")
            for name, digest in manifest["source_sha256"].items():
                self.assertEqual(sha256(archive.read("project/" + name)).hexdigest(), digest)
            r = json.loads(archive.read("project/resources.json"))
            self.assertEqual(r, report["resources"])


if __name__ == "__main__":
    unittest.main()
