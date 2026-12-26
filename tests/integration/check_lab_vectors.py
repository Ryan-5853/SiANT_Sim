"""Exercise the isolated CubeMX lab contracts without launching a vendor tool."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/boards"))
import cubemx_lab as lab


class Laboratory(unittest.TestCase):
    def test_only_receive_stream_moves(self):
        base = lab.input_config(0)
        moved = lab.input_config(2)
        self.assertEqual(base.count(b"DMA1_Stream0"), 2)
        self.assertEqual(base.replace(b"DMA1_Stream0", b"DMA1_Stream2"), moved)
        self.assertIn(b"DMA1_Stream1", moved)
        for stream in (-1, 1, 3, 8, True, 2.0):
            with self.assertRaises(ValueError):
                lab.input_config(stream)

    def test_active_and_unused_handlers(self):
        symbols = dict(Reset_Handler=0x08000100, DMA1_Stream0_IRQHandler=0x08000110,
                       DMA1_Stream1_IRQHandler=0x08000120, DMA1_Stream2_IRQHandler=0x08000130,
                       USART3_IRQHandler=0x08000140, Default_Handler=0x08000150)
        data = bytearray(512)
        struct.pack_into("<2I", data, 0, 0x20020000, 0x08000101)
        struct.pack_into("<3I", data, 4*27, 0x08000111, 0x08000121, 0x08000151)
        struct.pack_into("<I", data, 4*55, 0x08000141)
        vectors = lab.inspect_vectors(data, symbols, 0)
        self.assertEqual(vectors["IRQ_13"], "Default_Handler")
        with self.assertRaisesRegex(ValueError, "IRQ"):
            lab.inspect_vectors(data, symbols, 2)
        for i in [0, 1, 27, 28, 29, 55]:
            damaged = data.copy()
            damaged[4*i] ^= 1
            with self.subTest(index=i), self.assertRaises(ValueError):
                lab.inspect_vectors(damaged, symbols, 0)
        with self.assertRaisesRegex(ValueError, "length"):
            lab.inspect_vectors(data[:220], symbols, 0)

    def test_reject_incomplete_install(self):
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)/"bad.zip"
            data.write_bytes(bytes(250))
            with self.assertRaisesRegex(ValueError, "archive"):
                lab.install(data, Path(root)/"install")
            self.assertFalse((Path(root)/"install").exists())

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
