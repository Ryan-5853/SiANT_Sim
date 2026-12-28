"""Exercise the timing ledger independently, without a model image or board."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_wave_gap as gap


class CriticalPath(unittest.TestCase):
    def setUp(self):
        # One 104-byte exchange at 3 Mbaud, two independently rounded UART legs.
        self.row = [961468, 346668, 614700, 0, 1, 346668, 100, 0, 100, 0, 0, 0, 0]
        self.ref = dict(host_read_ns=614700, mcu_frames=1, position=0, uart_bytes=104,
                        uart_busy_ns=346668, ddr_busy_ns=614700, start_ns=1000, end_ns=962468)

    def test_residual_only_on_critical_completions(self):
        gap.check_step(self.row, self.ref, 3000000, 0, 1)
        self.ref["mcu_frames"] = 2
        self.row[0] += 300000
        gap.check_step(self.row, self.ref, 3000000, 300000, 1)
        for index, change in [(0, -300000), (0, 300000), (1, 300000), (2, 99), (3, -1), (4, 1),
                              (5, 2), (6, 1), (7, 99), (8, -5), (9, 1), (10, 1), (11, 1), (12, 1)]:
            bad = self.row.copy()
            bad[index] += change
            with self.subTest(index=index), self.assertRaises(ValueError):
                gap.check_step(bad, self.ref, 3000000, 300000, 1)

    def test_slow_baud_is_a_control(self):
        step = self.row.copy()
        step[0] += 433334 - step[1]
        step[1] = step[5] = 433334
        gap.check_step(step, self.ref, 2400000, 0, 1)
        step[0] += 5000
        with self.assertRaisesRegex(ValueError, "mixed controls"):
            gap.check_step(step, self.ref, 2400000, 5000, 1)
        for busy in (433333, 433336):
            with self.subTest(busy=busy), self.assertRaisesRegex(ValueError, "rounding"):
                gap.check_step([*self.row[:1], busy, *self.row[2:]], self.ref, 2400000, 0, 1)

    def test_page_transitions_change_the_frame_count(self):
        for pos, count in ((127, 1), (128, 31), (255, 31), (256, 61),
                           (383, 61), (384, 91), (510, 91), (511, 91)):
            ref = dict(self.ref, position=pos, mcu_frames=count+1)
            row = self.row.copy()
            row[4] = count
            gap.check_step(row, ref, 3000000, 0, 1)
            row[4] += 1
            with self.subTest(pos=pos), self.assertRaisesRegex(ValueError, "boundary"):
                gap.check_step(row, ref, 3000000, 0, 1)

    def test_strict_types_and_complete_vector(self):
        for invalid in [self.row[:-1], self.row+[0], [*self.row[:-1], False], [*self.row[:-1], 0.0]]:
            with self.assertRaisesRegex(ValueError, "vector"):
                gap.check_step(invalid, self.ref, 3000000, 0, 1)


class Reports(unittest.TestCase):
    def test_prefix_paired_by_baud_and_gap(self):
        def trial(baud, wait, n):
            return dict(baud=baud, gap_ns=wait, base=dict(values=list(range(n))),
                        wave=dict(values=list(range(1, n+1))))
        short = [trial(b, g, 16) for b, g in gap.trials("w8a8", 52000000, 16)]
        long = [trial(b, g, 512) for b, g in gap.trials("w8a8", 52000000, 512)]
        gap.check_prefix(short, long)
        with self.assertRaises(ValueError):
            gap.check_prefix(short + [short[0]], long)
        with self.assertRaises(ValueError):
            gap.check_prefix(short[:1]+short[2:], long)
        for key in gap.SIDES:
            bad = deepcopy(long)
            bad[-1][key]["values"][15] += 1
            with self.assertRaises(ValueError):
                gap.check_prefix(short, bad)

    def test_first_token_includes_all_five_prompt_positions(self):
        stat = dict(ttft_ns=[50, 45], steady_ns=[110, 121], saved_range_ns=[-1, 1],
                    faster=5, slower=11, tied=0, blocks=[
                        dict(begin=0, end=5, base_ns=50, wave_ns=45, saved_ns=5, min_saved_ns=1, max_saved_ns=1),
                        dict(begin=5, end=16, base_ns=110, wave_ns=121, saved_ns=-11,
                             min_saved_ns=-1, max_saved_ns=-1)])
        obj = dict(summary=stat, base=dict(values=[[10]]*16), wave=dict(values=[[9]]*5 + [[11]]*11))
        self.assertEqual(gap.check_totals(obj, 16), (5, 11))
        for key, value in [("ttft_ns", [40, 36]), ("faster", 16), ("steady_ns", [160, 166]),
                           ("blocks", stat["blocks"][:-1]), ("saved_range_ns", [1, 1])]:
            with self.subTest(field=key), self.assertRaises(ValueError):
                gap.check_totals(dict(obj, summary=dict(stat, **{key: value})), 16)

    def test_file_identity_and_exact_bytes(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/"report.json"
            path.write_bytes(b"{}\n")
            pin = gap.digest(path.read_bytes())
            self.assertEqual(gap.load(path, pin), {})
            path.write_bytes(b"{} ")
            self.assertEqual(json.loads(path.read_bytes()), {})
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                gap.load(path, pin)


if __name__ == "__main__":
    unittest.main()
