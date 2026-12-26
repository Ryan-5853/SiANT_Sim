"""Bounded independent two-node capture and negative paths, no external model."""
import hashlib
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest

import replay
from test_compute import frame, instruction, X, S

LIB = replay.load_driver(sys.argv.pop(1)) if __name__ == "__main__" else None
BASE = (1 << 32) + 256
N = 65536
DATA = bytes(range(256)) * 256
OUT = BASE + N
LOCAL = [dict(id="out", address=S, bytes=4, allocated_bytes=32),
         dict(id="W", address=X, bytes=N, allocated_bytes=N)]
LAYOUT = dict(nodes=2, axi_bytes=262144, dtcm_bytes=98304, windows=4, window_bytes=N,
              ddr_bytes=OUT + N, objects=[dict(offset=OUT, bytes=N, writable=True),
                                         dict(offset=BASE, bytes=N, writable=False)])
ENDPOINTS = (0, 128, 1, 129)


def expected(ep, seq, op, epoch=1, code=0, detail=0):
    resources = (0, 0)
    if op == 3:
        resources = (4, N) if ep >= 128 else (262144, 98304)
    return frame(ep, epoch, seq, [struct.pack("<HH7I", code, 0 if code else 65535, 0 if code else 1,
                                             detail, 0, 0, 0, *resources)], 255 if code else 129)


def capture():
    records = []

    def emit(ep, seq, op, *a, epoch=1):
        req = frame(ep, epoch, seq, [instruction(op, *a)])
        records.append(dict(command=req.hex(), expected=expected(ep, seq, op, epoch).hex(),
                            label=f"ep={ep} seq={seq} op={op}"))

    for epoch in (0, 1):
        for ep in ENDPOINTS:
            emit(ep, 0, 3 - epoch, epoch=epoch)
    records.append(dict(command=f"W {BASE} {DATA.hex()}", expected="ok", label="seed"))
    for j in (0, 1):
        at = BASE + j * N
        emit(128 + j, 1, 0x80, 0, 2 * j + 1, at & 0xffffffff, 1, N)
        emit(j, 1, 0x10, X, 0, 2 * j + 1, N)
        emit(128 + j, 2, 0x81, 0, 2 * j + 2, N)
        emit(j, 2, 0x11, X, 0, 2 * j + 2, N)
        emit(128 + j, 3, 0x82, 0, 2 * j + 2, OUT & 0xffffffff, 1, N)
    records.append(dict(command=f"R {OUT} {N}", expected=DATA.hex(), label="p=0 logits"))
    return records


def write_tape(root, records, *, update=None, suffix=b""):
    def file(name, data):
        (root / name).write_bytes(data)
        return hashlib.sha256(data).hexdigest()
    layout_hash = file("layout.json", json.dumps(LAYOUT).encode())
    data = b"".join(json.dumps(i).encode() + b"\n" for i in records) + suffix
    replay_hash = file("replay.jsonl", data)
    meta = dict(schema_version="0.1", isa_version="0.1", numeric=True, timed=False,
                model_id="lab", precision="w8a8", positions=1, input_ids=[0], locals=LOCAL,
                commands=20, seed_bytes=N, checkpoint_bytes=N, workload_batches=10,
                ddr_capacity_bytes=OUT + N, windows_per_node=2,
                replay_sha256=replay_hash, layout_sha256=layout_hash)
    meta.update(update or {})
    file("metadata.json", json.dumps(meta).encode())


