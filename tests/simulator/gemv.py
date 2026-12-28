"""P2 black-box contract. Frame checks use Python's independent LE/CRC codecs."""

import itertools
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

SIM = Path(sys.argv.pop(1))
EXPERIMENT = Path(sys.argv.pop(1))


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def expected(hw):
    def ns(amount, rate):
        return (amount * 10**9 + rate - 1) // rate

    def port(lane, count, flip=False):
        meta = hw[lane]
        return meta["setup_ns"] + ns(count, meta["bandwidth_Bps"]) + flip * meta["turnaround_ns"]

    def uart(size):
        command = hw["command"]
        return ns(size * command["bits_per_byte"], command["baud"])

    # Independent calculation from the dependency graph. Each max denotes
    # two overlapping activities; neither includes the other's wait.
    dispatch = hw["cost"]["dispatch_cycles"]
    cpu = hw["mcu"]["clock_hz"]
    issue = ns(dispatch, cpu)
    gemv = ns(dispatch + max(3 * 6, 24 + 12 + 8), cpu)
    first_control = port("control", 52) + port("control", 52, True)
    later_control = 2 * port("control", 52, True)
    compute = (uart(148) + issue + max(issue, port("data", 24)) + port("data", 12)
               + issue + gemv + uart(52))
    store = uart(84) + issue + max(issue, port("data", 8, True)) + uart(52)
    return list(itertools.accumulate((
        first_control + port("ddr", 24),
        later_control + port("ddr", 12),
        compute,
        later_control,
        store,
        later_control + port("ddr", 8, True),
    )))


