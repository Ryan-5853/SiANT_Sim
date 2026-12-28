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


class RoundedLinks(unittest.TestCase):
    @staticmethod
    def rows(sizes, rate, fixed=2000, turn=500, split="train"):
        return [dict(id=f"rounded-{split}-{c}-{n}", group="data", split=split, unit="ns",
                     bytes=n, change=c, observed=fixed+c*turn-(-n*10**9//rate))
                for c in (0, 1) for n in sizes]

    def test_independent_integer_sweep(self):
        for sizes, rate, count, chosen, setup in (
                ((32, 64, 2048, 4095), 64000000, 1376, 63999374, 1999),
                ((32, 64, 4095, 8192), 52000000, 153, 52000000, 2000),
                ((32, 64, 4095, 4097), 16250000, 5, 16250004, 2000),
                ((1, 65536, 1 << 28), 320000000, 1, 320000000, 2000),
                ((1, 4096), 1, 1, 1, 2000)):
            with self.subTest(rate=rate):
                rows = self.rows(sizes, rate)
                swept = trace.compatible_rates(rows)  # enumerates rates, not intercepts
                self.assertEqual(swept["count"], count)
                groups = [[(r["bytes"], r["observed"]) for r in rows if r["change"] == c]
                          for c in (0, 1)]
                combined = [dict(min_Bps=max(lo, low), max_Bps=min(hi, high),
                                 setup_ns=a, turnaround_ns=b-a)
                            for a, lo, hi in fit.link_intervals(groups[0], fit.U32)
                            for b, low, high in fit.link_intervals(groups[1], 2*fit.U32)
                            if max(lo, low) <= min(hi, high) and 0 <= b-a <= fit.U32]
                self.assertCountEqual(combined, swept["ranges"])
                model = fit.link(rows)
                self.assertEqual(model, dict(bandwidth_Bps=chosen, setup_ns=setup, turnaround_ns=500))
                self.assertEqual(fit.link(rows[::-1]), model)
                for r in rows:
                    self.assertEqual(fit.predict(r, {}, {"data": model}), r["observed"])

    def test_directions_and_bounds(self):
        for rate, sizes, offset, chosen in ((16250000, (32, 64, 4095, 4097), 0, 16250004),
                                             (52000000, (32, 64, 4095, 8192), fit.U32, 52000000)):
            rows = self.rows(sizes, rate, offset, offset)
            self.assertEqual(fit.link(rows), dict(bandwidth_Bps=chosen, setup_ns=offset, turnaround_ns=offset))
        # The legacy neighborhood admits zero residual only with setup
        # U32 + 1. A different rate fits exactly within the parameter bounds.
        upper = self.rows((4, 5, 8), 64000000, fixed=fit.U32)
        self.assertEqual(fit.link(upper), dict(bandwidth_Bps=64102564, setup_ns=fit.U32, turnaround_ns=500))
        for fixed, turn in ((fit.U32+1, 0), (0, fit.U32+1)):
            with self.assertRaisesRegex(ValueError, "expected integer"):
                fit.link(self.rows((1, 4096), 1, fixed, turn))
        with self.assertRaisesRegex(ValueError, "outside runtime bounds"):
            fit.link(self.rows((1, 2, 3, 4, 5, 6), 4000000000))
        rows = self.rows((32, 64, 2048, 4095), 52000000)[:4]
        with self.assertRaisesRegex(ValueError, "both directions"):
            fit.link(rows)
        changed = self.rows((96, 2048, 4096, 8192), 52000000)[4:]
        with self.assertRaisesRegex(ValueError, "both directions"):
            fit.link(rows + changed[:1])
        self.assertEqual(fit.link(rows + changed),
                         dict(bandwidth_Bps=52000104, setup_ns=2000, turnaround_ns=500))
        # Short transfers may take exactly one tick, with no finite upper
        # rate constraint other than U32. Check both ends by direct division.
        rows = self.rows((1, 4, 5, 1 << 28), fit.U32, 0, 0)[:4]
        points = [(r["bytes"], r["observed"]) for r in rows]
        valid = [v for v in range(fit.U32-100, fit.U32+1)
                 if all((n*10**9+v-1)//v == t for n, t in points)]
        self.assertEqual(list(fit.link_intervals(points, fit.U32)), [(0, valid[0], valid[-1])])

    def test_infeasible_and_narrow(self):
        sizes = (32, 64, 4095, 8192)
        noisy = self.rows(sizes, 52000000)
        noisy.append(dict(noisy[-1], id="other", observed=noisy[-1]["observed"]+5))
        negative_turn = self.rows(sizes, 52000000, turn=-1)
        for rows, rate, fixed, turn in ((noisy, 51999481, 1999, 501),
                                        (negative_turn, 51999991, 1999, 0)):
            with self.assertRaisesRegex(ValueError, "no exact"):
                trace.compatible_rates(rows)
            self.assertEqual(fit.link(rows), dict(bandwidth_Bps=rate, setup_ns=fixed, turnaround_ns=turn))
        # On a narrow span the true intercept can be outside the three
        # candidates. Retain the original estimate and expose its residuals.
        narrow = self.rows((128, 129, 136, 137), 320000000)
        model = fit.link(narrow)
        self.assertEqual(model, dict(bandwidth_Bps=318627451, setup_ns=1998, turnaround_ns=500))
        self.assertTrue(any(fit.predict(r, {}, {"data": model}) != r["observed"] for r in narrow))

    def test_holdout_cannot_choose_an_exact_rate(self):
        doc = json.loads(trace.EXAMPLE.read_bytes())
        base = [r for r in doc["samples"] if r["group"] != "data"]
        train = self.rows((32, 64, 2048, 4095), 64000000)
        # Two models agree on every training sample and disagree on 64 KiB.
        # A blind fit must choose the same rate regardless of which held out
        # prediction would win.
        for rate, fixed, bias in ((64000000, 2000, 10), (63999374, 1999, 0)):
            self.assertEqual(train, self.rows((32, 64, 2048, 4095), rate, fixed))
            held = self.rows((65536,), rate, fixed, split="holdout")
            doc["samples"] = base + train + held
            report = json.loads(fit.fit(fit.encoded(doc))["calibration.json"])
            data = next(r for r in report["groups"] if r["key"] == "data")
            self.assertEqual(report["links"]["data"],
                             dict(bandwidth_Bps=63999374, setup_ns=1999, turnaround_ns=500))
            self.assertEqual(data["train"]["max_abs"], 0)
            self.assertEqual(data["holdout"]["bias"], bias)
        doc["samples"].append(dict(train[0], id="overlap", split="holdout"))
        with self.assertRaisesRegex(ValueError, "holdout overlap"):
            fit.fit(fit.encoded(doc))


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
