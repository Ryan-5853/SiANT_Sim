#!/usr/bin/env python3
"""Short, model-free tests for the Timing / live firmware comparison."""
from copy import deepcopy
from hashlib import sha256
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_stream_timing as report
import review_stream_timing as view

acc, wire, ref = report.acc, report.wire, report.ref
RATE, NAME = report.RATES[0], "canonical-w4a8"


def digest(data):
    return sha256(data).hexdigest()


def sample():
    """Artificial counters and one placeholder command per endpoint, with real ISA framing."""
    trace = report.DecodeTrace()
    page, ledger = wire.Ledger(), wire.Ledger()
    wire.opening(ledger)
    sequences = dict.fromkeys(wire.ROUTES, 0)
    old = dict(precision="w4a8", schedule="paired", image_sha256=digest(b"image"),
               layout_sha256=digest(b"layout"), ddr_bytes=1536, steps=[])
    totals, steps, requests, replies = [], [], b"", b""
    for pos in range(16):
        role = "prefill" if pos < 5 else "decode"
        old["steps"].append(dict(phase=role, position=pos, input_id=pos+1, batches=8))
        frames = []
        answers = []
        for ep in (0, 128, 1, 129, 2, 130, 3, 131):
            payload = bytes([0x80 if ep >= 128 else 4])+bytes(31)
            frames.append(wire.frame(wire.HEADER.pack(wire.REQUEST, ep, 1, 1, pos+1)+payload))
            answers.append(wire.acknowledge(ep, 1, pos+1, 1))
        stream = io.BytesIO(b"".join(f.hex().encode()+b"\n" for f in frames))
        wire.frames(stream, 8, sequences, page, ledger, trace)
        trace.close_step(pos)
        totals.append(acc.totals({str(k): acc.traffic_row(1, 1) for k in sequences}))
        tx, rx = b"".join(frames), b"".join(answers)
        requests += tx
        replies += rx
        steps.append(dict(position=pos, phase=role, input_id=pos+1, frames=8, reply_bytes=416,
                          request_bytes=416, request_sha256=digest(tx), reply_sha256=digest(rx),
                          dma_commits=0, dma_segments=0, load_bytes=0, store_bytes=0,
                          kv_read_bytes=46080*(pos+1), kv_write_bytes=46080,
                          norm_read_bytes=140544, control_busy_ns=12160, host_ddr_read_bytes=196608,
                          nodes=[dict(request_bytes=52, reply_bytes=52) for _ in range(4)],
                          start_ns=pos*1000000, end_ns=(pos+1)*1000000))
    pair = dict(request_sha256=digest(requests), reply_sha256=digest(replies))
    header = dict(precision="w4a8", schedule="paired", norm_policy="stream", data_Bps=RATE, ddr_bytes=1536)
    end = dict(positions=16, sim_time_ns=16000000, ttft_ns=5000000)
    run = dict(header=header, steps=steps, end=end, pages=[dict(pair, past=0, count=16)],
               layout_sha256=old["layout_sha256"], **pair)
    point = dict(pair, all_positions=dict(frames=128, request_bytes=6656, reply_bytes=6656),
                 ttft_ns=5000000, replayed_selections=12, tokens_per_second=1000.0,
                 token_interval_median_ns=1000000, token_interval_p95_ns=1000000)
    return run, old, totals, [dict(traffic=dict(decode=page.phase()))], trace, RATE, point