class Replay(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.records = capture()

    def run_tape(self, *, update=None, suffix=b""):
        write_tape(self.root, self.records, update=update, suffix=suffix)
        return replay.replay(self.root, LIB, 0)

    def test_manual_instruction_and_gemv_captures(self):
        from port.fixture import vectors, gemv
        for generate, loaded, written, digest in (
            (gemv, 36, 8, hashlib.sha256(struct.pack("<2f", 9, 10)).hexdigest()),
            (vectors, 544, 1056, "50aab897316026b132594b554b57643bd00588f61b32ae1c601eac09115c91d8"),
        ):
            folder = self.root / generate.__name__
            generate(folder)
            result = replay.replay(folder, LIB, 0)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["load_bytes"], loaded)
            self.assertEqual(result["store_bytes"], written)
            self.assertEqual(result["flush_bytes"], written)
            self.assertEqual(result["checkpoints_sha256"], digest)

    def test_two_nodes_sparse_address_and_maximum_chunk(self):
        result = self.run_tape()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["hardware_verified"])
        self.assertEqual((result["commands"], result["frames"], result["checkpoints"]), (20, 18, 1))
        self.assertEqual(result["dma_segments"], 64)
        self.assertEqual(result["dma_commits"], 4)
        for name in ("prefetch_bytes", "flush_bytes", "load_bytes", "store_bytes"):
            self.assertEqual(result[name], 2 * N)
        self.assertEqual(result["checkpoints_sha256"], hashlib.sha256(DATA).hexdigest())

    def test_first_difference(self):
        self.records[-1]["expected"] = DATA[:-1].hex() + "00"
        r = self.run_tape()
        self.assertFalse(r["ok"])
        self.assertEqual(r["first"], dict(line=20, label="p=0 logits", address=OUT, byte=N - 1,
                                          first_address=OUT + N - 1, expected="00", actual="ff"))
        self.records[10]["expected"] = "00" + self.records[10]["expected"][2:]
        r = self.run_tape()
        self.assertFalse(r["ok"])
        self.assertEqual((r["first"]["line"], r["first"]["endpoint"], r["first"]["byte"]), (11, 0, 0))

    def test_manifest_and_incomplete_work(self):
        for key, val in [("locals", None), ("locals", [dict(LOCAL[1], bytes=N - 1)]),
                         ("numeric", False), ("timed", 0), ("commands", True), ("positions", 2),
                         ("workload_batches", 11), ("windows_per_node", 3),
                         ("ddr_capacity_bytes", OUT + N - 1), ("seed_bytes", 1), ("checkpoint_bytes", 32),
                         ("replay_sha256", "0" * 64), ("layout_sha256", "0" * 64)]:
            with self.subTest(key=key):
                self.assertFalse(self.run_tape(update={key: val})["ok"])
        self.assertFalse(self.run_tape(suffix=b"{}")["ok"])
        self.assertFalse(self.run_tape(suffix=b"x" * replay.LINE + b"\n")["ok"])
        self.assertFalse(self.run_tape(suffix=b'{"expected":"","expected":""}\n',
                                       update={"commands": 21})["ok"])
        del self.records[-1]
        self.assertFalse(self.run_tape()["ok"])

    def test_reordered_marker_bad_crc_and_bad_seed(self):
        for j, cmd in [(0, self.records[1]["command"]), (9, "0" + self.records[9]["command"][1:]),
                       (10, self.records[13]["command"]), (8, f"W {OUT} 00"),
                       (8, f"W {BASE} 00"), (8, f"W {BASE} ff 00"), (8, f"W {1 << 64} 00"),
                       (19, f"R {OUT} 65537")]:
            with self.subTest(index=j):
                self.records = capture()
                self.records[j]["command"] = cmd
                self.assertFalse(self.run_tape()["ok"])

    def test_invalid_layout(self):
        for key, val in [("nodes", 0), ("nodes", False), ("nodes", 33), ("nodes", (1 << 32) + 2),
                         ("axi_bytes", 127), ("dtcm_bytes", 98336), ("windows", 65),
                         ("window_bytes", N + 1), ("ddr_bytes", OUT + N - 1),
                         ("objects", [dict(offset=0, bytes=(1 << 30) + 1, writable=False)]),
                         ("objects", [dict(offset=0, bytes=(1 << 29) + 1, writable=True)]),
                         ("objects", [dict(offset=0, bytes=1, writable=0)]),
                         ("objects", LAYOUT["objects"] * 2), ("objects", [])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                replay.Cluster(LIB, dict(LAYOUT, **{key: val}), LOCAL)
        for local in [[LOCAL[0], dict(LOCAL[0], address=S + 4)], [dict(LOCAL[0], address=S + 98304)],
                      [dict(LOCAL[0], bytes=33)], [dict(LOCAL[0], allocated_bytes=31)],
                      [dict(LOCAL[0], address=X + N - 32), LOCAL[1]]]:
            with self.assertRaises(ValueError):
                replay.Cluster(LIB, LAYOUT, local)

    def test_external_peer_segment_and_quarantine(self):
        c = replay.Cluster(LIB, LAYOUT, LOCAL)
        self.addCleanup(c.close)
        for row in self.records[:8]:
            self.assertEqual(c.frame(bytes.fromhex(row["command"])).hex(), row["expected"])
        c.seed(BASE, DATA)
        c.frame(bytes.fromhex(self.records[9]["command"]))

        def ticket(action, commit=0, epoch=1, seq=1, slot=0, generation=1, size=N, node=0, load=1):
            return LIB.replay_ticket(c.handle, action, commit, epoch, seq, slot, generation, size, node, load)

        def segment(offset, size, slot=0, node=0, load=1):
            return LIB.replay_segment(c.handle, node, slot, load, offset, c.result, size)

        self.assertNotEqual(segment(0, 1), 0)
        for key, value in (("epoch", 2), ("seq", 0), ("slot", 1), ("generation", 0),
                           ("size", 0), ("size", N + 1), ("node", 1), ("load", 0), ("commit", 1)):
            self.assertNotEqual(ticket(0, **{key: value}), 0)
        self.assertEqual(ticket(0), 0)
        self.assertEqual(ticket(1), 0)
        self.assertNotEqual(ticket(1), 0)
        self.assertNotEqual(ticket(2, seq=2), 0)
        self.assertFalse(c.idle())
        with self.assertRaises(ValueError):
            c.frame(bytes.fromhex(self.records[11]["command"]))
        for key, value in (("slot", 1), ("node", 1), ("load", 0)):
            self.assertNotEqual(segment(0, 1, **{key: value}), 0)
        for off, size in ((0, 0), (1, 1), (0, N + 1), (N, 1)):
            self.assertNotEqual(segment(off, size), 0)
        self.assertEqual(segment(0, N - 1), 0)
        self.assertEqual(c.result[:N - 1], DATA[:-1])
        self.assertNotEqual(segment(0, 1), 0)
        self.assertEqual(segment(N - 1, 1), 0)
        self.assertEqual(c.result[0], DATA[-1:])
        self.assertEqual(ticket(2, commit=1), 0)
        self.assertTrue(c.idle())
        self.assertNotEqual(ticket(2, commit=1), 0)
        c.frame(bytes.fromhex(self.records[11]["command"]))
        self.assertEqual(ticket(1, generation=2, seq=2, load=0), 0)
        self.assertEqual(segment(0, N - 1, load=0), 0)
        self.assertNotEqual(ticket(2, commit=1, generation=2, seq=2, load=0), 0)
        self.assertFalse(c.idle())
        flush = bytes.fromhex(self.records[13]["command"])
        self.assertEqual(c.frame(flush), expected(128, 3, 0x82, code=11))
        with self.assertRaises(ValueError):
            c.observe(OUT, N)
        self.assertEqual(c.stats()["dma_commits"], 1)
        self.assertEqual(c.stats()["flush_bytes"], 0)

    def test_epoch_image_and_ownership(self):
        c = replay.Cluster(LIB, LAYOUT, LOCAL)
        self.addCleanup(c.close)

        def send(ep, seq, op, *args, epoch=1, code=0, detail=0):
            req = frame(ep, epoch, seq, [instruction(op, *args)])
            self.assertEqual(c.frame(req), expected(ep, seq, op, epoch, code, detail))

        def reject(ep, seq, op, *args, epoch=1):
            with self.assertRaises(ValueError):
                c.frame(frame(ep, epoch, seq, [instruction(op, *args)]))

        for ep in ENDPOINTS[:-1]:
            send(ep, 0, 2)
        with self.assertRaises(ValueError):
            c.seed(BASE, DATA)
        send(129, 0, 2)
        for at in (BASE + 1, OUT, BASE - 1, OUT - 1):
            with self.assertRaises(ValueError):
                c.seed(at, DATA)
        c.seed(BASE, DATA[:4])
        reject(128, 1, 0x80, 0, 1, 256, 1, 4)
        c.seed(BASE + 4, DATA[4:])
        with self.assertRaises(ValueError):
            c.seed(BASE, DATA[:4])
        self.assertTrue(c.idle())
        reject(2, 0, 2)
        reject(130, 0, 2)
        reject(0, 1, 0x13, X + N, 1, 0)
        reject(0, 1, 0x13, S, 5, 0)
        reject(0, 1, 0x12, X, S, 5)
        reject(0, 1, 0x10, X + N, 0, 1, 1)
        send(128, 1, 0x80, 0, 1, 256 + N, 1, 4, code=10, detail=256 + N)
        send(128, 2, 0x80, 0, 1, 254 + N, 1, 4, code=8, detail=254 + N)
        send(128, 3, 0x80, 0, 1, 256, 1, 4)
        send(128, 3, 0x80, 0, 1, 256, 1, 4)
        self.assertFalse(c.idle())
        send(1, 1, 0x10, X, 0, 1, 4, code=11)
        send(129, 1, 0x83, 0, 1, code=11)
        send(0, 1, 0x10, X, 0, 1, 4)
        send(0, 1, 0x10, X, 0, 1, 4)
        self.assertEqual(c.stats()["load_bytes"], 4)
        self.assertEqual(c.stats()["prefetch_bytes"], 4)
        send(128, 4, 0x81, 0, 1, 4, code=11)
        send(128, 5, 0x81, 0, 2, 4)
        send(0, 2, 0x11, X, 0, 2, 4)
        send(129, 2, 0x82, 0, 2, 256 + N, 1, 4, code=11)
        send(128, 6, 0x82, 0, 2, 256, 1, 4, code=8, detail=256)
        self.assertEqual(c.stats()["flush_bytes"], 0)
        send(128, 7, 0x82, 0, 2, 256 + N, 1, 4)
        send(128, 7, 0x82, 0, 2, 256 + N, 1, 4)
        self.assertEqual(c.stats()["flush_bytes"], 4)
        self.assertEqual(c.observe(OUT, 4), DATA[:4])
        for at, n in ((OUT, 5), (BASE, 1), (OUT - 1, 2), (OUT + N, 1)):
            with self.assertRaises(ValueError):
                c.observe(at, n)
        send(128, 8, 0x80, 0, 3, 256 + N, 1, 8, code=10, detail=260 + N)
        send(128, 0, 2, epoch=3)
        self.assertFalse(c.idle())
        reject(129, 0, 2, epoch=2)
        reject(0, 3, 0x10, X, 0, 3, 4)
        for ep in (0, 1, 129):
            send(ep, 0, 2, epoch=3)
        self.assertTrue(c.idle())
        send(128, 1, 0x80, 0, 1, 256 + N, 1, 4, epoch=3, code=10, detail=256 + N)
        send(128, 2, 0x80, 0, 1, 256, 1, 4, epoch=3)
        send(0, 1, 0x10, X, 0, 1, 4, epoch=3)
        self.assertTrue(c.idle())


if __name__ == "__main__":
    unittest.main()
