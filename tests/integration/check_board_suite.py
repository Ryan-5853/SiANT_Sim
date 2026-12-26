"""Reject wrong H723 linker layouts, misleading map sections and substituted artifact paths."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools/boards"))
import board_suite as board
from config import Invalid


class ArchivedBuild(unittest.TestCase):
    def setUp(self):
        self.layout = (("FLASH", 0x08000000, 0x80000), ("RAM_D1", 0x24000000, 0x50000),
                       ("RAM_D2", 0x30000000, 0x8000), ("RAM_D3", 0x38000000, 0x4000),
                       ("ITCMRAM", 0, 0x10000), ("DTCMRAM", 0x20018000, 0x8000),
                       ("SIANT_DTCM", 0x20000000, 0x18000))
        self.sections = {".isr_vector": (0x08000000, 716), ".text": (0x080002cc, 4096),
                         ".data": (0x20018000, 16), ".bss": (0x20018010, 200),
                         "._user_heap_stack": (0x200180e0, 16896),
                         ".dtcm_pool": (0x20000000, 98304), ".axi_pool": (0x24000000, 262144),
                         ".valid": (0x24040000, 45056), ".dma_rx": (0x30004000, 2048),
                         ".dma_tx": (0x30004800, 64)}

    def files(self, sections=None):
        values = (sections or self.sections).items()
        regions = "\n".join(f"{key} 0x{base:x} 0x{count:x} rw" for key, base, count in self.layout)
        body = "\n".join(f"{key}\n 0x{address:x} 0x{size:x}" for key, (address, size) in values)
        dump = "\n".join(f" {n} {key} {size:x} {address:x} 0"
                         for n, (key, (address, size)) in enumerate(values))
        return f"Memory Configuration\n{regions}\nLinker script and memory map\n{body}\n".encode(), dump

    def test_regions_and_matching_headers(self):
        raw, dump = self.files()
        legal = board.linkage(raw, dump, True)
        self.assertEqual(legal["memory"]["FLASH"]["bytes"], 512 << 10)
        self.assertEqual(legal["sections"][".dma_rx"]["address"], 0x30004000)
        for corrupt in (raw.replace(b"0x80000 rw", b"0x100000 rw"), raw.replace(b".bss", b".lost"),
                        raw+b".dma_tx 0x30004800 0x40\n", raw.replace(b"0x80002cc", b"0x8000340"),
                        raw.replace(b"Memory Configuration", b"Memory")):
            with self.assertRaises(ValueError):
                board.linkage(corrupt, dump, True)
        with self.assertRaises(ValueError):
            board.linkage(raw, dump, False)
        with self.assertRaises(ValueError):
            board.linkage(raw, dump.replace("30004800", "30004020"), True)
        for key, alt in ((".data", (0x20000000, 16)), (".bss", (0x20018008, 200)),
                         (".text", (0x08080000, 4)), (".dma_tx", (0x30004820, 64)),
                         ("._user_heap_stack", (0x2001e000, 16896)), (".isr_vector", (0x08000040, 64))):
            with self.subTest(key=key), self.assertRaises(ValueError):
                board.linkage(*self.files(dict(self.sections, **{key: alt})), True)

    def test_main_success_is_distinct_from_error_handler(self):
        text = (" 8000010: f7ff fee0 bl 8003456 <HAL_UARTEx_DisableFifoMode>\n"
                " 8000014: b108 cbz r0, 800001a <main+0xe0>\n")
        raw = bytes(20)+bytes.fromhex("08 b1 72 b6 fe e7 fe e7")
        self.assertEqual(board.clocks.idle_loop(text, raw), 0x0800001a)
        for edited, image in ((text*2, raw), (text.replace("800001a", "8000018"), raw),
                              (text.replace("cbz", "cbnz"), raw), (text, raw[:-1]),
                              (text, raw.replace(b"\x72\xb6", b"\x00\xbf"))):
            with self.assertRaises(ValueError):
                board.clocks.idle_loop(edited, image)

    def test_original_build_directory(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base/"source"
            source.mkdir()
            (source/"a").write_bytes(b"fixture")
            self.assertEqual(board.load(base, "source/a"), b"fixture")
            (base/"alias").symlink_to(source, target_is_directory=True)
            with self.assertRaises(ValueError):
                board.load(base, "alias/a")
            (base/"file").symlink_to(source/"a")
            with self.assertRaises(Invalid):
                board.load(base, "file")
            with self.assertRaises(Invalid):
                board.load(base, "source/a", 5)
            with self.assertRaises(ValueError):
                board.load(source, "../source/a")
            with self.assertRaises(ValueError):
                board.load(base, source/"a")
            with self.assertRaisesRegex(ValueError, "new directory"):
                board.create(base, source, None)
            self.assertEqual((source/"a").read_bytes(), b"fixture")


if __name__ == "__main__":
    unittest.main()
