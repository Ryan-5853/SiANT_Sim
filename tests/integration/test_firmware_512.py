#!/usr/bin/env python3
"""Boundary tests. Optional seven-position smoke reads the archive only after shutdown."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import resource
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from zlib import crc32

import firmware_512 as runner


class GuardTests(unittest.TestCase):
    def test_pinned_variants_and_extent(self):
        self.assertEqual(len(runner.PINS), 6)
        for (converter, precision), digest in runner.PINS.items():
            builder = {runner.CANON: assets.manifest, runner.BALANCED: assets.balanced_manifest}
            spec = builder.get(converter, assets.row_manifest)(precision, digest)
            self.assertEqual(runner.configuration(spec, "pipeline", 512)["max_new_tokens"], 508)
            layout, addresses, seeds = runner.plan(spec)
            self.assertLessEqual(16 + sum(1 for _ in runner.seed_records(seeds)), runner.SEED_CAP)
            self.assertEqual(sum(n for _, _, n in seeds), runner.WEIGHTS[precision] + 131072)
            self.assertLess(layout["ddr_bytes"], 1 << 30)
            for bad in ("serial", "distributed"):
                with self.assertRaises(ValueError):
                    runner.configuration(spec, bad, 512)
            for bad in (True, 6, 8, 511, 513):
                with self.assertRaises(ValueError):
                    runner.configuration(spec, "paired", bad)
            spec["image"]["sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                runner.configuration(spec, "paired", 512)

    def test_read_plan_kv_and_extremes(self):
        spec = assets.manifest("w4a8", runner.PINS[runner.CANON, "w4a8"])
        layout, offsets, _ = runner.plan(spec)
        self.assertEqual(layout["ddr_bytes"], 106697216)
        for pos in (0, 127, 128, 255, 256, 383, 384, 511):
            reads = list(runner.checkpoints(offsets, pos))
            self.assertEqual(len(reads), 333)
            self.assertEqual(sum(n for _, n, _ in reads), 588288)
            self.assertEqual(reads[2][0], offsets["Kcache"] + 256*pos)
            self.assertEqual(reads[-7][0], offsets["Vcache"] + (89*512+pos)*256)
            self.assertEqual(reads[-1][0] + reads[-1][1], offsets["logits"] + 49152*4)
        with self.assertRaises(ValueError):
            next(runner.checkpoints(offsets, 512))

    def test_no_future_ids_and_no_final_feedback(self):
        inputs, emitted = [], []
        for pos in range(512):
            phase, token = runner.next_input(pos, emitted)
            self.assertEqual(phase, "prefill" if pos < 5 else "decode")
            inputs.append(token)
            runner.accept(pos, {"top1": pos+1, "logits_sha256": ""}, emitted)
        self.assertEqual(len(emitted), 508)
        self.assertEqual(inputs, list(runner.PROMPT) + emitted[:-1])
        self.assertEqual((inputs[-1], emitted[-1]), (511, 512))
        with self.assertRaises(ValueError):
            runner.next_input(5, [1, 2])
        with self.assertRaises(ValueError):
            runner.next_input(5, [])

    def test_eos_and_invalid_winner_fail_closed(self):
        emitted = []
        runner.accept(3, {"top1": 0}, emitted)
        for pos in (4, 511):
            for bad in (0, True, -1, 49152):
                with self.assertRaises(ValueError):
                    runner.accept(pos, {"top1": bad, "logits_sha256": "test"}, emitted)
        self.assertFalse(emitted)

    def test_stream_limits_and_counter_types(self):
        runner.budget(runner.TOTAL_CAP-1, runner.STEP_CAP-1, True)
        for args in [(0, runner.SEED_CAP, False), (0, runner.STEP_CAP, True), (runner.TOTAL_CAP, 0, True)]:
            with self.assertRaises(ValueError):
                runner.budget(*args)
        for raw in (b"partial", b"x"*runner.LINE+b"\n", b""):
            with self.assertRaises(ValueError):
                live.line(BytesIO(raw))
        for raw in (b'{"x":0,"x":0}', b'{"x":1.0}', b'{"x":NaN}'):
            with self.assertRaises(ValueError):
                fw.decode(raw)
        for marker in (dict(n=True), dict(n=1, extra=0), dict(n=2)):
            with self.assertRaises(ValueError):
                runner.same_marker(marker, dict(n=1))

    def test_reject_displaced_and_mutated_seed(self):
        data = b"abcdefgh"
        spec = {"image": dict(bytes=8, sha256=sha256(data).hexdigest())}
        peer = SimpleNamespace(seed=lambda *_: None)
        for address in (0, 1):
            checked = runner.CheckedPort(peer, {}, [("a", 0, 8)], spec)
            checked.tape = SimpleNamespace(where={"label":"seed a +0"})
            with self.assertRaises(ValueError):
                checked.seed(address, data[::-1])
                checked.seeded()

    def test_probe_verifies_both_crcs(self):
        data = b"SA\x00\x01\x01\x00\x01\x00" + bytes(40)
        good = data + crc32(data).to_bytes(4, "little")
        actual = bytearray(data)
        actual[4] = 0x81
        response = bytes(actual) + (crc32(actual) ^ 1).to_bytes(4, "little")
        probe = live.Probe(SimpleNamespace(frame=lambda _: response), 0, 49152)
        with self.assertRaisesRegex(ValueError, "bad reply"):
            probe.frame(good)
        with self.assertRaisesRegex(ValueError, "bad request"):
            probe.frame(good[:-1] + bytes([good[-1] ^ 1]))

    def test_checkpoint_mismatch_and_short_response(self):
        with self.assertRaisesRegex(ValueError, "byte mismatch"):
            fw.compare(b"abc", b"abd", {"address": 10})
        probe = live.Probe(SimpleNamespace(observe=lambda *_: b""), 131072, runner.VOCAB)
        probe.begin()
        with self.assertRaisesRegex(ValueError, "short checkpoint"):
            probe.observe(0, 256)
        with self.assertRaisesRegex(ValueError, "misaligned logits"):
            probe.observe(131073, runner.CHUNK)

    def test_done_is_exact(self):
        ok = b'{"stream":"done","positions":512}\n'
        for stream, status in [(ok+b"!", 0), (ok, 1), (ok[:-1], 0), (ok.replace(b"512", b"511"), 0)]:
            proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(stream), wait=lambda timeout: status)
            with self.assertRaises(ValueError):
                runner.finish(proc, fw, live, 512)

    def test_child_deadline_and_reap(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(TimeoutError):
                with runner.deadline(5, "test") as arm:
                    args = [sys.executable, "-I", "-S", "-B", "-c", "import time; time.sleep(30)"]
                    with runner.engine_child(args, directory) as proc:
                        arm("test stalled child", 0.1)
                        proc.stdout.read(1)
            self.assertIsNotNone(proc.returncode)
            with self.assertRaises(ChildProcessError):
                os.waitpid(proc.pid, os.WNOHANG)

    def test_atomic_publication(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d)/"data.json"
            with mock.patch.object(os, "link", side_effect=FileExistsError()):
                with self.assertRaises(FileExistsError):
                    runner.publish(target, {"example": True})
            self.assertFalse(list(Path(d).iterdir()))
            runner.publish(target, {"ok": True})
            with self.assertRaises(ValueError):
                runner.publish(target, {"ok": False})
            self.assertEqual(json.loads(target.read_text()), {"ok":True})
            broken = Path(d)/"broken"
            broken.symlink_to(Path(d)/"absent")
            with self.assertRaises(ValueError):
                runner.available(broken)

    def test_failure_never_publishes(self):
        with tempfile.TemporaryDirectory() as d:
            args = ["controller", "--source", d, "--build", d, "--manifest", d, "--output", d+"/new",
                    "--schedule", "paired"]
            with mock.patch.object(sys, "argv", args), mock.patch.object(runner, "progress") as log, \
                    mock.patch.object(runner, "session", side_effect=ValueError("EOS at position 4")):
                self.assertEqual(runner.main(), 1)
                self.assertIn("EOS", log.call_args.kwargs["detail"])
            self.assertFalse(list(Path(d).iterdir()))


def run():
    global assets, fw, live
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--smoke", action="store_true")
    for arg in ("build", "manifest", "output", "reference"):
        parser.add_argument("--"+arg, type=Path)
    args = parser.parse_args()
    assets, fw, live = runner.modules(args.source, {})
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(GuardTests))
    if not result.wasSuccessful():
        return 1
    if args.smoke:
        runner.require(all((args.build, args.manifest, args.reference, args.output)), "missing smoke inputs")
        runner.available(args.output)
        spec = assets.load_manifest(args.manifest, verify_image=False)
        runner.require((spec["converter"], spec["precision"]) == (runner.CANON, "w4a8"), "smoke profile")
        report = runner.session(args.source, args.build, args.manifest, "paired", positions=7)
        # Never read the reference until the last token has been selected and the child reaped.
        with assets.checked_open(args.reference, limit=8 << 20) as file:
            raw = file.read()
        ref = assets.read_json(raw)
        for field in ("config", "converter", "host"):
            runner.require(assets.canonical(report[field]) == assets.canonical(ref[field]),
                           f"archive mismatch: {field}")
        report["posthoc"] = dict(host_equal=True, reference_sha256=sha256(raw).hexdigest())
        runner.publish(args.output, report)
        print(json.dumps(dict(ok=True, host_equal=True, ids=report["host"]["generated_ids"],
                              checkpoints_sha256=report["host"]["checkpoints_sha256"],
                              self_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                              child_peak_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)))
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
