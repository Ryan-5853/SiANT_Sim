"""Fail-closed sampling and transport checks. No model files, emulator or third-party Python required."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import math
import struct
from types import SimpleNamespace
import unittest
from zlib import crc32

from check_feedback import live, verify_chain


class Peer:
    def observe(self, address, n):
        return bytes(n)

    def frame(self, data):
        return bytes(52)

    def idle(self):
        return True


def profile():
    return dict(model="tiny-zero", precision="f32", schedule="paired", prompt_ids=[2, 5, 0],
                eos_id=0, max_new_tokens=3, image_sha256=None)


def make_record():
    cfg = profile()
    steps = []
    for i, token in enumerate(cfg["prompt_ids"]):
        values = [0.0]*64
        values[token] = 1.0
        steps.append(dict(position=i, phase="prefill", input_id=token, batches=10, bytes=1792,
                          checkpoints=19, sha256="a"*64, **live.sample(struct.pack("<64f", *values), 64)))
    return cfg, dict(ok=True, hardware_verified=False, deployable=False, model_id=cfg["model"],
                     sampling="host_greedy_cluster_ddr_f32le", vocab=64, precision="f32", schedule="paired",
                     image_sha256=None, input_ids=[2, 5, 0], generated_ids=[0], steps=steps,
                     stop_reason="eos", positions=3, checkpoints=57, checkpoint_bytes=5376, workload_batches=30)


class Contract(unittest.TestCase):
    def test_binary32(self):
        for vals, ids in [([-0., 0., -1.], (0, 1)), ([-2., -1., -1.], (1, 2)), ([2., 3., 4.], (2, 1))]:
            data = struct.pack("<3f", *vals)
            out = live.sample(data, 3)
            self.assertEqual((out["top1"], out["top2"]), ids)
            self.assertEqual(out["logits_sha256"], sha256(data).hexdigest())
        for value in [math.nan, math.inf, -math.inf]:
            self.assertRaises(ValueError, live.sample, struct.pack("<2f", 3., value), 2)
        for bad in [b"", bytes(7), bytes(9)]:
            self.assertRaises(ValueError, live.sample, bad, 2)

    def test_input(self):
        cfg = profile()
        self.assertFalse(live.validate(cfg, None))
        for k, v in dict(prompt_ids=[2, 5, False], eos_id=False, max_new_tokens=True,
                         schedule="serial", precision="fp8", extra=False, image_sha256="0"*64).items():
            self.assertRaises(ValueError, live.validate, dict(cfg, **{k: v}), None)
        self.assertRaises(ValueError, live.validate, cfg, "weights.bin")
        for raw in [b"", b"{}", b"x"*live.fw.LINE + b"\n"]:
            self.assertRaises(ValueError, live.line, BytesIO(raw))

    def test_positions(self):
        result = dict(positions=1, commands=50, workload_batches=9, seed_bytes=16, checkpoint_bytes=8)
        marker = dict(stream="position", input_id=5, phase="prefill")
        tape = SimpleNamespace(result=result)

        def call(**replacements):
            row = dict(marker, **result)
            row.update(replacements)
            proc = SimpleNamespace(stdout=BytesIO(json.dumps(row).encode()+b"\n"))
            live.exchange(proc, tape, sha256(), **marker)

        call()
        for k, v in dict(positions=True, checkpoint_bytes=7, commands=51,
                         stream="seeded", input_id=6, phase="decode", trailing=1).items():
            self.assertRaises(ValueError, call, **{k: v})

    def test_echo_and_crc(self):
        probe = live.Probe(Peer(), 100, 64)
        raw = b"SA\x00\x01\x01\x02\x01" + bytes(41)
        good = raw + struct.pack("<I", crc32(raw))
        with self.assertRaisesRegex(ValueError, "request"):
            probe.frame(raw + bytes(4))
        with self.assertRaisesRegex(ValueError, "reply"):
            probe.frame(good)
        self.assertEqual(probe.replies, 0)

    def test_ddr(self):
        probe = live.Probe(Peer(), 1000, 64)
        self.assertRaises(ValueError, probe.observe, 1000, 256)
        probe.begin()
        for address, size in [(999, 256), (1000, 128), (1001, 256), (1000, 257)]:
            self.assertRaises(ValueError, probe.observe, address, size)
        probe.observe(1000, 256)
        self.assertRaises(ValueError, probe.observe, 1000, 256)
        self.assertRaises(ValueError, probe.observe, 12, 8)
        self.assertRaises(ValueError, probe.finish)
        probe = live.Probe(Peer(), 1 << 20, 49152)
        probe.begin()
        probe.observe(1 << 20, 65536)
        self.assertRaises(ValueError, probe.observe, (1 << 20)+131072, 65536)
        short = live.Probe(SimpleNamespace(observe=lambda a, n: bytes(n-1)), 1024, 64)
        short.begin()
        self.assertRaisesRegex(ValueError, "short checkpoint", short.observe, 1024, 256)

    def test_chain(self):
        cfg, good = make_record()
        verify_chain(cfg, good)
        for k, v in dict(generated_ids=[0, 0], input_ids=[2, 5, 7], positions=2, stop_reason="max_new_tokens",
                         checkpoint_bytes=1792, hardware_verified=True, deployable=True, ok=1).items():
            self.assertRaises(ValueError, verify_chain, cfg, dict(good, **{k: v}))
        for k, v in dict(phase="decode", position=5, top1=1, input_id=8, top2=0, batches=0,
                         logits_sha256="ff", top1_f32le="0000807f", top2_f32le="00000040").items():
            bad = deepcopy(good)
            bad["steps"][-1][k] = v
            self.assertRaises(ValueError, verify_chain, cfg, bad)


if __name__ == "__main__":
    unittest.main()
