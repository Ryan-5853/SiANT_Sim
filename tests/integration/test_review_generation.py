"""Small fixtures for the archive manifest and the distinction between runs."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_generation as review
import generation_wire as wire
import generation_lab as lab
import generation_evidence as evidence


def stamp(n):
    return sha256(bytes([n])).hexdigest()


def selection():
    base = dict(key="canonical-w4a8", schedule="paired", rx=2)
    return dict(schema="siant-hal-review-plan-v1", revision=review.REVISION,
                segments=[dict(base, spans=[[127, 2], [0, 16], [496, 16]])],
                sessions=[dict(base, session="steady4x", origin_sha256=stamp(2),
                               peer="steady4c", peer_origin_sha256=stamp(3))])


class TestInventory(unittest.TestCase):
    def test_selection(self):
        data = selection()
        groups = review.plan(data)
        self.assertEqual(list(groups), [("canonical-w4a8", "paired")])
        first, second = groups["canonical-w4a8", "paired"]
        self.assertEqual(first[2]["spans"], [(0, 16), (127, 2), (496, 16)])
        self.assertEqual(second[0], "continuous")
        for path, bad in [(("revision",), "main"), (("segments", 0, "rx"), False),
                          (("segments", 0, "spans"), []), (("segments", 0, "spans"), [[0, 16], [0, 16]]),
                          (("segments", 0, "spans"), [[1, 17]]), (("segments", 0, "spans"), [[511, 2]]),
                          (("segments", 0, "spans"), [[False, 1]]), (("segments", 0, "spans"), [[1, 1.0]]),
                          (("sessions", 0, "peer"), "steady4x"), (("sessions", 0, "session"), "../peer"),
                          (("sessions", 0, "peer_origin_sha256"), None), (("sessions", 0, "key"), "tiny")]:
            copy = deepcopy(data)
            target = copy
            for item in path[:-1]:
                target = target[item]
            target[path[-1]] = bad
            with self.subTest(key=path, value=bad), self.assertRaises(ValueError):
                review.plan(copy)
        data["sessions"] *= 2
        with self.assertRaisesRegex(ValueError, "repeated"):
            review.plan(data)
        data.update(segments=[], sessions=[])
        with self.assertRaisesRegex(ValueError, "empty"):
            review.plan(data)

    def test_digest_and_scope(self):
        source = dict(image_sha256=stamp(1), steps=[dict(sha256=stamp(i % 256)) for i in range(512)])
        old = dict(schedule="paired", steps=[dict(batches=17)]*512)
        images = {"2": dict(elf_sha256=stamp(2))}
        def row(kind, start, count, meta, frames):
            return review.source_record(source, old, images, 2, "canonical-w4a8", start, count, kind,
                                        stamp(5), meta, frames, count*17, count*7)

        sample = row("segment", 127, 2, stamp(4), 900)
        expected = sha256(sha256(bytes([127])).digest()+sha256(bytes([128])).digest()).hexdigest()
        self.assertEqual((sample["first"], sample["last"], sample["steps_sha256"]), (127, 128, expected))
        for incorrect in [("continuous", 0, 16, None, 0), ("continuous", 0, 512, stamp(4), 0),
                          ("segment", 0, 512, stamp(4), 0), ("segment", 0, 1, None, 0),
                          ("segment", 129, 1, stamp(4), 900), ("segment", 128, 2, stamp(4), 1800)]:
            with self.subTest(invalid=incorrect), self.assertRaises(ValueError):
                row(*incorrect)
        self.assertIsNone(row("continuous", 0, 512, None, 0)["restore_sha256"])
        self.assertEqual(row("segment", 0, 1, stamp(4), 0)["kind"], "segment")

    def test_seams(self):
        def part(i):
            return dict(past=480+i*16, count=16, metadata_sha256=stamp(i), initial_kv_sha256={"K": stamp(i)},
                        next_metadata_sha256=stamp(i+1) if i == 0 else None, final_kv_sha256={"K": stamp(i+1)})

        review.merged_history([part(0), part(1)])
        for change in (dict(metadata_sha256=stamp(3)), dict(initial_kv_sha256={"K": stamp(2)}),
                       dict(next_metadata_sha256=stamp(0))):
            with self.subTest(field=list(change)), self.assertRaises(ValueError):
                review.merged_history([part(0), dict(part(1), **change)])

    def test_no_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"review.json"
            first = review.publish(out, {"sample": 7})
            with self.assertRaises(FileExistsError):
                review.publish(out, {"sample": 8})
            self.assertEqual(first, sha256(out.read_bytes()).hexdigest())
            self.assertEqual(review.acc.read_document(out), {"sample": 7})


class PortableReports(unittest.TestCase):
    def test_kv_and_binary_identity(self):
        book = evidence.Reports(None, None)
        name = "canonical-w4a8"
        full = dict(input_ids=[504]*512, image_sha256=stamp(2), steps=[dict(sha256=stamp(3))]*512)
        empty = dict.fromkeys(evidence.ref.MATRICES, evidence.live.EMPTY)
        next_kv = dict.fromkeys(evidence.ref.MATRICES, stamp(4))
        doc = dict(checkpoints_sha256=stamp(3), initial_kv_sha256=empty, final_kv_sha256=next_kv,
                   next_metadata_sha256=evidence.metadata(name, full, 1, next_kv))
        info = book.check_block(doc, name, full, 0, 1)
        self.assertEqual(info["input_sha256"], evidence.metadata(name, full, 0, empty))
        for edit in (dict(checkpoints_sha256=stamp(1)), dict(final_kv_sha256=empty),
                     dict(initial_kv_sha256=next_kv), dict(next_metadata_sha256=None)):
            with self.assertRaises(ValueError):
                book.check_block(dict(doc, **edit), name, full, 0, 1)
        last = dict(doc, initial_kv_sha256=next_kv, next_metadata_sha256=None)
        self.assertIsNone(book.check_block(last, name, full, 511, 1)["next_sha256"])
        with self.assertRaises(ValueError):
            evidence.metadata(name, full, 0, next_kv)
        with self.assertRaises(ValueError):
            evidence.metadata(name, full, 1, {"keys.bin": stamp(3)})
        with self.assertRaisesRegex(ValueError, "one-step"):
            evidence.Reports(None, None).check_block(dict(doc, checkpoints_sha256=stamp(8)), name, full, 0, 1)

    def test_plan_receipt(self):
        name = "canonical-w4a8"
        old = dict(schedule="paired", image_sha256=stamp(1), layout_sha256=stamp(2), input_ids=[504, 3575])
        page = dict(past=0, count=2, traffic={}, sequences={}, requests_sha256=stamp(3), replies_sha256=stamp(4))
        expected = dict(image_sha256=stamp(1), layout_sha256=stamp(2), pages=[page],
                        inputs_sha256=evidence.ref.digest(evidence.ref.encode([504, 3575])))
        receipt = wire.Replay(Path("/local"))
        receipt.planners["resume"] = stamp(5)
        receipt.traces[name+"/paired/resume/0/2/0"] = expected
        raw = receipt.receipt({})
        pin = raw["review_sha256"]
        with self.assertRaises(ValueError):
            evidence.Receipts(raw, stamp(1))
        proof = evidence.Receipts(raw, pin)
        with self.assertRaisesRegex(ValueError, "extra wire"):
            proof.finish()
        self.assertEqual(proof.match(old, name, 0, 2), [page])
        proof.finish()
        with self.assertRaisesRegex(ValueError, "wire inputs"):
            proof.match(dict(old, input_ids=[504, 999]), name, 0, 2)
        page.update(count=1)
        with self.assertRaisesRegex(ValueError, "boundaries"):
            proof.match(old, name, 0, 2)

    def test_only_copy_requested_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"session").mkdir()
            destination = root/"portable"
            book = evidence.Reports(None, root, destination)
            document = dict(role="c", hardware_verified=False)
            path = root/"session/report.json"
            pin = review.publish(path, document)
            (root/"session/weights.bin").write_bytes(b"unrelated")
            for _ in range(2):
                self.assertEqual(book.read("sessions", "session", "report.json"), (document, pin))
            self.assertEqual(book.files, {"sessions/session/report.json": pin})
            self.assertEqual([f.name for f in destination.rglob("*") if f.is_file()], ["report.json"])
            path.write_bytes(evidence.ref.encode(dict(document, role="M7")))
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                book.read("sessions", "session", "report.json")
            (root/"other").symlink_to(root/"session", target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "direct report"):
                book.read("sessions", "other", "report.json")


class ReconstructedTraffic(unittest.TestCase):
    # ISA §7.1, literal FILL vector. Neither the firmware nor the controller
    # generates the expected success response in these tests.
    fill = bytes.fromhex(
        "5341 0001 0100 0100 01000000 01000000 13000000 00000001 20000000 a5000000 "
        "00000000 00000000 00000000 00000000 c3f1e49f")
    ok = bytes.fromhex(
        "5341 0001 8100 0100 01000000 01000000 0000ffff 01000000 00000000 00000000 "
        "00000000 00000000 00000000 00000000 554b9f27")

    def test_isa(self):
        seq = dict.fromkeys(wire.ROUTES, 0)
        broken = bytearray(self.fill)
        broken[28] ^= 1
        with self.assertRaisesRegex(ValueError, "CRC"):
            wire.reply(broken, seq)
        self.assertEqual(seq[0], 0)
        self.assertEqual(wire.reply(self.fill, seq), self.ok)
        with self.assertRaisesRegex(ValueError, "sequence"):
            wire.reply(self.fill, seq)
        self.assertEqual(seq[0], 1)
        report = wire.opening(wire.Ledger())
        self.assertEqual((report["frames"], report["request_bytes"], report["reply_bytes"]), (16, 832, 832))

    def test_lengths_and_routes(self):
        seq = dict.fromkeys(wire.ROUTES, 0)
        block = self.fill[16:48]
        def packet(ep, count, opcode=19):
            msg = bytearray(self.fill[:16]+block*count)
            msg[5:7] = bytes((ep, count))
            if count:
                msg[16] = opcode
            return wire.frame(msg)

        for item in (packet(0, 0), packet(0, 17), packet(4, 1), packet(128, 2, 128),
                     packet(0, 1, 2), packet(128, 1), packet(3, 1, 129)):
            with self.subTest(frame=item[:20].hex()), self.assertRaises(ValueError):
                wire.reply(item, seq)
        self.assertEqual(sum(seq.values()), 0)
        raw = wire.reply(packet(0, 16), seq)
        self.assertEqual((len(raw), raw[20:24]), (52, b"\x10\0\0\0"))
        self.assertEqual(len(wire.reply(packet(128, 1, 128), seq)), 52)

    def test_line_limits(self):
        for line in (b"", b"x"*1066+b"\n", b"ff", self.fill.hex().encode()+b"0000\n", b"0\n"):
            with self.subTest(size=len(line)), self.assertRaises(ValueError):
                wire.frames(BytesIO(line), 1, {0: 0}, wire.Ledger(), wire.Ledger())
        for line in (b'{"stream":0,"stream":1}\n', b"{}\n", b'{"stream":"ready"}', b"x"*65536+b"\n"):
            with self.subTest(size=len(line)), self.assertRaises(ValueError):
                wire.marker(BytesIO(line))

    def test_transcript_binding(self):
        total = wire.Ledger()
        boot = wire.opening(total)
        page = wire.Ledger()
        wire.frames(BytesIO(self.fill.hex().encode()+b"\n"), 1, {0: 0}, page, total)
        phases = dict(startup=boot, decode=page.phase())
        expected = dict(past=0, count=1, traffic=phases, requests_sha256=total.tx.hexdigest(),
                        replies_sha256=total.rx.hexdigest(), sequences={"0": 1})
        report = dict(schema="siant-fw-steady-snapshot-v1", past=0, count=1, traffic=phases,
                      cumulative={k: expected[k] for k in ("sequences", "requests_sha256", "replies_sha256")})
        wire.compare(expected, report)
        for path, value in [
                (("count",), True), (("traffic", "decode", "request_sha256"), stamp(1)),
                (("traffic", "startup", "replies_sha256"), stamp(1)),
                (("traffic", "decode", "frames"), True), (("cumulative", "sequences", "0"), 0),
                (("cumulative", "replies_sha256"), stamp(1)), (("cumulative", "requests_sha256"), stamp(1)),
                (("schema",), "siant-fw-resume-v1")]:
            copy = deepcopy(report)
            field = copy
            for k in path[:-1]:
                field = field[k]
            field[path[-1]] = value
            with self.subTest(target=path), self.assertRaises(ValueError):
                wire.compare(expected, copy)


class BoundedLab(unittest.TestCase):
    def test_grid(self):
        self.assertEqual(lab.intervals(None, "edges"), ((0, 1), (127, 2), (255, 2), (383, 2), (510, 2)))
        pairs = lab.intervals(None, "blocks")
        self.assertEqual([i for p, n in pairs for i in range(p, p+n)], list(range(512)))
        self.assertEqual(lab.intervals(["127+2", "0+1"], None), ((0, 1), (127, 2)))
        for bad in ([], ["0+0"], ["-1+1"], ["1-1"], ["511+2"], ["00+1"], ["3+17"],
                    ["12+1", "12+1"], ["12+1\n"], ["1+1", "512+1"], ["../+1"]):
            with self.subTest(span=bad), self.assertRaises(ValueError):
                lab.intervals(bad, None)

    def test_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def scan(*backends, reuse=False, read=False):
                return lab.inventory(root, "canonical-w8a8", "paired", backends, [(0, 1)], reuse, read)
            with self.assertRaises(ValueError):
                scan("c", read=True)
            self.assertEqual(list(root.iterdir()), [])
            for bad in ((), ("c", "c"), ("rx1",), ("rx0",)):
                with self.assertRaises(ValueError):
                    scan(*bad)
            path, reused = scan("c")["c"][0, 1]
            self.assertFalse(reused)
            path.mkdir()
            with self.assertRaises(ValueError):
                scan("c")
            self.assertEqual(scan("c", read=True)["c"][0, 1], (path, True))
            other = scan("rx2")
            self.assertEqual(list(other), ["c", "rx2"])
            target, reused = other["rx2"][0, 1]
            self.assertFalse(reused)
            target.symlink_to(path, target_is_directory=True)
            for mode in (dict(reuse=True), dict(read=True)):
                with self.assertRaises(ValueError):
                    scan("rx2", **mode)
            self.assertEqual(list(path.iterdir()), [])

    def test_separate_peripherals(self):
        data = selection()
        segment = data["segments"][0]
        for mode in ("pages", "audit", "hooks"):
            segment.update(mmio=mode)
            rows = review.plan(data)["canonical-w4a8", "paired"]
            self.assertEqual(rows[0][2]["mmio"], mode)
            self.assertNotIn("mmio", rows[1][2])
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                args = root, "canonical-w4a8", "paired"
                with self.assertRaises(ValueError):
                    review.path_for(*args, "rx2", "fast")
                if mode != "hooks":
                    with self.assertRaises(ValueError):
                        lab.inventory(*args, ["c"], [(0, 1)], False, False, mode)
                paths = lab.inventory(*args, ["c", "rx2"], [(0, 1)], False, False, mode)
                self.assertEqual(paths["c"][0, 1][0].parent.name, "canonical-w4a8-paired-c")
                suffix = "" if mode == "hooks" else "-"+mode
                self.assertEqual(paths["rx2"][0, 1][0].parent.name, "canonical-w4a8-paired-rx2"+suffix)
        for bad in (None, True, "fast", 0):
            segment.update(mmio=bad)
            with self.assertRaises(ValueError):
                review.plan(data)
        segment.update(mmio="pages")
        data["segments"].append(dict(segment, mmio="audit", spans=[[32, 16]]))
        with self.assertRaisesRegex(ValueError, "repeated"):
            review.plan(data)
        data["segments"].pop()
        data["sessions"][0].update(mmio="pages")
        with self.assertRaisesRegex(ValueError, "unexpected run"):
            review.plan(data)

    def test_lab_assets(self):
        for key in review.ref.NAMES:
            paths = lab.assets(Path("/local"), key)
            self.assertEqual(paths["manifest"].parts[-2:], (key.split("-")[-1], "manifest.json"))
            self.assertEqual(paths["validation"].parts[-3:], (key, "full", "validation.json"))
            self.assertEqual(lab.options(paths, "driver", "c"), dict(mode="c", driver="driver"))
            for rx in (0, 2):
                opts = lab.options(paths, None, f"rx{rx}")
                self.assertEqual((opts["mode"], opts["rx"]), ("hal", rx))
                self.assertNotIn("driver", opts)

    def test_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for item in ["error", "direct", "dangling"]:
                if item == "error":
                    (root/item).write_bytes(b"not a folder")
                else:
                    (root/item).symlink_to(root if item == "direct" else root/"missing", target_is_directory=True)
                with self.assertRaises(ValueError):
                    lab.directory(root/item, True)


if __name__ == "__main__":
    unittest.main()