class Compare(unittest.TestCase):
    def test_omit_opening_and_check_order(self):
        args = sample()
        self.assertEqual(report.match_run(*args)["tokens_per_second"], 1000.)
        self.assertEqual(args[4].total.frames, 128)
        self.assertNotEqual(args[4].steps[0]["request_sha256"], args[4].steps[1]["request_sha256"])
        with self.assertRaises(ValueError):
            args[4].close_step(16)
        with self.assertRaises(ValueError):
            args[4].add(b"a", b"b")
            args[4].close_step(17)

    def test_false_claims(self):
        run, host, costs, pages, trace, rate, point = sample()

        def verify(doc, result=point):
            report.match_run(doc, host, costs, pages, trace, rate, result)

        for path, value in [
            (("steps", 0, "input_id"), True),
            (("steps", 5, "phase"), "prefill"),
            (("steps", 1, "load_bytes"), 1),
            (("steps", 15, "dma_commits"), 2),
            (("steps", 9, "control_busy_ns"), 12161),
            (("steps", 8, "start_ns"), 7999999),
            (("steps", 6, "nodes", 1, "reply_bytes"), 51),
            (("steps", 4, "kv_read_bytes"), 4*46080),
            (("steps", 8, "nodes"), []),
            (("end", "positions"), 16.0),
            (("end", "ttft_ns"), 6000000),
            (("header", "norm_policy"), "resident"),
            (("header", "data_Bps"), 52000000),
            (("layout_sha256",), digest(b"other")),
            (("pages", 0, "reply_sha256"), digest(b"altered")),
            (("steps", 9, "request_sha256"), run["steps"][8]["request_sha256"]),
            (("steps", 3, "reply_sha256"), run["steps"][2]["reply_sha256"]),
            (("request_sha256",), digest(b"including startup")),
            (("reply_sha256",), digest(b"with reset")),
        ]:
            altered = deepcopy(run)
            target = altered
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                verify(altered)
        with self.assertRaises(ValueError):
            verify(dict(run, steps=run["steps"][:-1]))
        with self.assertRaises(ValueError):
            verify(run, dict(point, tokens_per_second=12e9/11e6))
        # Shifting work from one position to its neighbour keeps page totals identical.
        bad = deepcopy(run)
        bad["steps"][7]["request_bytes"] -= 32
        bad["steps"][8]["request_bytes"] += 32
        with self.assertRaises(ValueError):
            verify(bad)

    def test_review_binding(self):
        run, host, *_, point = sample()
        with TemporaryDirectory() as d:
            root = Path(d)

            def save(key, data):
                raw = ref.encode(data)
                (root/key).write_bytes(raw)
                return digest(raw)

            path = NAME+"-paired-64000000.json"
            cfg = dict(mode="timing", numeric=False, hardware_verified=False, schema=report.MODEL,
                       norms="stream", nodes=4, tile_rows=128, kv_block=128, windows_per_node=2,
                       host_sample_ns=0, image_sha256={"w4a8": host["image_sha256"]},
                       rates=[RATE], positions=16)
            data = dict(schema=report.MODEL, result_sha256={path: save(path, run)}, points={path: point})

            def index(**kwargs):
                data["experiment_sha256"] = save("experiment.json", dict(cfg, **kwargs))
                return save("summary.json", data)

            def read(stamp):
                return report.timing_data(root, stamp, NAME, host)

            stamp = index()
            self.assertEqual(read(stamp)[0], 16)
            with self.assertRaises(ValueError):
                read(digest(b"fake"))
            for bad in (dict(rates=[]), dict(rates=[RATE]*2), dict(rates=[float(RATE)]),
                        dict(positions=17), dict(hardware_verified=0), dict(numeric=True)):
                with self.subTest(cfg=bad), self.assertRaises(ValueError):
                    read(index(**bad))
            index()
            save(path, dict(run, pages=[]))
            with self.assertRaises(ValueError):
                read(stamp)



