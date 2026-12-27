"""No model, HAL toolchain or stored answers are required for the protocol unit tests."""
import contextlib
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import resume_hal19 as host
import replay as fw

sys.modules["fw_replay"] = fw
import firmware_feedback as live

sys.modules["legacy_feedback"] = live
import resume_entry as entry
import resume_wire as wire

PLANNER, DRIVER = map(lambda arg: Path(arg).resolve(), sys.argv[1:])
IMAGE = host.assets.DIGESTS["w4a8"]


@contextlib.contextmanager
def opened(past, count=1, *, p="w4a8", schedule="paired"):
    args = [PLANNER, p, schedule, str(past), str(count)]
    with tempfile.TemporaryDirectory() as tmp, host.locked.engine_child(args, tmp) as child:
        ready = fw.decode(live.line(child.stdout))
        layout, _, at, local, _, high = entry.geometry(Path(tmp), ready, p, schedule, past)
        yield child, layout, ready["locals"], at, local, high


class Frames(unittest.TestCase):
    def test_rejected_cli_and_child(self):
        bad = [("00", "1"), ("511", "2"), ("512", "1"), ("0", "0"), ("0", "17"), ("-1", "1")]
        for past, count in bad:
            with tempfile.TemporaryDirectory() as tmp:
                result = subprocess.run([PLANNER, "w4a8", "paired", past, count], cwd=tmp, capture_output=True)
                self.assertEqual((result.returncode, result.stdout), (2, b""))
        for payload in (b"step 10\n", b"restore\nstep 0504\n", b"restore\nstep 49152\n",
                        b"restore\nstep 504 0\n", b"restore\nstep 504\nstop\nextra\n"):
            with tempfile.TemporaryDirectory() as tmp:
                result = subprocess.run([PLANNER, "w4a8", "paired", "0", "1"], cwd=tmp,
                                        input=payload, capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn(b'{"stream":"done"', result.stdout)

    def test_actual_restoration(self):
        # Sparse DDR: no weights, scratch or logits. Only the two writable
        # caches and two immutable staging extents are mapped. Cross row 128.
        past = 129
        with opened(past) as (child, layout, locals_, at, local, high):
            layout["objects"] = [s for s in layout["objects"]
                                 if s["offset"] in (at["Kcache"], at["Vcache"]) or s["offset"] >= high]
            peer = fw.Cluster(fw.load_driver(DRIVER), layout, locals_)
            self.addCleanup(peer.close)
            probe = live.Probe(peer, at["logits"], 49152)
            bus = wire.Wire(probe)
            self.assertEqual(bus.startup()["frames"], 16)
            with self.assertRaisesRegex(ValueError, "seed rejected"):
                peer.seed(at["Kcache"], bytes(4))
            expect = {}
            for i, key in enumerate(host.PREFIX):
                rows = b"".join(struct.pack("<III", i, h, j)+bytes(244)
                                for h in range(90) for j in range(past))
                expect[key] = host.digest(rows)
                for j in range(0, len(rows), 65536):
                    peer.seed(high+i*len(rows)+j, rows[j:j+65536])
            entry.cache_hashes(peer, at, 0)
            restored = entry.restore(child, bus, past, high, at, local)
            self.assertEqual(entry.cache_hashes(peer, at, past), expect)
            self.assertEqual(restored["frames"], 1800)
            self.assertEqual(restored["dma_commits"], 720)
            self.assertEqual(restored["dma_segments"], 3240)
            self.assertEqual(restored["store_bytes"], 2*90*past*256)
            self.assertEqual(restored["dma_segments"], peer.stats()["dma_segments"])
            self.assertEqual(restored["by_endpoint"]["3"], {})
            with self.assertRaisesRegex(ValueError, "future row"):
                entry.cache_hashes(peer, at, past-1)

    def test_attention_boundaries(self):
        # Audit request geometry only. No response stand-in or sampling here.
        for pos, p, schedule in ((0, "f32", "pipeline"), (127, "w8a8", "paired"), (128, "w4a8", "pipeline"),
                                 (256, "w4a8", "paired"), (384, "w8a8", "pipeline"), (511, "w4a8", "paired")):
            with self.subTest(pos=pos), opened(pos, p=p, schedule=schedule) as (child, _, _, at, local, high):
                live.submit(child, "restore")
                for ep, expected in wire.restoration(pos, high, at, local):
                    raw = fw.binary(live.line(child.stdout)[:-1].decode(), 532)
                    wire.check_copy(iter([(ep, expected)]), raw[5], raw[16:-4])
                self.assertEqual(fw.decode(live.line(child.stdout))["frames"], 900*((pos+127)//128))
                audit = wire.Step(at, high, local, pos, 504, p, schedule)
                live.submit(child, "step 504")
                batches = 0
                while True:
                    line = live.line(child.stdout)
                    if line.startswith(b"{"):
                        self.assertEqual(fw.decode(line), dict(stream="step", position=pos, input_id=504,
                                                               frames=batches))
                        break
                    raw = fw.binary(line[:-1].decode(), 532)
                    node = raw[5] & 127
                    if raw[5] >= 128:
                        if raw[16] != 129:
                            address, n = struct.unpack_from("<QI", raw, 28)
                            audit.shared(node, raw[16] == 130, address, n)
                    else:
                        audit.attention(node, raw[16:-4])
                    batches += 1
                audit.validate()
                self.assertEqual(audit.steps, [90*(1+pos//128)]*3+[0])
                live.submit(child, "stop")
                child.stdin.close()
                self.assertEqual(fw.decode(live.line(child.stdout))["past"], pos+1)
                self.assertEqual(child.wait(timeout=10), 0)

    def test_reject_wrong_history_or_stale_scratch(self):
        with opened(128) as (_, _, _, at, local, high):
            step = wire.Step(at, high, local, 128, 504, "w4a8", "paired")
            with self.assertRaisesRegex(ValueError, "embedding"):
                step.shared(0, False, 0, 576)
            step.shared(0, False, 504*576, 576)
            for addr, text in ((at["input"], "stale"), (at["Kcache"], "future KV"),
                               (at["rope"], "rotary"), (high, "outside decoder")):
                with self.assertRaisesRegex(ValueError, text):
                    step.shared(0, False, addr, 256)
            step.shared(0, True, at["Kcache"]+128*256, 256)
            with self.assertRaisesRegex(ValueError, "cache write"):
                step.shared(0, True, at["Kcache"]+128*256, 256)
            step.shared(0, False, at["Kcache"], 32768)
            with self.assertRaisesRegex(ValueError, "future KV"):
                step.shared(0, False, at["Kcache"]+32768, 512)
            with self.assertRaisesRegex(ValueError, "ATT_STEP"):
                step.attention(0, wire.CELL.pack(44, 1, 0, 0, local["state"], local["Q"],
                                                 local["K"], local["V"], 128, 64, 0x3e000000))
            with self.assertRaisesRegex(ValueError, "ATT_END"):
                step.attention(0, wire.CELL.pack(45, 1, 0, 0, local["heads"], local["state"], 64, 0, 0, 0, 0))
            with self.assertRaisesRegex(ValueError, "generation"):
                wire.Wire(None).send(wire.packet(128, 1, 1, wire.CELL.pack(128, 0, 0, 0, 0, 2, 0, 0, 16, 0, 0)))
            with self.assertRaisesRegex(ValueError, "wrong prefix transaction"):
                wire.check_copy(wire.restoration(128, high, at, local), 128,
                                wire.CELL.pack(128, 0, 0, 0, 0, 1, high+1, 0, 32768, 0, 0))


class Snapshots(unittest.TestCase):
    def test_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            values = {key: b"" for key in host.PREFIX}
            for key, data in values.items():
                (root/key).write_bytes(data)
            blank = dict(schema="siant-kv-prefix-v1", name="canonical-w4a8", image_sha256=IMAGE, past=0,
                         input_id=504, sha256={k: host.digest(v) for k, v in values.items()})

            def read(doc, count=1, sha=None):
                raw = host.encoded(doc)
                (root/host.META).write_bytes(raw)
                return host.prefix(root, sha or host.digest(raw), count, "canonical-w4a8", IMAGE)

            self.assertEqual(read(blank, 16), (blank, values))
            for change in (dict(reference=True), dict(past=True), dict(input_id=505), dict(input_id=0),
                           dict(name="balanced-w4a8"), dict(image_sha256="0"*64), dict(past=512)):
                with self.assertRaises(ValueError):
                    read(dict(blank, **change))
            for n in (0, True, 17):
                with self.assertRaises(ValueError):
                    read(blank, n)
            with self.assertRaisesRegex(ValueError, "digest"):
                read(blank, sha="a"*64)
            (root/"keys.bin").write_bytes(b"x")
            with self.assertRaisesRegex(ValueError, "expected 0"):
                read(blank)
            (root/"unexpected").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "input directory"):
                read(blank)

    def test_continuation_and_publish(self):
        past, count = 1, 2
        old = {key: struct.pack("<I", 0x80000000)*(90*64) for key in host.PREFIX}
        checks = bytearray(count*588288)
        for step in range(count):
            for layer in range(30):
                for i in range(6):
                    at = step*588288 + layer*13056 + 4608 + i*256
                    struct.pack_into("<III", checks, at, step+1, layer, i)
        new = host.extend(old, past, count, checks)
        for side, key in enumerate(host.PREFIX):
            host.finite(new[key])
            for h in range(90):
                self.assertEqual(new[key][h*768:h*768+256], old[key][:256])
                for j in (1, 2):
                    self.assertEqual(struct.unpack_from("<III", new[key], h*768+j*256),
                                     (j, h//3, 2*(h%3)+side))
        with self.assertRaisesRegex(ValueError, "non-finite"):
            host.finite(struct.pack("<I", 0x7fc10000))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"saved"
            doc = dict(past=past, count=count, image_sha256=IMAGE, name="canonical-w4a8",
                       final_kv_sha256={name: host.digest(data) for name, data in new.items()})
            host.publish(out, doc, checks, new, 4649)
            with self.assertRaises(FileExistsError):
                host.publish(out, doc.copy(), checks, new, 4649)
            _, restored = host.prefix(out/"next", doc["next_metadata_sha256"], 1, doc["name"], IMAGE)
            self.assertEqual(new, restored)
            self.assertEqual((out/"report.json").read_bytes(), host.encoded(doc))
            terminal = dict(doc, past=510)
            end = out.parent/"last"
            host.publish(end, terminal, checks, new, 1)
            self.assertFalse((end/"next").exists())
            self.assertIsNone(terminal["next_metadata_sha256"])


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1], verbosity=2)
