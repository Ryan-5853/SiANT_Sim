"""Exercise the GUI contract without a server, compiler, path parameter or output file."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
sys.path.insert(0, str(CLI.parent))
from panel import preview  # noqa: E402


def payload(**settings):
    return dict(schema_version=1, sample="h723-lab", settings=settings)


class Preview(unittest.TestCase):
    def run_preview(self, request, *extra, status=0):
        raw = request if isinstance(request, bytes) else json.dumps(request).encode()
        with tempfile.TemporaryDirectory() as work:
            result = subprocess.run([sys.executable, CLI, "preview", *extra], input=raw, cwd=work,
                                    capture_output=True, timeout=10, env=dict(os.environ, PATH=""))
            self.assertEqual(result.returncode, status, result.stderr or result.stdout)
            self.assertEqual(list(Path(work).iterdir()), [])
        obj = json.loads(result.stderr if status else result.stdout)
        self.assertIs(obj["ok"], status == 0)
        return obj["error"] if status else obj

    def test_same_resolver_as_cli(self):
        original = subprocess.check_output([CLI, "check", "--target", ROOT / "configs/targets/node0.json"])
        report = self.run_preview(payload())
        for key, value in json.loads(original).items():
            self.assertEqual(report[key], value)
        self.assertEqual(report["changes"], [])
        self.assertEqual(report["resource_changes"], [])
        self.assertEqual(report["choices"]["rx_stream"], list(range(8)))
        self.assertEqual(report["choices"]["tx_pin"], ["PD8", "PB10", "PC10"])
        self.assertFalse(report["hardware_verified"] or report["deployable"])
        self.assertEqual(self.run_preview(payload(**report["settings"])), report)

    def test_changed_resources_and_immutable_sample(self):
        board = ROOT / "configs/boards/h723-lab.json"
        original = board.read_bytes()
        baseline = self.run_preview(payload())
        report = self.run_preview(payload(rx_stream=7, tx_pin="PB10", rx_pin="PC11", uart_source="PCLK1"))
        changes = {change["field"]: change for change in report["changes"]}
        self.assertEqual(changes["rx_stream"], dict(field="rx_stream", before=0, after=7))
        self.assertNotIn("tx_stream", changes)
        resource_changes = {change["field"]: change for change in report["resource_changes"]}
        self.assertEqual(resource_changes["uart.tx.pin"]["before"], "PD8")
        self.assertEqual(resource_changes["uart.rx.pin"]["after"], "PC11")
        self.assertEqual(resource_changes["dma.rx.irq_number"]["after"], 47)
        self.assertIsNone(resource_changes["irq.DMA1_Stream0_IRQn"]["after"])
        self.assertEqual(report["resources"]["gpio_clocks"], ["GPIOB", "GPIOC"])
        self.assertEqual(report["resources"]["uart"]["brr"], 43)
        self.assertEqual(report["resources"]["dma"]["tx"], baseline["resources"]["dma"]["tx"])
        self.assertNotEqual(report["input_sha256"], baseline["input_sha256"])
        self.assertEqual(board.read_bytes(), original)
        self.assertEqual(self.run_preview(payload()), baseline)

    def test_conflicts(self):
        err = self.run_preview(payload(rx_stream=1), status=2)
        self.assertEqual(err["code"], "STREAM_CONFLICT")
        self.assertEqual(err["owners"], ["dma.rx", "dma.tx"])
        self.assertEqual(err["candidates"], [0, 2, 3, 4, 5, 6, 7])
        self.assertEqual(self.run_preview(payload(tx_pin="PD9"), status=2)["code"], "PIN")
        self.assertEqual(self.run_preview(payload(baud=115200), status=2)["code"], "TIMEOUT")
        slow = self.run_preview(payload(baud=115200, timeout_ms=50))
        self.assertEqual(slow["resources"]["uart"]["max_frame_ms"], 47)
        self.assertEqual(slow["settings"]["timeout_ms"], 50)

    def test_no_paths_commands_or_arbitrary_overrides(self):
        cases = ((payload(path="fixture"), "UNKNOWN"), (payload(rx_stream=True), "UNSUPPORTED"),
                 (payload(rx_stream=8), "UNSUPPORTED"), (payload(tx_stream=-1), "UNSUPPORTED"),
                 (payload(node_id=2), "UNKNOWN"), (payload(command={"pin": "PD8"}), "UNKNOWN"),
                 (dict(payload(), sample="node0.json"), "UNSUPPORTED"),
                 (dict(payload(), settings=None), "TYPE"), (dict(payload(), output="out"), "UNKNOWN"),
                 (b'{"x":1,"x":2}', "DUPLICATE"), (b" " * 8193, "SIZE"))
        for data, code in cases:
            with self.subTest(code=code):
                self.assertEqual(self.run_preview(data, status=2)["code"], code)
        for arg in ("--output", "--target"):
            self.assertEqual(self.run_preview(payload(), arg, "test", status=2)["code"], "ARGUMENT")

    def test_exhaustive_stream_pairs(self):
        with patch("subprocess.run", side_effect=AssertionError("no toolchain invocation")):
            for rx in range(8):
                for tx in range(8):
                    if rx == tx:
                        continue
                    request = payload(rx_stream=rx, tx_stream=tx)
                    result = preview(io.BytesIO(json.dumps(request).encode()))
                    irq = result["resources"]["irq"]
                    self.assertEqual(len(irq), 4)
                    self.assertIn(f"DMA1_Stream{rx}_IRQn", irq)
                    self.assertIn(f"DMA1_Stream{tx}_IRQn", irq)


if __name__ == "__main__":
    unittest.main()
