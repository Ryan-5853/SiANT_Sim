"""Independent wire and arithmetic controls. No model, H7 tools or driver required."""
from pathlib import Path
from struct import pack
import sys
import unittest
from zlib import crc32

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent/"firmware/port")]
import norm_host as runner
from norm19_audit import record, wire

N = 2304
W, X, G, Y, S = 0x01000000, 0x0101fc80, 0x01021480, 0x01022c80, 0x01034b80
RECIPE = (159396608, 98304, 159165440, ())


def example(n):
    """One embedding or ADD, then its consumer. Each frame includes a valid CRC."""
    ep, mcu, window = (2, 1, 2) if n == 0 else (41, 18, 13)
    source = Y if n else X
    op = record(0x123, Y, X, G, 576) if n else record(0x22b, X, W, S, 1, 576)
    a, g, out, _ = RECIPE
    frames = [
        wire(1, 0, mcu, op, record(17, source, 0, mcu, N)),
        wire(1, 128, ep, record(130, 0, mcu, a, 0, N)),
        wire(1, 128, ep+1, record(128, 4, window, g, 0, N)),
        wire(1, 128, ep+2, record(129, 0, mcu+1, N)),
        wire(1, 0, mcu+1, record(16, G, 4, window, N),
             record(0x126, Y, source, G, 1, 576, 0x3727c5ac), record(17, Y, 0, mcu+1, N)),
        wire(1, 128, ep+3, record(130, 0, mcu+1, out, 0, N)),
    ]
    return list(map(bytes.fromhex, frames))


class Residuals(unittest.TestCase):
    def test_rounding_and_sign(self):
        row = pack("<576f", *([0., -0., 1., -1.] * 144))
        got = runner.expected_row(row, [1.] * 576)
        # Half the values have magnitude one. The first two zeros retain
        # their signs. Check rounded output bits independent of epsilon code.
        self.assertEqual(got, pack("<4I", 0, 0x80000000, 0x3fb5047c, 0xbfb5047c) * 144)

    def test_nonfinite(self):
        for value in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ValueError):
                runner.expected_row(pack("<f", value)*576, [1.] * 576)
            with self.assertRaises(ValueError):
                runner.expected_row(pack("<f", 1.)*576, [value] * 576)

    def test_locked_layout(self):
        self.assertEqual((runner.W, runner.X, runner.G, runner.Y, runner.S), (W, X, G, Y, S))
        for n in (0, 1, 60):
            runner.check_chain(example(n), n, RECIPE)
            with self.assertRaises(ValueError):
                runner.check_chain(example(n)[1:], n, RECIPE)
            with self.assertRaises(ValueError):
                runner.check_chain(example(n), int(n == 0), RECIPE)

    def test_alias_generation_and_visibility(self):
        # Keep CRC valid. Change an endpoint, sequence, or single instruction
        # operand in each frame. The outer protocol parser handles bad CRC.
        for n in (0, 1, 60):
            for i, frame in enumerate(example(n)):
                for at in (5, *range(12, len(frame)-4, 4)):
                    damaged = bytearray(frame[:-4])
                    damaged[at] ^= 4
                    group = example(n)
                    group[i] = bytes(damaged)+pack("<I", crc32(damaged))
                    with self.subTest(ordinal=n, frame=i, byte=at):
                        with self.assertRaises(ValueError):
                            runner.check_chain(group, n, RECIPE)


if __name__ == "__main__":
    unittest.main()