class Publication(unittest.TestCase):
    def test_routes(self):
        manifest = dict(schema="siant-stream-plan-v1",
                        sessions=[dict(key=key, schedule=s, session="job"+str(i),
                                       origin_sha256=digest(str(i).encode()))
                                  for i, (key, s) in enumerate(view.ROUTES)])
        picked = view.sessions(manifest)
        self.assertEqual(len(picked), 6)
        for key, value in (("key", "other"), ("session", "../else"), ("session", "job1"),
                           ("origin_sha256", "0"*64), ("schedule", "pipeline2")):
            bad = deepcopy(manifest)
            bad["sessions"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                view.sessions(bad)
        with self.assertRaises(ValueError):
            view.sessions(dict(manifest, sessions=manifest["sessions"][:-1]))
        with self.assertRaises(ValueError):
            view.sessions(dict(manifest, sessions=manifest["sessions"]*2))

    def test_scope(self):
        # Distinct times at all 512 synthetic positions, fixed work per position.
        sh = digest(b"binding")
        host = dict(steps=[dict(batches=123)]*512, input_ids=list(range(512)), schedule="pipeline",
                    precision="w4a8", layout_sha256=sh, image_sha256=sh, checkpoints_sha256=sh)
        session = dict(schema="siant-steady-review-v1", backend="c", full_context=True,
                       session_complete=True, restores=0, hardware_verified=False, timed=False, deployable=False,
                       full_index_sha256=ref.INDEX, name=NAME, image_sha256=sh, schedule="pipeline", interval=16,
                       positions=512, generated=508, verified_binary32=75300864, checkpoints_sha256=sh,
                       report_sha256=sh, origin_sha256=sh, planner_sha256=sh)
        wire_record = dict(frames=123, request_bytes=44316, reply_bytes=6396, request_sha256=sh, reply_sha256=sh)
        out = dict(schema="siant-stream-comparison-v1", timing_performs_sampling=False,
                   full_index_sha256=ref.INDEX, old_host_summary_sha256=acc.LONG, positions=512, pages=32,
                   hardware_verified=False, deployable=False, name=NAME, schedule="pipeline", image_sha256=sh,
                   timing_summary_sha256=sh, layout_sha256=sh, session=session,
                   decode=dict(frames=123*512, request_bytes=44316*512, reply_bytes=6396*512,
                               request_sha256=sh, replies_sha256=sh),
                   planner_sha256=sh, timing=[], steps_sha256=digest(ref.encode([wire_record]*512)))
        runs = []
        for rate, factor in zip((64000000, 52000000), (1, 2), strict=True):
            steps, t = [], 0
            for i in range(512):
                steps.append(dict(wire_record, position=i, input_id=i, start_ns=t, end_ns=t+factor*(i+1)))
                t += factor*(i+1)
            trial = dict(steps=steps, end=dict(positions=512, sim_time_ns=t, ttft_ns=15*factor),
                         header=dict(data_Bps=rate, schedule="pipeline", precision="w4a8", norm_policy="stream"),
                         layout_sha256=sh, request_sha256=sh, reply_sha256=sh)
            point = dict(replayed_selections=508, ttft_ns=15*factor, tokens_per_second=507e9/(t-15*factor),
                         token_interval_median_ns=259*factor, token_interval_p95_ns=487*factor)
            stamp = digest(str(rate).encode())
            runs.append((rate, stamp, trial, point))
            out["timing"].append(dict(point, result_sha256=stamp, data_Bps=rate, sim_time_ns=t))

        def project():
            return view.project(NAME, host, out, sh, sh, runs)

        rows = project()
        self.assertEqual([row["elapsed_ns"][511] for row in rows], [512, 1024])
        self.assertNotIn("image", rows[0])
        self.assertNotIn("checkpoints_sha256", rows[1])
        for target, field, changed in [
            (session, "restores", 1), (session, "hardware_verified", True),
            (session, "session_complete", False), (session, "verified_binary32", 0),
            (session, "backend", "rx2"), (out, "positions", 16), (out, "session", None),
            (out, "timing_performs_sampling", True), (out["decode"], "request_sha256", digest(b"new")),
            (runs[0][2]["steps"][511], "input_id", 0), (runs[1][2]["steps"][250], "frames", 122),
            (runs[1][2]["steps"][2], "start_ns", 0), (runs[1][2]["steps"][0], "end_ns", 0),
            (runs[0][2]["steps"][2], "reply_sha256", digest(b"oops")),
            (out["timing"][0], "ttft_ns", 0), (out["timing"][1], "token_interval_p95_ns", 0),
        ]:
            with self.subTest(field=field):
                previous = target[field]
                target[field] = changed
                with self.assertRaises(ValueError):
                    project()
                target[field] = previous
        runs.reverse()
        with self.assertRaises(ValueError):
            project()


if __name__ == "__main__":
    unittest.main()
