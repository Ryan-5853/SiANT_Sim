"""P7 link acquisition regression, independent of any board or model assets."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/calibration"))
import fit
import trace_audit as trace


def event(batch, name):
    return next(e for e in batch["events"] if e[1] == name)


class Exercise(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        folder = Path(tmp.name) / "link audit"
        cls.digest = trace.publish(ENGINE, folder)
        cls.asserted = trace.verify(folder, cls.digest)
        cls.report = json.loads((folder / "audit.json").read_bytes())
        cls.lines = (folder / "trace.jsonl").read_bytes().splitlines()
        cls.data = [json.loads(line) for line in cls.lines]

    def scene(self, mode, size=0, nodes=1):
        return next(i for i, d in enumerate(self.data) if d.get("mode") == mode
                    and d["nodes"] == nodes and d["bytes"] == size)

    def edited(self, i, change, reason):
        doc = copy.deepcopy(self.data[i])
        change(doc)
        lines = self.lines.copy()
        lines[i] = json.dumps(doc, separators=(",", ":")).encode()
        with self.assertRaisesRegex(ValueError, reason):
            trace.audit(b"\n".join(lines))

    def test_matrix(self):
        scenes = self.report["scenes"]
        self.assertEqual(self.asserted, self.digest)
        self.assertEqual(len(scenes), 38)
        self.assertEqual(sum(s["batches"] for s in scenes), 790)
        self.assertEqual(sum(s["uart_attempts"] for s in scenes), 336)
        self.assertEqual(sum(s.get("control_services", 0) for s in scenes), 910)
        for lane in ("data", "ddr"):
            self.assertEqual(sum(s.get(lane + "_services", 0) for s in scenes), 325)
        for mode in ("async", "sync"):
            held = {(d["nodes"], d["bytes"]) for d in scenes if d["mode"] == mode and d["split"] == "holdout"}
            self.assertEqual(held, {(j, n) for j in (1, 2, 4) for n in (96, 4095, 4097, 32768)})
        self.assertEqual(self.report["nop_train_baud_interval"], [3000000, 3000003])
        self.assertEqual(self.report["control"], {"frame_bytes": [52], "slope_identifiable": False})
        self.assertEqual([scenes[4][k] for k in ("uart_tx_bytes", "uart_rx_bytes", "uart_tx_ns",
                                                "uart_reply_gap_ns", "uart_rx_ns", "elapsed_ns")],
                         [1064, 104, 3546668, 3200, 346668, 3896536])
        self.assertTrue(all(s["between_nops_ns"] == 0 and s["uart_round_trip_ns"] == s["elapsed_ns"]
                            for s in scenes[:5]))

    def test_identifiability(self):
        for lane, rate, radius, fixed, turn in (("data", 64000000, 62, 2000, 500),
                                                ("ddr", 320000000, 1562, 200, 100)):
            for side, held in (("read", 168), ("write", 112)):
                r = self.report["links"][lane + "_" + side]
                self.assertEqual((r["train"], r["holdout"]), (8, held))
                self.assertEqual((r["train_max_abs_ns"], r["holdout_max_abs_ns"]), (0, 0))
                self.assertEqual(r["train_compatible"], dict(count=2*radius+1, ranges=[
                    dict(min_Bps=rate-radius, max_Bps=rate-1, setup_ns=fixed-1, turnaround_ns=turn),
                    dict(min_Bps=rate, max_Bps=rate+radius, setup_ns=fixed, turnaround_ns=turn)]))
            # At either boundary one integral offset works for all lengths.
            # One B/s farther out, no constant offset matches all of them.
            for df in (-radius-1, -radius, radius, radius+1):
                offsets = {fixed + n*10**9//rate + (-n*10**9//(rate+df)) for n in (32, 256, 4096, 65536)}
                self.assertEqual(len(offsets) == 1, abs(df) == radius)

    def test_overlap_and_loss(self):
        scenes = self.report["scenes"]
        short = scenes[self.scene("async", 32)-1]
        self.assertEqual((short["fill_overlap_ns"], short["wait_ns"]), (13500, 0))
        for s in scenes:
            if s["mode"] == "async":
                other = scenes[self.scene("sync", s["bytes"], s["nodes"])-1]
                self.assertEqual(s["fill_ns"], other["fill_ns"])
                self.assertEqual(s["data_ns"], other["data_ns"])
                self.assertEqual(s["fill_overlap_ns"] + s["wait_issue_overlap_ns"] + s["wait_ns"], s["data_ns"])
                self.assertEqual(other["fill_overlap_ns"], 0)
        case = scenes[self.scene("async", 32768, 4)-1]
        self.assertEqual([case[x] for x in ("ddr_turns", "ddr_queue_ns", "ddr_ns", "control_queue_ns")],
                         [6, 1518920, 2052600, 9120])
        retry = scenes[-1]
        self.assertEqual([retry[x] for x in ("uart_attempts", "uart_tx_bytes", "uart_rx_bytes",
                                             "data_services", "ddr_services", "retry_idle_ns")],
                         [6, 696, 312, 5, 5, 9421899])

    def test_hidden_bias(self):
        for label, delay, slope, rate, setup in (("original", 0, 0, 50000000, 1900),
                                                 ("plus_5000_ns", 5000, 0, 50000000, 6900),
                                                 ("plus_4_ns_per_B", 0, 4, 41666667, 1900)):
            doc = json.loads(trace.EXAMPLE.read_bytes())
            for r in doc["samples"]:
                if r["group"] == "data":
                    r["observed"] += delay + slope * r["bytes"]
            result = json.loads(fit.fit(fit.encoded(doc))["calibration.json"])
            group = next(g for g in result["groups"] if g["key"] == "data")
            item = dict(result["links"]["data"], train_max_abs_ns=group["train"]["max_abs"],
                        holdout_max_abs_ns=group["holdout"]["max_abs"])
            self.assertEqual(item, self.report["contamination_examples"][label])
            self.assertEqual(item, dict(bandwidth_Bps=rate, setup_ns=setup, turnaround_ns=300,
                                        train_max_abs_ns=0, holdout_max_abs_ns=6))

    def test_origin_and_split(self):
        for d in (self.data[0], self.data[-1], self.report):
            with self.assertRaises(ValueError):
                fit.validate(d)
        for change in (dict(source="measured"), dict(measured_hardware=True), dict(fit_eligible=True),
                       dict(fit_eligible=0), dict(clock="board"), dict(baud=3000000.0)):
            self.edited(0, lambda d: d.update(change), "clock, provenance")
        for change in (dict(source="measured"), dict(fit_eligible=True), dict(nodes=True),
                       dict(split="holdout"), dict(measured_hardware=0)):
            self.edited(1, lambda d: d.update(change), "origin, split")
        with self.assertRaisesRegex(ValueError, "incomplete sweep"):
            trace.audit(b"\n".join(self.lines[:-1]))
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            trace.audit(b"\n".join(self.lines).replace(b'{"kind"', b'{"kind":0,"kind"', 1))
        # Reusing a valid training transaction under the held-out metadata
        # must fail even with correct CRCs, sample counts and disjoint IDs.
        trained = self.data[self.scene("sync", 32)]["batches"]
        self.edited(self.scene("sync", 96), lambda d: d.update(batches=trained), "frame, route")
        self.edited(self.scene("sync", 96), lambda d: d.update(bytes=32), "origin, split")

    def test_wire_and_retry_errors(self):
        self.edited(1, lambda d: d["batches"][1].update(ready_ns=346767), "stop-and-wait")
        self.edited(1, lambda d: d["batches"].__setitem__(1, d["batches"][0]), "frame, route")
        self.edited(1, lambda d: d["batches"][0]["events"].pop(1), "missing")
        self.edited(1, lambda d: d["batches"][0].update(request_bytes=53), "wire count")
        self.edited(1, lambda d: d["batches"][0]["events"][0].pop(), "event columns")
        self.edited(1, lambda d: d["batches"][0]["events"][0].__setitem__(3, False), "event field")
        self.edited(-1, lambda d: d["batches"][1].update(response_bytes=52), "wire count")
        self.edited(-1, lambda d: event(d["batches"][1], "timeout").__setitem__(7, 2), "missing")
        self.edited(-1, lambda d: d["batches"][1]["events"].append(d["batches"][1]["events"][-1]),
                    "duplicate")
        self.edited(-1, lambda d: d["batches"][1].update(end_ns=1), "undrained")

    def test_service_errors(self):
        def stretch(doc):
            tx = doc["batches"][index]
            event(tx, "transfer_start")[5] += extra
            tail = event(tx, "transfer_end")
            tail[0] += extra
            tail[5] += extra

        # Both extensions and a missing turn on the first STORE are
        # hidden behind FILL. All frames and end-to-end times still agree.
        for index, extra in ((1, 5000), (1, 4*32), (5, -500)):
            self.edited(self.scene("async", 32), stretch, "service duration")
        self.edited(self.scene("async", 4096),
                    lambda d: event(d["batches"][1], "wait_end").__setitem__(3, 0), "WAIT must")

        def queued(doc):
            tx = doc["batches"][12]  # Node 1's first 32-KiB read.
            start, end = event(tx, "transfer_start"), event(tx, "transfer_end")
            self.assertEqual(start[3:6], [3040, 104120, 206720])
            if hide_ready:
                start[3] = end[3] = start[4]
            else:
                start[0] -= early
                start[4] -= early
                end[4] -= early

        # Also try charging the entire 101,080 ns queue as DDR service.
        for hide_ready, early, why in ((False, 1, "queue or overlap"),
                                       (False, 101080, "queue or overlap"),
                                       (True, 0, "transfer boundaries")):
            self.edited(self.scene("sync", 32768, 4), queued, why)

    def test_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "evidence"
            folder.mkdir()
            with self.assertRaisesRegex(ValueError, "new output"):
                trace.publish(ENGINE, folder)
            raw = b"\n".join(self.lines) + b"\n"
            (folder / "trace.jsonl").write_bytes(raw)
            false = dict(self.report, measured_hardware=True)
            payload = fit.encoded(false)
            (folder / "audit.json").write_bytes(payload)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                trace.verify(folder, self.digest)
            with self.assertRaisesRegex(ValueError, "inconsistent replay"):
                trace.verify(folder, fit.digest(payload))
            tool = [sys.executable, "-B", trace.__file__]
            for args in (["--check", folder], ["--engine", ENGINE, "--output", folder],
                         ["--output", folder, "--check", folder, "--sha256", self.digest]):
                result = subprocess.run(tool + args, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 2)
            self.assertEqual((folder / "audit.json").read_bytes(), payload)


if __name__ == "__main__":
    ENGINE = Path(sys.argv.pop(1))
    unittest.main()
