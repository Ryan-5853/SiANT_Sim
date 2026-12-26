"""Read a real, previously generated Linux laboratory run. Never launch CubeMX."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
VENDOR, DB, RUN = (Path(sys.argv.pop(1)).resolve() for _ in range(3))
sys.path.insert(0, str(CLI.parent))
from config import Invalid  # noqa: E402
from cubemx import (NAME, PROJECT_FILES, check_csv, check_hal, check_iocs, check_log, timebase)  # noqa: E402


class Generated(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.iocs = {name: (RUN / name).read_bytes() for name in
                    (NAME + ".ioc", f"{NAME}/{NAME}.ioc", "defaults.ioc")}
        cls.files = {name: (RUN / NAME / name).read_text() for name in PROJECT_FILES}
        cls.report, cls.hardware = check_iocs(cls.iocs)

    def test_real_package_and_generation(self):
        report = json.loads(subprocess.check_output([CLI, "verify-cubemx", "--input", RUN,
                                                    "--vendor-root", VENDOR, "--cube-db", DB]))
        self.assertTrue(report["ok"] and report["generator_verified"])
        self.assertFalse(report["deployable"] or report["hardware_verified"] or report["native_runtime_linked"])
        self.assertEqual(report["clock"]["cpu_hz"], 520000000)
        self.assertEqual(report["clock"]["uart_hz"], 120000000)
        self.assertEqual(report["arm"]["checks"], 68)
        self.assertEqual(report["hal_checks"], 88)
        self.assertEqual(len(report["data_candidates"]["pin_options"]), 61)
        self.assertIsNone(report["data_candidates"]["physical_protocol"])
        self.assertEqual(report["arm"]["data"]["cache_adapter"], "compiled_only")
        tick = report["hal_timebase"]
        self.assertFalse(tick["hardware_verified"] or tick["elf_binding_verified"] or tick["deployable"])
        self.assertEqual(tick["source_complete"], "void SysTick_Handler(void)" in self.files["Src/stm32h7xx_it.c"])
        self.assertEqual(tick["status"], "source_checked" if tick["source_complete"] else "incomplete")
        self.assertEqual(report["settings"], self.report["settings"])
        self.assertEqual(report["ioc"]["sha256"], self.report["ioc"]["sha256"])
        self.assertEqual(len(report["native_differences"]), 0 if self.hardware[0] == "GPIO_PULLUP" else 4)
        self.assertTrue(all((RUN / name).read_bytes() == raw for name, raw in self.iocs.items()))

        csv = (RUN / "pinout.csv").read_text()
        for broken in (csv.replace('"77","PD8"', '"77","PD9"'), csv.replace("USART3_TX", "USART1_TX"),
                       csv + '"145","PD8","I/O","USART3_TX",""\n'):
            with self.assertRaises(Invalid):
                check_csv(broken, report["pin_table"])

    def test_timebase_is_independent_from_pin_and_clock_resources(self):
        ioc = br"NVIC.SysTick_IRQn=true\:15\:0\:false\:false\:true\:false\:true\:false" + b"\n"
        irq, header = "Src/stm32h7xx_it.c", "Inc/stm32h7xx_it.h"
        method = "void SysTick_Handler(void) { HAL_IncTick(); }"
        files = dict(self.files, **{irq: method, header: "void SysTick_Handler(void);"})
        valid = timebase(files, ioc)
        self.assertTrue(valid["source_complete"], valid)
        for body in ("", "// " + method, "/* " + method + " */", "__weak " + method, "static " + method,
                     method + "\n" + method, method.replace("HAL_IncTick();", "/* HAL_IncTick(); */"),
                     method.replace("HAL_IncTick();", "HAL_IncTick(); HAL_IncTick();"),
                     "#if 0\n" + method + "\n#endif"):
            bad = timebase(dict(files, **{irq: body}), ioc)
            self.assertFalse(bad["source_complete"], body)
        self.assertFalse(timebase(dict(files, **{header: ""}), ioc)["source_complete"])
        name = "startup_stm32h723xx.s"
        broken = dict(files, **{name: files[name].replace("SysTick_Handler", "Default_Handler")})
        self.assertFalse(timebase(broken, ioc)["source_checks"]["vector_slot_15"])
        self.assertFalse(timebase(files, ioc.replace(b"NVIC.SysTick_IRQn=", b"Unused="))["source_complete"])
        old = ioc.replace(br"false\:false\:true", br"false\:false\:false")
        self.assertFalse(timebase(files, old)["source_checks"]["generation_flag"])

    def test_rejects_generated_source_drift(self):
        msp, main, irq = "Src/stm32h7xx_hal_msp.c", "Src/main.c", "Src/stm32h7xx_it.c"
        edits = [(main, "/* USER CODE END 2 */", ""), (main, "/* USER CODE BEGIN 2 */", "/* USER CODE BEGIN 2 */" * 2),
                 (main, "MX_DMA_Init();", ""), (main, "PLL.PLLP = 1;", "PLL.PLLP = 2;"),
                 (msp, "GPIO_AF7_USART3", "GPIO_AF8_USART3"), (msp, self.hardware[0], "GPIO_PULLDOWN"),
                 (msp, "DMA_REQUEST_USART3_RX", "DMA_REQUEST_USART3_TX"),
                 (msp, "DMA_CIRCULAR", "DMA_NORMAL"), (msp, "PLL2Q = 4;", "PLL2Q = 6;"),
                 (irq, "HAL_DMA_IRQHandler(&hdma_usart3_rx);", "/* HAL_DMA_IRQHandler(&hdma_usart3_rx); */"),
                 (irq, "HAL_UART_IRQHandler(&huart3);", "HAL_UART_IRQHandler(&huart1);"),
                 ("STM32H723xx_FLASH.ld", "LENGTH = 512K", "LENGTH = 1024K")]
        for file, token, new in edits:
            with self.subTest(file=file, token=token):
                self.assertIn(token, self.files[file])
                changed = dict(self.files)
                changed[file] = changed[file].replace(token, new)
                with self.assertRaises(Invalid):
                    check_hal(changed, self.report, self.hardware)

    def test_rejects_unexpected_project_or_migration(self):
        for name, before, after in ((NAME + ".ioc", "STM32H723ZET6", "STM32H723ZGT6"),
                                    ("defaults.ioc", "FLASH_LATENCY_3", "FLASH_LATENCY_2"),
                                    ("defaults.ioc", "DB.6.0.181", "DB.6.0.180"),
                                    ("defaults.ioc", "WORDLENGTH_8B", "WORDLENGTH_9B"),
                                    ("defaults.ioc", "RCC_SYSCLK_DIV1", "RCC_SYSCLK_DIV2"),
                                    (f"{NAME}/{NAME}.ioc", "V1.13.1", "V1.13.0")):
            with self.subTest(name=name, token=before):
                changed = dict(self.iocs)
                self.assertIn(before.encode(), changed[name])
                changed[name] = changed[name].replace(before.encode(), after.encode())
                with self.assertRaises(Invalid):
                    check_iocs(changed)
        log = (RUN / "mx.log").read_text()
        for broken in ("[ERROR] Failed\n" + log, "migration\n" + log, log.replace("Bye bye", "")):
            with self.assertRaises(Invalid):
                check_log(broken)


if __name__ == "__main__":
    unittest.main()
