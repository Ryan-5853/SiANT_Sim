"""Run the CLI as its consumers do, including from a foreign working directory."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"


class Check(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        for group in ("boards", "targets", "firmware"):
            shutil.copytree(ROOT / "configs" / group, self.work / group)
        self.target = self.work / "targets/node0.json"
        self.files = {"board": self.work / "boards/h723-lab.json", "target": self.target,
                      "firmware": self.work / "firmware/command.json"}

    def change(self, key, value):
        kind, *parts = key.split(".")
        path = self.files[kind]
        obj = cur = json.loads(path.read_text())
        for part in parts[:-1]:
            cur = cur[part]
        cur[parts[-1]] = value
        path.write_text(json.dumps(obj))

    def run_cli(self, *args, status=0):
        result = subprocess.run([CLI, "check", "--target", self.target, *args], cwd=self.work,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        data = json.loads(result.stderr if status else result.stdout)
        self.assertEqual(data["ok"], status == 0)
        self.assertEqual(data["schema_version"], 1)
        return data["error"] if status else data

    def reject(self, key, value, code):
        original = self.files[key.split(".")[0]].read_bytes()
        self.change(key, value)
        try:
            error = self.run_cli(status=2)
            self.assertEqual(error["code"], code, error)
            self.assertTrue(error["field"].startswith(key.split(".")[0]), error)
            return error
        finally:
            self.files[key.split(".")[0]].write_bytes(original)

    def test_doctor_rejects_incompatible_arguments(self):
        path = self.work / "forbidden"
        for option in ("--output", "--fault", "--target", "--cube-db", "--input"):
            with self.subTest(option=option):
                result = subprocess.run([CLI, "doctor", option, path], cwd=self.work,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                error = json.loads(result.stderr)["error"]
                self.assertEqual((error["code"], error["field"]), ("ARGUMENT", "doctor"))
                self.assertFalse(path.exists())

    def test_documented_shell_syntax(self):
        for name in ("docs/progress/firmware.md", "firmware/h723/README.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            blocks = re.findall(r"^`{3}sh\n(.*?)^`{3}$", text, flags=re.M | re.S)
            self.assertTrue(blocks)
            for block in blocks:
                parsed = subprocess.run(["sh", "-n"], input=block, capture_output=True, text=True)
                self.assertEqual(parsed.returncode, 0, f"{name} {parsed.stderr}")

    def test_reference_export(self):
        folder = self.work / "empty output"
        folder.mkdir()
        result = self.run_cli("--output", folder)
        for name in ("resources", "resolved", "capabilities", "hardware"):
            self.assertEqual(json.loads((folder / f"{name}.json").read_text()), result[name])
        r, c = result["resources"], result["capabilities"]
        self.assertEqual((r["pins"]["PD8"], r["pins"]["PD9"]), ("command.tx", "command.rx"))
        self.assertEqual((r["clock"]["cpu_hz"], r["clock"]["ahb_hz"], r["clock"]["apb_hz"]),
                         (520000000, 260000000, 130000000))
        self.assertEqual((r["clock"]["flash_latency"], r["clock"]["flash_wrhighfreq"]), (3, 3))
        self.assertEqual((r["uart"]["kernel_hz"], r["uart"]["brr"], r["uart"]["actual_baud"]),
                         (120000000, 40, 3000000))
        self.assertEqual([r["dma"][k]["request_id"] for k in ("rx", "tx")], [45, 46])
        self.assertEqual([r["dma"][k]["address"] for k in ("rx", "tx")], [0x30004000, 0x30004800])
        self.assertEqual(r["flash"]["bytes"], 524288)
        self.assertEqual(c["ops"], ["NOP", "HALT", "RESET", "REPORT", "COPY", "FILL"])
        self.assertFalse(c["deployable"] or c["hardware_verified"])
        self.assertEqual(c["status"], "planned")
        self.assertEqual([c["pools"][k]["base"] for k in ("axi", "dtcm")], [0x01000000, 0x02000000])
        self.assertEqual([c["pools"][k]["bytes"] for k in ("axi", "dtcm")], [262144, 98304])
        self.assertNotIn("cost", result["hardware"])
        self.assertNotIn("ddr", result["hardware"])

    def test_pin_lock_and_alternatives(self):
        self.change("board.command.tx.pin", "PC10")
        result = self.run_cli()["resources"]
        self.assertEqual(result["gpio_clocks"], ["GPIOC", "GPIOD"])
        self.assertNotIn("PD8", result["pins"])
        self.change("board.wiring", {"tx": "PD8"})
        self.assertEqual(self.run_cli(status=2)["code"], "PIN_LOCKED")
        self.change("board.command.tx.pin", "auto")
        self.assertEqual(self.run_cli()["resources"]["uart"]["tx"]["pin"], "PD8")

    def test_pin_conflict(self):
        err = self.reject("board.reserved_pins", {"PD8": "console.tx"}, "PIN_CONFLICT")
        self.assertEqual(err["owners"], ["console.tx", "command.tx"])
        self.assertEqual(err["candidates"], ["PB10", "PC10"])
        self.reject("board.command.tx.pin", "PB11", "PIN")
        self.reject("board.command.tx.af", 8, "AF")
        self.reject("board.command.rx.pin", "PA13", "PIN_CONFLICT")
        self.reject("board.debug.swclk", "PA15", "UNSUPPORTED")
        self.reject("board.reserved_pins", {"PH0": "led"}, "PIN_CONFLICT")

    def test_auto_allocation(self):
        self.change("board.command.tx.pin", "auto")
        self.change("board.reserved_pins", {"PD8": "console.tx"})
        self.change("board.dma.rx.stream", "auto")
        self.change("board.dma.tx.stream", 0)
        a = self.run_cli()
        self.assertEqual(a, self.run_cli())
        self.assertEqual(a["resolved"]["board"]["dma"]["rx"]["stream"], 1)
        self.assertEqual(a["resolved"]["board"]["command"]["tx"]["pin"], "PB10")
        self.assertIn('"auto"', self.files["board"].read_text())

    def test_stream_and_buffer_boundaries(self):
        err = self.reject("board.dma.tx.stream", 0, "STREAM_CONFLICT")
        self.assertEqual(err["owners"], ["dma.rx", "dma.tx"])
        self.assertEqual(err["candidates"], list(range(1, 8)))
        self.change("board.dma.rx.stream", 7)
        self.change("board.dma.tx.offset", 16320)
        self.assertEqual(self.run_cli()["resources"]["dma"]["rx"]["irq_number"], 47)
        self.reject("board.dma.tx.stream", 8, "RANGE")
        self.reject("board.dma.rx.request", "DMA_REQUEST_USART3_TX", "DMAMUX")
        self.reject("board.dma.rx.memory", "DTCM", "DMA_MEMORY")
        self.reject("board.dma.tx.offset", 16352, "DMA_BUFFER")
        self.reject("board.dma.tx.offset", 2016, "DMA_OVERLAP")
        self.reject("board.dma.rx.bytes", 532, "DMA_BUFFER")
        self.reject("board.dma.tx.irq_priority", 16, "RANGE")

    def test_clock_and_baud(self):
        self.change("board.clock.uart_source", "PCLK1")
        uart = self.run_cli()["resources"]["uart"]
        self.assertEqual((uart["brr"], uart["actual_baud"], uart["error_ppm_ceil"]), (43, 3023256, 7752))
        self.reject("board.command.max_error_ppm", 7751, "BAUD")
        self.reject("board.command.baud", 10000000, "BAUD")
        self.reject("board.command.timeout_ms", 2, "TIMEOUT")
        self.reject("board.clock.pll1.n", 110, "UNSUPPORTED")
        self.reject("board.clock.boost", True, "UNSUPPORTED")
        self.reject("board.clock.flash_latency", 0, "UNSUPPORTED")

    def test_baud_near_divider_midpoint(self):
        self.change("board.command.baud", 4706000)
        self.change("board.command.max_error_ppm", 19500)
        # The closer integer divisor 25 has a larger actual baud error (19975 ppm).
        uart = self.run_cli()["resources"]["uart"]
        self.assertEqual((uart["brr"], uart["actual_baud"], uart["error_ppm_ceil"]), (26, 4615385, 19256))
        self.reject("board.command.max_error_ppm", 19255, "BAUD")

    def test_partitions(self):
        for i in range(4):
            with self.subTest(partition=i):
                self.change("board.memory.partition", f"{i:02b}")
                cap = (256 - 64 * i) * 1024
                self.change("firmware.axi_pool_bytes", cap)
                mem = self.run_cli()["resources"]["memory"]
                self.assertEqual(mem["itcm_bytes"] + mem["pools"]["axi"]["region_bytes"], 384 * 1024)
                self.assertEqual(mem["pools"]["axi"]["reserved_bytes"], 65536)
                self.reject("firmware.axi_pool_bytes", cap + 32, "RANGE")
        self.reject("firmware.dtcm_pool_bytes", 98305, "RANGE")
        self.reject("firmware.dtcm_pool_bytes", 33, "ALIGN")
        self.reject("firmware.stack_bytes", 32768, "RANGE")

    def test_flash_protection(self):
        self.reject("board.memory.flash_origin", 0x08020000, "BOOT")
        self.reject("board.memory.flash_bytes", 1048576, "RANGE")
        self.reject("board.memory.reserved_sectors", [3], "FLASH")
        self.change("board.memory.flash_bytes", 3 * 131072)
        self.change("board.memory.reserved_sectors", [3])
        self.assertEqual(self.run_cli()["resources"]["flash"]["bytes"], 393216)
        self.reject("board.memory.reserved_sectors", [3, 3], "FLASH")

    def test_unsupported_capabilities(self):
        self.reject("firmware.profile", "data", "NO_FABRIC")
        self.reject("firmware.profile", "inference", "NO_FABRIC")
        self.reject("firmware.backend", "cubemx", "UNSUPPORTED")
        self.reject("board.device.package", "LQFP100", "UNSUPPORTED")
        self.reject("board.command.instance", "USART2", "UNSUPPORTED")
        self.reject("board.synthetic", False, "UNSUPPORTED")
        self.reject("target.schema_version", True, "UNSUPPORTED")
        self.reject("target.node_id", True, "RANGE")
        self.reject("target.node_id", 32, "RANGE")
        self.reject("target.board", "/tmp/board.json", "PATH")
        self.change("target.node_id", 31)
        self.assertEqual(self.run_cli()["capabilities"]["node_id"], 31)

    def test_bad_inputs(self):
        self.reject("board.command.ignored", True, "UNKNOWN")
        for raw, code in ((b'{"a":1,"a":2}', "DUPLICATE"), (b'{}', "MISSING"),
                          (b'{"a":NaN}', "JSON"), (b'{"a":0.1}', "JSON"), (b"\xff", "JSON")):
            self.target.write_bytes(raw)
            self.assertEqual(self.run_cli(status=2)["code"], code)
        self.target.unlink()
        self.assertEqual(self.run_cli(status=5)["code"], "INPUT")

    def test_nonempty_output_retained(self):
        original = self.target.read_bytes()
        self.assertEqual(self.run_cli("--output", self.target.parent, status=2)["code"], "OUTPUT_CONFLICT")
        self.assertEqual(original, self.target.read_bytes())
        dest = self.work / "empty"
        dest.mkdir()
        link = self.work / "link"
        link.symlink_to(dest)
        self.assertEqual(self.run_cli("--output", link, status=2)["code"], "OUTPUT_CONFLICT")
        self.assertEqual(list(dest.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