class Gemv(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="测试 gemv ", dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name)
        self.ex = read(EXPERIMENT)
        self.hw = read(EXPERIMENT.parent / self.ex["hardware"])
        self.runs = 0

    def execute(self, expected_code=0, original=False, **changes):
        self.runs += 1
        work = self.cwd / str(self.runs)
        ex = EXPERIMENT
        if not original:
            ex = self.cwd / "custom.json"
            ex.write_text(json.dumps(dict(self.ex, hardware="hw.json", **changes)))
            (self.cwd / "hw.json").write_text(json.dumps(self.hw))
        proc = subprocess.run([SIM, "--experiment", ex, "--output", work],
                              cwd=self.cwd, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, expected_code, proc.stderr)
        out = read(work / "result.json")
        if expected_code == 2:
            self.assertNotIn("batches", out)
            return out
        events = work / "events.jsonl"
        trace = [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else None
        return out, trace, read(work / "plan.json")

    def test_six_batches(self):
        out, events, plan = self.execute(original=True)
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["sim_time_ns"], 1140673)
        self.assertEqual(out["output_hex"], "0000104100002041")
        self.assertEqual(out["output_f32"], [9, 10])
        self.assertTrue(out["numeric_checked"] and out["numeric_valid"])
        self.assertEqual(out["next_seq"], 3)
        self.assertEqual(out["control_next_seq"], 5)
        self.assertEqual(len(plan["allocations"]), 6)
        self.assertEqual(plan["hardware_id"], "lab-1")
        self.assertEqual(plan["batches"][-1]["writes"], ["DDR.D"])
        objects = {obj["id"]: obj for obj in plan["allocations"]}
        self.assertEqual(objects["DDR.W"]["initial_f32"], [1, 2, 3, -1, 0, 4])
        self.assertEqual(objects["DDR.X"]["initial_f32"], [2, -1, 3])
        self.assertNotIn("initial_f32", objects["DDR.D"])
        self.assertEqual([a["allocated_bytes"] for a in plan["allocations"]
                          if a["space"] == "AXI"], [32] * 3)
        actual = [b["end_ns"] for b in out["batches"]]
        self.assertEqual(actual, [3315, 6593, 678209, 681249, 1137308, 1140673])
        self.assertEqual(actual, expected(self.hw))
        for key, value in {"request_frames": 6, "response_frames": 6, "instructions": 10,
                           "macs": 6, "data_read_bytes": 36, "data_write_bytes": 8,
                           "ddr_read_bytes": 36, "ddr_write_bytes": 8, "mcu_request_bytes": 232,
                           "mcu_response_bytes": 104, "control_request_bytes": 208,
                           "control_response_bytes": 208}.items():
            self.assertEqual(out[key], value, key)
        routes = [(128, 1), (128, 2), (0, 1), (128, 3), (0, 2), (128, 4)]
        for i, (endpoint, seq) in enumerate(routes):
            planned = plan["batches"][i]
            batch = out["batches"][i]
            self.assertEqual(planned["predecessors"], [i] if i else [])
            records = planned["records"]
            for field, kind in (("request_hex", 1), ("response_hex", 129)):
                raw = bytes.fromhex(batch[field])
                count = len(records) if kind == 1 else 1
                self.assertEqual(len(raw), 20 + 32 * count)
                self.assertEqual(struct.unpack_from("<2sBBBBHII", raw),
                                 (b"SA", 0, 1, kind, endpoint, count, 1, seq))
                self.assertEqual(zlib.crc32(raw[:-4]), int.from_bytes(raw[-4:], "little"))
                if kind == 1:
                    for j, inst in enumerate(records):
                        self.assertEqual(struct.unpack_from("<4B7I", raw, 16 + 32 * j),
                                         (inst["op"], inst["fmt"], inst["flags"], 0, *inst["args"]))
                else:
                    self.assertEqual(raw[16:-4], struct.pack("<HHI24x", 0, 65535, len(records)))
        times = [event["time_ns"] for event in events]
        self.assertEqual(times, sorted(times))
        self.assertEqual(times[-1], out["sim_time_ns"])
        starts = [e for e in events if e["type"] == "transfer_start"]
        self.assertEqual([(e["resource"], e["bytes"], e["end_ns"] - e["start_ns"])
                          for e in starts],
                         [("ddr", 24, 275), ("ddr", 12, 238), ("data", 24, 2375),
                          ("data", 12, 2188), ("data", 8, 2625), ("ddr", 8, 325)])
        self.assertEqual(starts[3]["start_ns"], starts[2]["end_ns"])
        self.assertEqual(starts[3]["start_ns"] - starts[3]["ready_ns"], 2275)
        self.assertEqual(starts[4]["generation"], 2)
        self.assertEqual(starts[5]["generation"], 2)

    def test_modes_and_parameters(self):
        full, trace, plan = self.execute()
        timing, timed, replay_plan = self.execute(mode="timing")
        self.assertEqual(plan, replay_plan)
        self.assertEqual(timed, trace)
        self.assertEqual(timing["batches"], full["batches"])
        self.assertIsNone(timing["output_hex"])
        self.assertIsNone(timing["numeric_valid"])
        self.assertFalse(timing["numeric_checked"])
        functional, off, _ = self.execute(mode="functional", trace=False)
        self.assertIsNone(off)
        self.assertEqual(functional["output_hex"], full["output_hex"])
        self.hw["mcu"]["clock_hz"] = 300000000
        self.hw["command"]["baud"] = 900000
        self.hw["cost"]["dispatch_cycles"] = 85
        self.hw["control"].update(bandwidth_Bps=71000000, turnaround_ns=100)
        self.hw["data"].update(bandwidth_Bps=23000000, setup_ns=700, turnaround_ns=90)
        self.hw["ddr"].update(bandwidth_Bps=190000000, setup_ns=999, turnaround_ns=1000)
        for faster_dma in (False, True):
            if faster_dma:
                self.hw["data"].update(bandwidth_Bps=1000000000, setup_ns=1, turnaround_ns=0)
            tested, _, _ = self.execute()
            self.assertEqual([b["end_ns"] for b in tested["batches"]], expected(self.hw))
            self.assertEqual(tested["output_hex"], full["output_hex"])

    def test_capacity_and_timeout(self):
        for section, key, value in (
                ("mcu", "axi_pool_bytes", 0x28000 + 31), ("command", "max_records", 3),
                ("ddr", "capacity_bytes", 0x1207), ("ddr", "servers", 2),
                ("fabric", "window_count", 1), ("fabric", "window_bytes", 23),
                ("data", "channels_per_node", 2), ("control", "setup_ns", -1)):
            original = self.hw[section][key]
            self.hw[section][key] = value
            self.assertIn(key, self.execute(2)["error"])
            self.hw[section][key] = original
        out, events, _ = self.execute(3, max_retries=0, timeout_ns=500000)
        partial, = [e for e in events if e.get("incomplete")]
        self.assertEqual((partial["type"], partial["batch"], partial["end_ns"],
                          partial["scheduled_end_ns"]), ("response_start", 3, 506593, 678209))
        self.assertTrue(all(e["end_ns"] <= out["sim_time_ns"] for e in events))
        self.assertEqual(out["status"], "TIMEOUT")
        self.assertEqual(len(out["batches"]), 3)
        self.assertEqual(out["ddr_write_bytes"], 0)
        self.assertIsNone(out["batches"][-1]["response_hex"])
        self.assertIsNone(out["output_hex"])
        self.hw["data"]["setup_ns"] = (1 << 64) - 1
        self.assertIn("overflow", self.execute(2)["error"])


if __name__ == "__main__":
    unittest.main()
