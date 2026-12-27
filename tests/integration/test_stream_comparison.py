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


if __name__ == "__main__":
    unittest.main()
