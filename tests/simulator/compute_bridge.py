"""Exercise a DDR -> MCU -> DDR transfer through the firmware comparison fixture."""
import struct
import subprocess
import sys
import unittest
import zlib


def encode(endpoint, seq, *records, epoch=1):
    raw = struct.pack("<4sBBHII", b"SA\0\1", 1, endpoint, len(records), epoch, seq)
    for op, *args in records:
        raw += struct.pack("<B3x7I", op, *args, *([0] * (7 - len(args))))
    return (raw + struct.pack("<I", zlib.crc32(raw))).hex()


class Bridge(unittest.TestCase):
    def test_bridge(self):
        axi = 0x01000000
        commands = [
            "W 0 1", "L 1 1", "R 0 -1", "W 1048576 aa", "0123",
            encode(0, 0, [2]), encode(128, 0, [2]), "W 0 00fa1234", "R 0 4",
            encode(128, 1, [128, 0, 1, 0, 0, 4]),
            encode(0, 1, [20, axi, 0, 1, 4, 1], [4, 1]), f"L {axi} 4",
            encode(128, 2, [129, 1, 1, 4]),
            encode(0, 2, [17, axi, 1, 1, 4]), "R 4 4",
            encode(128, 3, [130, 1, 1, 4, 0, 4]), "R 4 4",
            encode(128, 0, [2], epoch=2), "R 4 4",
        ]
        run = subprocess.run([sys.argv[1]], text=True, input="\n".join(commands) + "\n",
                             check=True, capture_output=True, timeout=15)
        lines = run.stdout.splitlines()
        self.assertEqual(lines[:5], ["!", "!", "!", "!", "-"])
        self.assertEqual(lines[7:9], ["ok", "00fa1234"])
        self.assertEqual([lines[i] for i in [11, 14, 16, 18]], ["00fa1234", "!", "00fa1234", "!"])
        for index in (5, 6, 9, 10, 12, 13, 15, 17):
            reply = bytes.fromhex(lines[index])
            self.assertEqual(reply[4], 0x81)
            self.assertEqual(reply[5:6], bytes.fromhex(commands[index])[5:6])
            self.assertEqual(zlib.crc32(reply[:-4]), int.from_bytes(reply[-4:], "little"))


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1])
