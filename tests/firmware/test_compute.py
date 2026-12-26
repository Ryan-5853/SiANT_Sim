"""Independent wire, memory and numeric oracles. No generated vectors, simulator or devices."""
import math
import struct
import subprocess
import sys
import unittest
import zlib

DRIVER = sys.argv.pop(1) if __name__ == '__main__' else None
X, Y, D, S = 0x01000000, 0x01020000, 0x01028000, 0x02000000


def instruction(op, *args, fmt=0, flags=0):
    return struct.pack("<4B7I", op, fmt, flags, 0, *args, *([0] * (7 - len(args))))


def frame(endpoint, epoch, seq, records, kind=1):
    data = struct.pack("<2s4BHII", b"SA", 0, 1, kind, endpoint, len(records), epoch, seq) + b"".join(records)
    return data + struct.pack("<I", zlib.crc32(data))


def floats(*values):
    return struct.pack("<" + "f" * len(values), *values)


def bits(v):
    return int.from_bytes(floats(v), "little")


class Compute(unittest.TestCase):
    def setUp(self):
        self.driver = subprocess.Popen([DRIVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       text=True, bufsize=1)
        self.addCleanup(self.stop)
        self.epoch = 0
        self.reset()

    def stop(self):
        self.driver.stdin.close()
        try:
            self.assertEqual(self.driver.wait(timeout=5), 0)
        finally:
            self.driver.stdout.close()

    def reset(self):
        self.epoch += 1
        self.seq = {0: 0, 128: 0}
        self.generations = [0, 0]
        for ep in self.seq:
            self.issue(instruction(2), ep=ep)

    def line(self, text):
        self.driver.stdin.write(text + "\n")
        line = self.driver.stdout.readline()
        self.assertTrue(line, "driver stopped")
        return line.rstrip()

    def issue(self, *records, ep=0, error=0, index=0, detail=0, completed=0, replay=False,
              report=(0, 0, 0, 0, 0), probe=False):
        seq = 0 if probe else self.seq[ep]
        epoch = 0 if probe else self.epoch
        raw = frame(ep, epoch, seq, records)
        body = struct.pack("<HH7I", error, index if error else 0xffff,
                           completed if error else len(records), detail, *report)
        expected = frame(ep, epoch, seq, [body], 0xff if error else 0x81).hex()
        self.assertEqual(self.line(raw.hex()), expected)
        if replay:
            self.assertEqual(self.line(raw.hex()), expected)
        if not probe:
            self.seq[ep] += 1

    def prefetch(self, payload, slot=0, at=0):
        self.assertEqual(self.line(f"W {at} {payload.hex()}"), "ok")
        self.generations[slot] += 1
        self.issue(instruction(0x80, slot, self.generations[slot], at, 0, len(payload)), ep=128)

    def load(self, address, payload):
        self.prefetch(payload)
        self.issue(instruction(0x10, address, 0, self.generations[0], len(payload)))

    def local(self, address, size):
        return self.line(f"L {address} {size}")

    def values(self, address, *expected):
        encoded = bytes.fromhex(self.local(address, 4 * len(expected)))
        for n, (v,) in enumerate(struct.iter_unpack("<f", encoded)):
            self.assertTrue(math.isclose(v, expected[n], rel_tol=3e-6, abs_tol=1e-6), (v, expected[n]))

    def test_isa_7_2_gemv_visibility_replay_and_accounting(self):
        self.prefetch(floats(1, 2, 3, -1, 0, 4), 0, 0x1000)
        self.prefetch(floats(2, -1, 3), 1, 0x1100)
        self.issue(instruction(0x14, X, 0, 1, 24, 1), instruction(0x10, Y, 1, 1, 12),
                   instruction(4, 1), instruction(0x21, D, X, Y, 2, 3, fmt=1), replay=True)
        self.assertEqual(self.local(D, 8), "0000104100002041")
        self.issue(instruction(0x81, 0, 1, 8), ep=128, error=11)
        self.issue(instruction(0x81, 0, 2, 8), ep=128)
        self.issue(instruction(0x15, D, 0, 2, 8, 2), instruction(4, 2), replay=True)
        self.assertEqual(self.line("R 4608 8"), "!")
        self.issue(instruction(0x82, 0, 2, 0x1200, 0, 8), ep=128, replay=True)
        self.assertEqual(self.line("R 4608 8"), "0000104100002041")
        self.assertEqual(self.line("STATS"), "36 8 36 8")

    def test_async_locks_full_line_and_atomic_preflight(self):
        self.prefetch(b"\x11\x22\x33")
        load = instruction(0x14, X, 0, 1, 3, 8)
        wait = instruction(4, 8)
        self.issue(load, instruction(0x13, X + 31, 1, 1), wait, error=10, index=1, detail=X + 31)
        self.issue(load, error=12, detail=8)
        self.issue(load, instruction(5, 8), error=12, detail=8, index=1)
        self.issue(load, wait, load, wait, error=11, index=2)
        self.issue(instruction(0x10, X + 1, 0, 1, 3), error=9, detail=32)
        self.issue(instruction(0x10, S, 0, 1, 3), error=8, detail=S)
        self.issue(instruction(0x10, X, 0, 1, 2), error=11)
        self.issue(instruction(0x10, X, 0, 2, 3), error=11)
        self.assertEqual(self.line("STATS"), "3 0 0 0")
        self.assertEqual(self.local(X, 1), "!")
        self.issue(instruction(0x13, X + 3, 29, 0x55), load, instruction(5, 1), instruction(4, 1),
                   instruction(0x13, X + 32, 1, 0x77), wait, instruction(0x12, S, X, 33))
        self.assertEqual(self.local(S, 33), "112233" + "55" * 29 + "77")
        self.assertEqual(self.local(X + 33, 1), "!")
        self.issue(*[instruction(5, n) for n in range(1, 9)], *[instruction(4, n) for n in range(8, 0, -1)])
        self.issue(instruction(4, 0), error=12)
        self.issue(instruction(5, 9), error=12, detail=9)

    def test_port_failure_and_recovery(self):
        self.prefetch(b"abc")
        self.assertEqual(self.line("FAULT"), "ok")
        self.issue(instruction(0), instruction(0x14, X, 0, 1, 3, 2), instruction(0), instruction(4, 2),
                   error=14, index=1, completed=1, detail=3, replay=True)
        self.assertEqual(self.local(X, 3), "!")
        self.issue(instruction(0x83, 0, 1), ep=128, error=11)
        self.issue(instruction(0), error=4, index=65535, detail=4)
        self.issue(instruction(3), probe=True, report=(4, 1, 3, 262144, 98304))
        self.reset()
        self.assertEqual(self.line("R 0 3"), "!")
        self.load(X, b"xyz")
        self.assertEqual(self.local(X, 3), "78797a")

    def test_ddr_and_window_limits(self):
        self.issue(instruction(3), ep=128, report=(1, 1, 2, 2, 65536))
        self.issue(instruction(0x80, 1, 1, 17, 0, 1), ep=128, error=10, detail=17)
        self.issue(instruction(0x80, 1, 1, 17, 1, 1), ep=128, error=8, detail=17)
        self.issue(instruction(0x81, 1, 1, 65537), ep=128, error=11, detail=1)
        self.issue(instruction(0x81, 1, 1, 0), ep=128, error=7, detail=2)
        payload = bytes(range(256)) * 256
        self.prefetch(payload, at=(1 << 20) - len(payload))
        self.issue(instruction(0x10, X + 196608, 0, 1, 65536))
        self.assertEqual(self.local(X + 196608, 65536), payload.hex())
        self.issue(instruction(0x81, 0, 2, 65536), ep=128)
        self.issue(instruction(0x83, 0, 2), ep=128)
        self.issue(instruction(0x11, X + 196608, 0, 2, 65536), error=11)

    def test_dots_accumulate_and_gemm(self):
        self.load(X, floats(1, 2, 3, 4, 5, 6))
        self.load(Y, floats(1, -1, 1, 2, 0, 1))
        self.issue(instruction(0x20, D, X, Y, 3, fmt=1, flags=1), error=10, detail=D)
        self.issue(instruction(0x20, D, X, Y, 3, fmt=1), instruction(0x20, D, X, Y, 3, fmt=1, flags=1))
        self.values(D, 4)
        self.issue(instruction(0x22, D, X, Y, 2, 2, 3, fmt=1))
        self.values(D, 2, 5, 5, 14)
        self.issue(instruction(0x20, X, X, Y, 3, fmt=1), error=10, detail=X)

    def test_int8_dot_quantization_and_dequantization(self):
        self.load(X, floats(-127, 2.5, 3.5, -0.5, 0, 0, 0, 0))
        self.issue(instruction(0x2a, Y, X, S, 2, 4, fmt=2))
        self.assertEqual(self.local(Y, 8), "8102040000000000")
        self.values(S, 1, 1)
        self.issue(instruction(0x2b, D, Y, S, 2, 4, fmt=2))
        self.values(D, -127, 2, 4, 0, 0, 0, 0, 0)
        self.load(X, floats(1, -0.5, 4, -5, 500, -500, 2, -2))
        self.issue(instruction(0x2a, D, X, S, 2, 4, fmt=2, flags=2))
        self.assertEqual(self.local(D, 8), "010004fb7f8102fe")
        self.issue(instruction(0x22, X, Y, D, 2, 2, 4, fmt=2))
        self.assertEqual(struct.unpack("<4i", bytes.fromhex(self.local(X, 16))), (-111, 0, -16375, 0))
        self.issue(instruction(0x2b, X, X, S, 2, 2, S, fmt=3))
        self.values(X, -111, 0, -16375, 0)

    def test_vector_inplace_and_masked_prefix(self):
        self.load(X, floats(3, 4, 0, 1))
        self.load(Y, floats(1, 1, 2, 3))
        self.issue(instruction(0x23, D, X, Y, 4, fmt=1), instruction(0x24, D, D, Y, 4, fmt=1),
                   instruction(0x25, D, D, 4, bits(-0.5), fmt=1))
        self.values(D, -2, -2.5, -2, -6)
        self.issue(instruction(0x26, D, X, Y, 2, 2, bits(0.5), fmt=1))
        self.values(D, 3 / math.sqrt(13), 4 / math.sqrt(13), 0, 1)
        self.issue(instruction(0x28, X, X, 4, fmt=1))
        self.values(X, *(v / (1 + math.exp(-v)) for v in (3, 4, 0, 1)))
        self.issue(instruction(0x27, D, S, 1, 4, 0, fmt=1))
        self.values(D, 0, 0, 0, 0)
        self.issue(instruction(0x12, S, Y, 8), instruction(0x27, S, S, 1, 4, 2, fmt=1))
        self.values(S, 0.5, 0.5, 0, 0)

    def test_rope_i4_and_attention(self):
        self.load(X, floats(1, 2, 3, 4, 5))
        self.load(Y, floats(0, 1, 1, 0))
        self.issue(instruction(0x29, D, X, Y, 1, 5, 4, fmt=1))
        self.values(D, -3, 2, 1, 4, 5)
        self.issue(instruction(0x29, X, X, Y, 1, 5, 4, fmt=1, flags=4))
        self.values(X, -2, 1, 3, 4, 5)
        self.load(D, bytes.fromhex("f107a209"))
        self.issue(instruction(0x2e, S, D, 2, 3, fmt=4))
        self.assertEqual(self.local(S, 6), "01ff0702faf9")
        self.load(X, floats(0, 0))
        self.load(Y, floats(1, 2, 3, 4))
        step = lambda flags: instruction(0x2c, S, X, Y, Y, 1, 2, bits(1), fmt=1, flags=flags)
        end = instruction(0x2d, D, S, 2, fmt=1)
        self.issue(step(0), error=10, detail=S)
        self.issue(step(8))
        self.issue(step(8), error=10, detail=S)
        self.issue(instruction(0x13, X + 2, 1, 0), error=10, detail=X + 2)
        self.issue(instruction(0x2c, S, X, Y, Y, 1, 2, bits(2), fmt=1), error=10, detail=S)
        self.issue(instruction(0x2c, S, X, Y + 8, Y + 8, 1, 2, bits(1), fmt=1), end)
        self.values(D, 2, 3)
        self.issue(end, error=10, detail=S)
        self.issue(step(8), end)
        self.values(D, 1, 2)

    def test_numeric_errors_leave_no_valid_output(self):
        for payload, op, detail in (
            (floats(2, float("nan")), instruction(0x25, X, X, 2, bits(1), fmt=1), 1),
            (b"\x01\x80", instruction(0x20, D, X, X, 2, fmt=2), 1),
            (bytes.fromhex("8100"), instruction(0x2e, D, X, 1, 3, fmt=4), 1),
            (bytes.fromhex("1121"), instruction(0x2e, D, X, 1, 3, fmt=4), 2),
            (struct.pack("<i", 2147483647), instruction(0x23, D, X, X, 1, fmt=3), 0),
        ):
            self.reset()
            self.load(X, payload)
            self.issue(instruction(0x13, D, 8, 0), op, error=13, detail=detail, index=1, completed=1, replay=True)
            output = struct.unpack_from("<I", op, 4)[0]
            self.assertEqual(self.local(output, 1), "!")
            self.issue(instruction(0), error=4, index=65535, detail=4)

    def test_malformed_records_never_commit_earlier_writes(self):
        for op, error, detail in (
            (instruction(0x2f), 5, 0x2f), (instruction(0x21, D, X, Y, 1, 1), 6, 1),
            (instruction(0x22, D, X, Y, 1, 1, 1, fmt=1, flags=2), 6, 2),
            (instruction(0x25, D, X, 1, bits(float("inf")), fmt=1), 7, 3),
            (instruction(0x26, D, X, Y, 1, 1, bits(-1), fmt=1), 7, 5),
            (instruction(0x2b, D, X, S, 1, 1, 1, fmt=2), 6, 24),
            (instruction(0x22, D, X, Y, 0xffffffff, 2, 1, fmt=1), 8, 0xfffffff8),
            (instruction(0x20, D + 1, X, Y, 4, fmt=2), 9, 4),
            (instruction(0x29, D, X, Y, 1, 5, 3, fmt=1), 7, 5),
            (instruction(0x27, D, X, 1, 1, 2, fmt=1), 7, 4),
            (instruction(0x2c, S, X, X, Y, 1, 2, bits(float("nan")), fmt=1), 7, 6),
        ):
            self.issue(instruction(0x13, S, 32, 0x55), op, error=error, index=1, detail=detail)
            self.assertEqual(self.local(S, 1), "!")


if __name__ == "__main__":
    unittest.main()
