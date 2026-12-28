"""Exercise the public CLI from a different working directory, without a shell."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SIM = Path(sys.argv.pop(1))
EXPERIMENT = Path(sys.argv.pop(1))
REQUEST = ("53410001010001000100000001000000"
           "130000000000000120000000a5000000"
           "00000000000000000000000000000000c3f1e49f")
REPLY = ("53410001810001000100000001000000"
         "0000ffff010000000000000000000000"
         "00000000000000000000000000000000554b9f27")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Cli(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="siant tests ", dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name)
        self.config = self.cwd / "config space"
        self.config.mkdir()
        self.ex = self.config / "experiment file.json"
        self.hw = self.config / "hardware file.json"
        self.number = 0
        self.ex_data = load(EXPERIMENT)
        self.hw_data = load(EXPERIMENT.parent / self.ex_data["hardware"])
        self.ex_data["hardware"] = self.hw.name
        self.hw.write_text(json.dumps(self.hw_data), encoding="utf-8")

    def invoke(self, source, output, code=0):
        result = subprocess.run(
            [SIM, "--experiment", os.path.relpath(source, self.cwd),
             "--output", os.path.relpath(output, self.cwd)],
            cwd=self.cwd, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def run_case(self, source=None, code=0, **kwargs):
        self.number += 1
        output = self.cwd / f"run {self.number}"
        if not source:
            self.ex.write_text(json.dumps(dict(self.ex_data, **kwargs)), encoding="utf-8")
            source = self.ex
        self.invoke(source, output, code)
        manifest = load(output / "manifest.json")
        self.assertEqual(manifest["source"]["measured_hardware"], False)
        self.assertTrue(manifest["build"]["compiler"])
        events_path = output / "events.jsonl"
        events = None
        if events_path.exists():
            events = [json.loads(line) for line in events_path.read_text().splitlines()]
        return load(output / "result.json"), events

    def fill(self):
        ref, events = self.run_case(EXPERIMENT)
        expected = {
            "id": "p1-fill", "status": "OK", "mode": "full", "stage": "workload",
            "epoch": 1, "seq": 1, "next_seq": 2, "request_frames": 1, "response_frames": 1,
            "request_bytes": 52, "response_bytes": 52, "command_bytes": 104,
            "instructions": 1, "request_hex": REQUEST, "response_hex": REPLY,
            "output_hex": "a5" * 32, "valid_bytes": 32, "numeric_checked": True,
            "numeric_valid": True, "sim_time_ns": 346830, "reply_ns": 346830,
            "data_read_bytes": 0, "data_write_bytes": 0,
            "ddr_read_bytes": 0, "ddr_write_bytes": 0,
        }
        self.assertEqual({key: ref[key] for key in expected}, expected)
        self.assertGreaterEqual(ref["wall_time_ns"], 0)
        self.assertEqual([(e["type"], e["time_ns"], e["valid_bytes"]) for e in events], [
            ("request_start", 0, 0), ("request_end", 173334, 0),
            ("instruction_start", 173334, 0), ("instruction_end", 173496, 32),
            ("response_start", 173496, 32), ("response_end", 346830, 32)])
        self.assertEqual(events[2]["cycles"], 84)
        self.assertEqual(events[2]["end_ns"] - events[2]["start_ns"], 162)

        # Independently vary both CPU and UART and use a different hardware id.
        self.hw_data["id"] = "custom board"
        self.hw_data["command"]["baud"] = 1500000
        self.hw_data["mcu"]["clock_hz"] = 260000000
        self.hw_data["cost"]["dispatch_cycles"] = 61
        self.hw.write_text(json.dumps(self.hw_data))
        varied, _ = self.run_case()
        line = (520 * 10**9 + 1499999) // 1500000
        cpu = ((61 + 32) * 10**9 + 259999999) // 260000000
        self.assertEqual(varied["sim_time_ns"], 2 * line + cpu)
        self.assertEqual(varied["output_hex"], ref["output_hex"])

        help_text = subprocess.check_output([SIM, "--help"], cwd=self.cwd, text=True)
        self.assertIn("--experiment", help_text)
        saved = (self.cwd / "run 1" / "result.json").read_bytes()
        self.invoke(EXPERIMENT, self.cwd / "run 1", 2)
        self.assertEqual(saved, (self.cwd / "run 1" / "result.json").read_bytes())

    def replay(self):
        baseline, events = self.run_case()
        baseline.pop("wall_time_ns")
        for trace in (True, False):
            result, observed = self.run_case(trace=trace)
            result.pop("wall_time_ns")
            self.assertEqual(result, baseline)
            self.assertEqual(observed, events if trace else None)
        functional, _ = self.run_case(mode="functional")
        self.assertTrue(functional["numeric_checked"])
        self.assertEqual(functional["output_hex"], baseline["output_hex"])
        timing, timed_events = self.run_case(mode="timing")
        self.assertFalse(timing["numeric_checked"])
        self.assertIsNone(timing["numeric_valid"])
        self.assertIsNone(timing["output_hex"])
        self.assertEqual(timed_events, events)
        for key in ("sim_time_ns", "request_hex", "response_hex", "request_bytes",
                    "response_bytes", "valid_bytes", "instructions"):
            self.assertEqual(timing[key], baseline[key])
        repeat, both = self.run_case(repetitions=2)
        self.assertEqual(len(repeat["repetitions"]), 2)
        self.assertEqual(len(both), 2 * len(events))
        for index, sample in enumerate(repeat["repetitions"], 1):
            sample.pop("wall_time_ns")
            self.assertEqual(sample, dict(baseline, repetition=index))
        timeout, failed_events = self.run_case(code=3, timeout_ns=1, max_retries=0)
        self.assertEqual(timeout["status"], "TIMEOUT")
        self.assertIsNone(timeout["response_hex"])
        self.assertIsNone(timeout["output_hex"])
        self.assertEqual(failed_events[-1]["type"], "timeout")
        first, _ = failed_events
        self.assertTrue(first["incomplete"])
        self.assertEqual((first["end_ns"], first["scheduled_end_ns"]), (1, 173334))
        invalid = (
            ("mode", "Full"), ("seed", True), ("seed", -1), ("timeout_ns", 0),
            ("trace", 1), ("max_retries", 0.0), ("schema_version", 0.1),
            ("workload", "not-a-model"), ("unknown", 1), ("repetitions", 0),
        )
        for key, value in invalid:
            with self.subTest(field=key, value=value):
                failure, _ = self.run_case(code=2, **{key: value})
                self.assertIn(key, failure["error"])
                self.assertNotIn("response_hex", failure)
        self.ex.write_text('{"id":"a","id":"b"}')
        failure, _ = self.run_case(self.ex, code=2)
        self.assertIn("duplicate key", failure["error"])
        for section, key, bad in (
            ("mcu", "axi_pool_bytes", 262145), ("mcu", "tcm_axi_shared", "01"),
            ("mcu", "clock_hz", 550000000), ("mcu", "dtcm_pool_bytes", 98305),
            ("command", "baud", 0), ("command", "max_records", 17),
            ("command", "event_slots", 9), ("cost", "dispatch_cycles", True),
            ("cost", "profile", "measured"),
        ):
            with self.subTest(field=key):
                hw = dict(self.hw_data)
                hw[section] = dict(hw[section], **{key: bad})
                self.hw.write_text(json.dumps(hw))
                failure, _ = self.run_case(code=2)
                self.assertIn(section, failure["error"])


if __name__ == "__main__":
    unittest.main()
