#!/usr/bin/env python3
"""Small offline regression for ack_samples.py. No boards, models or packages."""
from binascii import crc32
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from random import Random
import struct
import subprocess
import sys
import tempfile
import unittest

from ack_samples import MOD, audit, device_span, encode, fixture, partition


def work(ep, seq, n=1, epoch=7, completed=None, opcode=0):
    """Build v0.1 request and ACK independently of the capture parser."""
    def wire(kind, count, body):
        data = struct.pack("<2sBBBBHII", b"SA", 0, 1, kind, ep, count, epoch, seq)+body
        return (data+struct.pack("<I", crc32(data))).hex()
    ack = struct.pack("<HHI6I", 0, 65535, n if completed is None else completed, *([0]*6))
    return dict(request_hex=wire(1, n, struct.pack("<B31x", opcode)*n),
                response_hex=wire(129, 1, ack))


class Audit(unittest.TestCase):
    def setUp(self):
        self.doc = fixture()
        self.rows = self.doc["rows"]
        self.a = self.rows[0]["wire"]["rx_ns"][1]
        self.b = self.rows[1]["wire"]["rx_ns"][1]

    def run_audit(self):
        return audit(encode(self.doc))

    def test_same_wire_gap_different_exposure(self):
        report = self.run_audit()
        self.assertFalse(report["fit_eligible"] or report["hardware_verified"])
        self.assertEqual([row["device_cycles"] for row in report["rows"]], [52]*4)
        u, v = [r["after_previous"] for r in report["rows"][2:]]
        for edge in u, v:
            self.assertEqual(edge["gap_ns"], 100_000)
            self.assertEqual(edge["publication_ns"], 60_000)
            self.assertEqual(edge["tagged_local_ns"], 60_000)
            self.assertEqual(sum(edge["partition_ns"].values()), 100_000)
        self.assertEqual(u["partition_ns"], {"ack.local": 60_000, "host_dispatch": 40_000})
        self.assertEqual(v["partition_ns"], {
            "ack.local+other+rearm+backpressure": 30_000,
            "ack.local+rearm+backpressure": 20_000,
            "ack.local+backpressure": 10_000,
            "backpressure+host_queue": 10_000, "host_dispatch": 20_000, "ready_idle": 10_000})
        self.assertEqual((u["local_only_ns"], v["local_only_ns"]), (60_000, 0))
        self.assertEqual(v["host_queue_busy_ns"], 10_000)
        self.assertEqual(v["host_queue_unattributed_ns"], 0)
        for item in [self.doc, *self.rows]:
            item.update(source="unverified_capture", role="holdout")
        held = self.run_audit()
        self.assertFalse(held["hardware_verified"] or held["fit_eligible"])
        self.assertNotEqual(held["capture_sha256"], report["capture_sha256"])

    def test_partial_activity_and_queue(self):
        a = self.a
        self.rows[0]["host"]["ack_activity"] = [
            ["local", a, a+5000], ["shared", a+5000, a+25_000],
            ["blocked", a+25_000, a+45_000], ["queue", a+55_000, a+60_000]]
        self.rows[1]["host"]["ack_activity"] = []
        self.rows[2]["host"]["dispatch_ns"] = [a+70_000, a+70_000, a+95_000]
        report = self.run_audit()
        u, v = [r["after_previous"] for r in report["rows"][2:]]
        self.assertEqual(u["partition_ns"]["admission_unknown"], 10_000)
        self.assertEqual(u["unknown_ack_ns"], 10_000)
        self.assertEqual(v["unknown_ack_ns"], 60_000)
        self.assertIsNone(u["local_only_bounds_ns"])
        self.assertIsNone(report["groups"][1]["local_only_ns"])
        self.assertEqual(v["host_queue_busy_ns"], 5000)
        self.assertEqual(v["host_queue_unattributed_ns"], 5000)

    def test_intermittent_backpressure(self):
        b = self.b
        self.doc["conditions"]["error_ns"] = 3
        self.rows[3]["host"]["backpressure_ns"] = [[b+50_000, b+53_000], [b+94_000, b+97_000]]
        v = self.run_audit()["rows"][3]["after_previous"]
        self.assertEqual(v["gap_bounds_ns"], [99_994, 100_006])
        self.assertEqual(v["local_only_ns"], 7000)
        self.assertEqual(v["local_only_bounds_ns"], [6979, 7021])
        self.assertEqual(v["first_eligible_ns"], b+90_000)
        self.assertEqual(v["stable_eligible_ns"], b+97_000)
        self.assertEqual(v["ready_idle_ns"], 7000)

    def test_zero_gap_and_missing_device_marker(self):
        a = self.a
        self.rows[0]["host"].update(verified_ns=a, published_ns=a, ack_activity=[])
        self.rows[2]["host"]["dispatch_ns"] = [a, a, a]
        self.rows[2]["device"] = None
        for k in ("tx_ns", "rx_ns"):
            self.rows[2]["wire"][k] = [t-100_000 for t in self.rows[2]["wire"][k]]
        row = self.run_audit()["rows"][2]
        self.assertIsNone(row["device_cycles"])
        self.assertEqual(row["after_previous"]["partition_ns"], {})
        self.assertEqual(row["after_previous"]["first_eligible_ns"], a)
        self.doc["conditions"]["error_ns"] = 1
        result = self.run_audit()
        self.assertIsNone(result["rows"][2]["after_previous"]["local_only_bounds_ns"])
        self.assertIsNone(result["groups"][0]["local_only_ns"])

    def test_maximum_count_and_different_nominal_baud(self):
        w, h = self.rows[3]["wire"], self.rows[3]["host"]
        w.update(work(1, 2, 16))
        w["tx_ns"][1] += 1_600_000
        w["rx_ns"] = [t+1_600_000 for t in w["rx_ns"]]
        h.update(verified_ns=w["rx_ns"][1], published_ns=w["rx_ns"][1], ack_activity=[])
        self.doc["conditions"]["baud"] = 2_400_000
        report = self.run_audit()
        self.assertEqual(report["groups"][1]["after_count"], 16)
        self.assertEqual(report["rows"][3]["tx_ns"], 1_773_334)
        self.assertEqual(report["rows"][3]["nominal_tx_ns"], 2_216_667)
        self.assertEqual(report["rows"][3]["after_previous"]["gap_ns"], 100_000)

    def test_repetitions_and_warmup(self):
        self.doc["conditions"]["discard_per_endpoint"] = 10
        self.doc["nodes"] = [dict(self.doc["nodes"][0], last_seq=111)]
        rows, tx = [], 10_000
        for seq in range(1, 112):
            row = deepcopy(self.rows[0])
            row["device"] = None
            ack = tx+346_768
            row["wire"].update(work(0, seq), tx_ns=[tx, tx+173_334], rx_ns=[tx+173_434, ack])
            row["host"].update(verified_ns=ack, published_ns=ack, ack_activity=[],
                               dispatch_ns=[tx, tx, tx])
            rows.append(row)
            tx = ack+90_000+seq+1
        self.doc["rows"] = rows
        result = self.run_audit()
        self.assertEqual((result["transitions"], result["discarded"]), (110, 10))
        self.assertEqual(result["groups"][0]["gap_ns"],
                         dict(samples=100, median_twice=180_123, p95=90_106))

    def test_wrap_guard(self):
        node = dict(counter="DWT", max_hz=10**9)
        dwt = dict(counter="DWT", start=1, stop=0)
        self.assertEqual(device_span(node, MOD-1, dwt, 0), MOD-1)
        self.assertEqual(device_span(dict(node, max_hz=520_000_000), 101,
                                     dict(dwt, start=0, stop=53), 0), 53)
        with self.assertRaises(ValueError):
            device_span(dict(node, max_hz=500_000_000), 2*MOD-1, dwt, 0)
        for body, err in ((MOD, 0), (MOD-1, 1), (MOD-2, 0)):
            with self.assertRaises(ValueError):
                device_span(node, body, dwt, err)

    def test_frame_rejections(self):
        for bad in (work(1, 2), work(0, 3), work(0, 2, epoch=8), work(0, 2, completed=0),
                    work(0, 2, opcode=3), work(0, 2, opcode=0xFF), work(0, 2, opcode=0x20),
                    work(0, 2, n=17), work(0, MOD-1), work(0, 2, n=2)):
            with self.subTest(frame=bad), self.assertRaises(ValueError):
                self.rows[2]["wire"].update(bad)
                self.run_audit()
        for key in ("request_hex", "response_hex"):
            w = self.rows[2]["wire"]
            w.update(work(0, 2))
            w[key] = "00"+w[key][2:]
            with self.assertRaisesRegex(ValueError, "CRC"):
                self.run_audit()

    def test_reject_invalid_capture(self):
        a, b = self.a, self.b
        bad = [
            (0, "", "source", "unverified_capture"), (3, "", "role", "holdout"),
            (2, "", "run", "other"), (0, "", "attempts", True), (1, "", "attempts", 2),
            (1, "wire", "clock", "DWT0"), (2, "host", "clock", "unsynchronized"),
            (0, "wire", "rx_ns", [a-100, a]), (0, "wire", "tx_ns", [1_000, 1_000]),
            (0, "device", "counter", "DWT1"), (0, "device", "stop", 33),
            (0, "device", "stop", MOD), (0, "device", "stop", MOD-20),
            (0, "host", "verified_ns", a-1), (0, "host", "published_ns", a+1),
            (0, "host", "ack_activity", [["local", a, a+2], ["shared", a+1, a+5]]),
            (1, "host", "ack_activity", [["shared", b+50_000, b+60_000]]),
            (1, "host", "ack_activity", [["local", b, b+60_001]]),
            (2, "host", "port_ready_ns", a+100_001),
            (2, "host", "external_ready_ns", a+60_001),
            (2, "host", "backpressure_ns", [[a, a+10], [a+9, a+12]]),
            (3, "host", "backpressure_ns", [[b, b+100_001]]),
            (2, "host", "dispatch_ns", [a+59_999, a+60_000, a+60_000]),
            (3, "host", "dispatch_ns", [b+60_000, b+69_999, b+80_000]),
            (3, "host", "parents", [[0, 1], [0, 1]]), (1, "host", "parents", [[0, 2]]),
            (2, "host", "parents", [[1, 2]]), (3, "host", "parents", [[0, 2]]),
        ]
        for i, part, field, value in bad:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                obj = deepcopy(self.doc)
                r = obj["rows"][i]
                (r[part] if part else r)[field] = value
                audit(encode(obj))
        for target in ("host", "nodes", "rows"):
            obj = deepcopy(self.doc)
            if target == "host":
                del obj["rows"][0]["host"]["ack_activity"]
            else:
                obj[target].pop()
            with self.assertRaises(ValueError):
                audit(encode(obj))
        self.doc["conditions"]["discard_per_endpoint"] = 1
        with self.assertRaisesRegex(ValueError, "warmup"):
            self.run_audit()
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            audit(b'{"a":1,"a":1}')

    def test_reference_slices(self):
        rng = Random(0x51A)
        for i in range(250):
            p, d, release = (rng.randrange(41) for _ in range(3))
            q, start, finish = sorted(rng.randint(max(p, d), 40) for _ in range(3))
            ticks = sorted(rng.sample(range(41), 6))
            blocks = list(zip(ticks[::2], ticks[1::2]))
            prev = dict(ack=0, verified=p, published=p, spans=[(0, p, "local")] if p else [])
            host = dict(dispatch_ns=[q, start, finish], backpressure_ns=blocks,
                        port_ready_ns=release)
            edge = partition(prev, host, d, 40, 0)
            available = [t for t in range(40) if t >= max(d, release)
                         and not any(a <= t < b for a, b in blocks)]
            idle = [t for t in available if finish <= t]
            with self.subTest(index=i, host=host):
                self.assertEqual(edge["local_only_ns"], sum(t < p for t in available))
                self.assertEqual(edge["ready_idle_ns"], len(idle))
                self.assertEqual(edge["first_eligible_ns"], min(idle, default=40))

    def test_cli_exact_binding_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            capture = Path(folder)/"sample 01.json"
            report = Path(folder)/"audit 01.json"
            script = Path(__file__).resolve().with_name("ack_samples.py")

            def cli(*args, ok=True):
                r = subprocess.run([sys.executable, "-B", script, *args], cwd=folder,
                                   capture_output=True, timeout=10)
                self.assertEqual(r.returncode == 0, ok, r.stderr)
                return r.stdout.strip().decode()

            self.assertEqual(cli("--example", capture), sha256(encode(self.doc)).hexdigest())
            summary = cli("--input", capture, "--output", report)
            self.assertEqual(summary, sha256(report.read_bytes()).hexdigest())
            cli("--input", capture, "--output", report, ok=False)
            self.assertEqual(cli("--input", capture, "--check", report), summary)
            capture.write_bytes(capture.read_bytes()+b"\n")
            cli("--input", capture, "--check", report, ok=False)
            capture.write_bytes(encode(self.doc))
            report.write_bytes(report.read_bytes()+b"\n")
            cli("--input", capture, "--check", report, ok=False)


if __name__ == "__main__":
    unittest.main()
