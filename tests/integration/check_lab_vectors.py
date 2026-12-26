"""Exercise the isolated CubeMX lab contracts without launching a vendor tool."""
import hashlib
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/boards"))
import cubemx_lab as lab
import cubemx_command as command
import cubemx_ospi as octal


class Laboratory(unittest.TestCase):
    def test_ospi_report_records_exact_sources_and_artifacts(self):
        evidence = dict(controller="OCTOSPI1", hardware_verified=False, uart_rx_stream=0)
        build = dict(sha256={"abc.bin": "a"*64}, flash_bytes=19384)
        record = dict(evidence, build=build, clean_rebuild_match=["bin", "hex"], command_runtime_linked=False)
        raw = (json.dumps(record, indent=2)+"\n").encode()
        self.assertEqual(octal.match_report(raw, evidence, build), hashlib.sha256(raw).hexdigest())
        for damaged in (raw+b" ", raw.replace(b"19384", b"19385"), raw.replace(b"false", b"true"),
                        raw[:-1], raw.replace(b'"uart_rx_stream": 0',
                                                                       b'"uart_rx_stream": 2'),
                        raw.replace(b'"controller":', b'"controller":"OCTOSPI1","controller":')):
            with self.assertRaisesRegex(ValueError, "resource report"):
                octal.match_report(damaged, evidence, build)
        with self.assertRaisesRegex(ValueError, "resource report"):
            octal.match_report(raw, evidence, dict(build, sha256={"abc.bin": "b"*64}))

    def test_only_receive_stream_moves(self):
        base = lab.input_config(0)
        moved = lab.input_config(2)
        self.assertEqual(base.count(b"DMA1_Stream0"), 2)
        self.assertEqual(base.replace(b"DMA1_Stream0", b"DMA1_Stream2"), moved)
        self.assertIn(b"DMA1_Stream1", moved)
        self.assertIn(b"NVIC.SysTick_IRQn=true", moved)
        for stream in (-1, 1, 3, 8, True, 2.0):
            with self.assertRaises(ValueError):
                lab.input_config(stream)

    def test_active_and_unused_handlers(self):
        symbols = dict(Reset_Handler=0x08000100, DMA1_Stream0_IRQHandler=0x08000110,
                       DMA1_Stream1_IRQHandler=0x08000120, DMA1_Stream2_IRQHandler=0x08000130,
                       USART3_IRQHandler=0x08000140, Default_Handler=0x08000150)
        data = bytearray(512)
        for i, name in lab.CORE_HANDLERS.items():
            symbols[name] = 0x08000160+2*i
            struct.pack_into("<I", data, 4*i, symbols[name] | 1)
        struct.pack_into("<2I", data, 0, 0x20020000, 0x08000101)
        struct.pack_into("<3I", data, 4*27, 0x08000111, 0x08000121, 0x08000151)
        struct.pack_into("<I", data, 4*55, 0x08000141)
        vectors = lab.inspect_vectors(data, symbols, 0)
        self.assertEqual(vectors["IRQ_13"], "Default_Handler")
        with self.assertRaisesRegex(ValueError, "IRQ"):
            lab.inspect_vectors(data, symbols, 2)
        weak = dict(symbols, SysTick_Handler=symbols["Default_Handler"])
        alias = data.copy()
        struct.pack_into("<I", alias, 4*15, weak["SysTick_Handler"] | 1)
        with self.assertRaisesRegex(ValueError, "SysTick"):
            lab.inspect_vectors(alias, weak, 0)
        for i in [0, 1, *lab.CORE_HANDLERS, 27, 28, 29, 55]:
            damaged = data.copy()
            damaged[4*i] ^= 1
            with self.subTest(index=i), self.assertRaises(ValueError):
                lab.inspect_vectors(damaged, symbols, 0)
        with self.assertRaisesRegex(ValueError, "length"):
            lab.inspect_vectors(data[:220], symbols, 0)

    def test_linked_timebase_is_not_just_a_named_handler(self):
        edges = {"main": ["HAL_Init", "SystemClock_Config", "HAL_UART_Init"],
                 "HAL_Init": ["HAL_InitTick"], "HAL_InitTick": ["HAL_SYSTICK_Config"],
                 "SysTick_Handler": ["HAL_IncTick"], "DMA1_Stream0_IRQHandler": ["HAL_DMA_IRQHandler"],
                 "DMA1_Stream1_IRQHandler": ["HAL_DMA_IRQHandler"], "USART3_IRQHandler": ["HAL_UART_IRQHandler"]}
        strong = set(lab.CORE_HANDLERS.values()) | set(edges)
        symbols = {v: 0x8000000+i*4 for i, v in enumerate(sorted(set(sum(edges.values(), []))))}
        asm = "".join(f"08001234 <{k}>:\n"+"".join(
            f" 8001234: f7ff b9a1    b.w {symbols[x]:x} <{x}>\n" for x in targets)
            for k, targets in edges.items())
        self.assertEqual(len(lab.inspect_calls(asm, symbols, strong, 0)), 9)
        with self.assertRaisesRegex(ValueError, "SysTick"):
            lab.inspect_calls(asm, symbols, strong-{"SysTick_Handler"}, 0)
        with self.assertRaisesRegex(ValueError, "HAL_IncTick"):
            lab.inspect_calls(asm.replace("HAL_IncTick", "Default_Handler"), symbols, strong, 0)

        with self.assertRaisesRegex(ValueError, "siant_command_main"):
            lab.inspect_calls(asm, symbols, strong, 0, ram_selftest=True)
        edges.update(main=["HAL_Init", "SystemClock_Config", "siant_command_main"],
                     siant_command_main=["fw_ram_selftest", "fw_init", "__wrap_board_init"],
                     __wrap_board_init=["HAL_UART_Init", "board_init"])
        symbols = {v: 0x8000000+i*4 for i, v in enumerate(sorted(set(sum(edges.values(), []))))}
        asm = "".join(f"08001234 <{k}>:\n"+"".join(
            f" 8001234: f7ff b9a1    b.w {symbols[x]:x} <{x}>\n" for x in targets)
            for k, targets in edges.items())
        self.assertEqual(len(lab.inspect_calls(asm, symbols, strong, 0, ram_selftest=True)), 14)
        for symbol in ("fw_ram_selftest", "__wrap_board_init", "fw_init", "board_init"):
            with self.subTest(symbol=symbol), self.assertRaises(ValueError):
                lab.inspect_calls(asm.replace("<"+symbol+">", "<dummy>"), symbols, strong, 0, ram_selftest=True)
        with self.assertRaisesRegex(ValueError, "HAL_UART_Init"):
            lab.inspect_calls(asm, symbols, strong, 0)

    def test_placement_consumes_alignment_before_reserved_stack(self):
        start, stack, top = 0x20018000, 0x2001c000, 0x20020000
        check = lambda end, used: command.dtcm_margin(start, end, (end, 0x4200), stack, top, used)
        self.assertEqual(check(start+0xf60, 0xf54+0x4200), (11936, 12))
        self.assertEqual(check(start+0x1160, 0x115c+0x4200), (11424, 4))
        self.assertEqual(check(stack-512, 32768), (0, 0))
        for end, size in ((start+32, 0x4240), (stack-511, 32768), (start-1, 0x4200)):
            with self.subTest(end=end), self.assertRaises(ValueError):
                check(end, size)

    def test_reject_incomplete_install(self):
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)/"bad.zip"
            data.write_bytes(bytes(250))
            with self.assertRaisesRegex(ValueError, "archive"):
                lab.install(data, Path(root)/"install")
            self.assertFalse((Path(root)/"install").exists())

    def test_never_build_an_arbitrary_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            generated = root/lab.NAME
            generated.mkdir()
            (root/(lab.NAME+".ioc")).write_bytes(lab.input_config(0))
            (generated/"CMakeLists.txt").write_text("message(FATAL_ERROR unexpected)")
            sentinel = root.parent/(root.name+"-missing")
            with self.assertRaisesRegex(ValueError, "pinned generated"):
                command.build(root, root, sentinel, 0)
            self.assertFalse(sentinel.exists())
            with self.assertRaisesRegex(ValueError, "different lab input"):
                command.build(root, root, sentinel, 2)
            with self.assertRaisesRegex(ValueError, "new output"):
                command.build(root, root, generated/"build", 0)
            (generated/"alias").symlink_to(generated/"CMakeLists.txt")
            with self.assertRaisesRegex(ValueError, "symlink"):
                command.signature(generated, vendor=True)
        with self.assertRaisesRegex(ValueError, "one marker"):
            command.substitute("xx", "x", "a")
        with self.assertRaisesRegex(ValueError, "one marker"):
            command.linker("unrecognized linker script")

    def test_octal_profile_has_separate_pins_and_polling(self):
        base = lab.input_config(0, octal=True)
        self.assertNotEqual(base, lab.input_config(0))
        for rx in (0, 2):
            self.assertEqual(octal.check_parameters(lab.input_config(rx, octal=True), rx,
                                                    seed=True)["dma"]["rx"]["stream"], rx)
        for old, new in ((b"NVIC.ForceEnableDMAVector=false", b"NVIC.ForceEnableDMAVector=true"),
                         (b"NVIC.MDMA_IRQn=false", b"NVIC.MDMA_IRQn=true"),
                         (b"NVIC.OCTOSPI1_IRQn=false", b"NVIC.OCTOSPI1_IRQn=true"),
                         (b"MDMA_DATAALIGN_RIGHT", b"MDMA_DATAALIGN_PACKENABLE"),
                         (b"OCTOSPI1.ClockPrescaler=4", b"OCTOSPI1.ClockPrescaler=1"),
                         (b"OCTOSPIM_P1_IO0", b"OCTOSPIM_P1_IO7"),
                         (b"MDMA_Channel0.Request0=OCTOSPI1_FIFO_TH", b"MDMA_Channel0.Request0=OCTOSPI1_TC")):
            self.assertEqual(base.count(old), 1)
            with self.subTest(field=old), self.assertRaises(ValueError):
                octal.check_parameters(base.replace(old, new), 0, seed=True)
        pads = [dict(pin=p, signal="OCTOSPIM_P1_"+s, blocked_by=None, package_pin=i)
                for i, (p, s) in enumerate(octal.PINS.items(), 1)]
        self.assertEqual(len(octal.select(pads)), 10)
        with self.assertRaises(ValueError):
            octal.select(pads[:-1])
        pads[0]["blocked_by"] = "board"
        with self.assertRaises(ValueError):
            octal.select(pads)
        with self.assertRaisesRegex(ValueError, "unknown CubeMX"):
            octal.log_summary("(OptionalMessage_ERROR) unrecognized field\nproject generate\nworking\nOK\nexit\nBye bye\n")

    def test_process_boundary(self):
        cmd = lab.command(Path("/opt/st"), Path("/opt/fw"), Path("/run/lab"), Path("/run/lab/home"))
        self.assertIn("--unshare-all", cmd)
        self.assertIn("--clearenv", cmd)
        self.assertEqual(cmd.count("--bind"), 1)
        self.assertEqual(cmd[cmd.index("--bind")+1], Path("/run/lab"))
        self.assertIn("--dev", cmd)
        self.assertNotIn("/dev/ttyUSB0", cmd)


if __name__ == "__main__":
    unittest.main()
