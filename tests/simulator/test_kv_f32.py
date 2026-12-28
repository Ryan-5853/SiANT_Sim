"""Fast F32 controls, without any archived images or real payloads."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kv_f32 as f

kv = f.kv


def prefix(full, prefixes, past):
    body = {"image_sha256": full["image_sha256"], "input_id": full["input_ids"][past],
            "name": "canonical-f32", "past": past, "schema": "siant-kv-prefix-v1",
            "sha256": prefixes[past]}
    data = (json.dumps(body, sort_keys=True, indent=2)+"\n").encode("ascii")
    return hashlib.sha256(data).hexdigest()


class Scope(unittest.TestCase):
    def test_segments(self):
        plan, review = dict(sessions=[], segments=[]), dict(runs=[])
        for schedule, rx, mode in f.ROUTES:
            spans = [[0, 1], [127, 2], [255, 2], [383, 2], [510, 2]]
            if schedule == "paired" and rx == 2:
                spans.extend([start, 16] for start in range(0, 512, 16))
            group = dict(key=f.NAME, rx=rx, schedule=schedule, spans=sorted(spans))
            if mode == "pages":
                group["mmio"] = mode
            plan["segments"].append(group)
            for p, n in spans:
                review["runs"].append(dict(key=f.NAME, schedule=schedule, rx=rx, mmio=mode,
                                           kind="segment", first=p, last=p+n-1))
        rows = f.selected(plan, review)
        self.assertEqual((len(rows), sum(r["last"]-r["first"]+1 for r in rows)), (52, 548))
        plan["sessions"].append(dict(key=f.NAME))
        with self.assertRaisesRegex(ValueError, "unexpected F32 session"):
            f.selected(plan, review)
        plan["sessions"].clear()
        for mutation, why in ((dict(kind="continuous"), "kind"), (dict(rx=False), "coverage"),
                              (dict(last=1), "coverage"), (dict(schedule="pipeline"), "coverage")):
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, why):
                f.selected(plan, dict(runs=[{**rows[0], **mutation}]+rows[1:]))
        for altered in (rows[1:], [rows[1]]+rows[1:]):
            with self.assertRaisesRegex(ValueError, "coverage"):
                f.selected(plan, dict(runs=altered))

    def test_prefix_end(self):
        full = dict(input_ids=list(range(512)), image_sha256="a"*64)
        prefixes = {511: {"keys.bin": "1"*64, "values.bin": "2"*64}}
        self.assertEqual(f.prefix_hash(full, prefixes, 511), prefix(full, prefixes, 511))
        self.assertIsNone(f.prefix_hash(full, prefixes, 512))
        for past in (-1, False, 512.0, 513):
            with self.assertRaisesRegex(ValueError, "boundary"):
                f.prefix_hash(full, prefixes, past)

    def test_layer_order(self):
        rows = [dict(layer=i, h=bytes([2*i]).hex()*32, x=bytes([2*i+1]).hex()*32) for i in range(30)]
        expected = hashlib.sha256(b"".join(bytes([i])*32 for i in range(60))).hexdigest()
        self.assertEqual(f.residual_pairs(rows), expected)
        for values in (rows[:-1], rows[::-1]):
            with self.assertRaisesRegex(ValueError, "layer order"):
                f.residual_pairs(values)

    def test_no_overwrite_or_bad_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp)/"keep"
            existing.write_bytes(b"existing")
            base = [sys.executable, "-IBS", f.__file__, "--runs", tmp, "--resume", tmp, "--runtime", tmp,
                    "--index", str(existing)]
            for options, message in ((["--output", str(existing)], "already exists"), ([], "SHA")):
                proc = subprocess.run(base+options, capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, 2)
                self.assertIn(message, proc.stderr)
                self.assertEqual(proc.stdout, "")
            self.assertEqual(existing.read_bytes(), b"existing")


class Segment(unittest.TestCase):
    """Small independent 127 to 128 transition with distinct K and V, two reports and one readback."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.name = "cases/canonical-f32-paired-rx2-pages/127-02/report.json"
        self.peer = "cases/canonical-f32-paired-c/127-02/report.json"
        self.file = (self.root/self.name).with_name("checkpoints.bin")
        self.file.parent.mkdir(parents=True)
        (self.root/self.peer).parent.mkdir(parents=True)
        self.full = dict(input_ids=list(range(512)), image_sha256="a"*64)
        self.prefixes = {n: {"keys.bin": f"{n:064x}", "values.bin": f"{n+1:064x}"} for n in (127, 129)}

        class VirtualPool:
            def __init__(self, field):
                self.field = field

            def __getitem__(self, part):
                pos = part.start//256 % 512
                return bytes([pos-127+2*self.field])*256

        self.pools = [VirtualPool(0), VirtualPool(1)]
        raw = bytearray()
        steps = []
        for pos, n in ((127, 18252), (128, 18522)):
            pair = bytes([pos-127])*256 + bytes([pos-125])*256
            blob = (bytes(4608)+pair*3+bytes([pos])*6912)*30 + bytes(196608)
            raw.extend(blob)
            steps.append(dict(position=pos, input_id=pos, top1=pos+1, batches=n,
                              logits_sha256=kv.sha(blob[-196608:]), sha256=kv.sha(blob)))
        self.file.write_bytes(raw)
        self.host = dict(steps=[None]*127+steps, layout_sha256="b"*64)
        initial = prefix(self.full, self.prefixes, 127)
        self.row = dict(schedule="paired", rx=2, mmio="pages", first=127, last=128,
                        image_sha256="a"*64, elf_sha256="c"*64, restore_sha256=initial,
                        restore_frames=900, workload_batches=36774, mcu_frames=100,
                        steps_sha256=kv.sha(b"".join(bytes.fromhex(s["sha256"]) for s in steps)))
        self.hal = dict(name=f.NAME, schema="siant-fw-resume-v1", mode="hal", ok=True, model="smollm2",
                        precision="f32", schedule="paired", norm_policy="stream", rx=2, mmio=dict(mode="pages"),
                        external_access=False, physical_protocol=None, hardware_verified=False, deployable=False,
                        startup=False, sampling="host_greedy_cluster_ddr_f32le", past=127, count=2,
                        input_id=127, input_ids=[127, 128], generated_ids=[128, 129], steps=steps,
                        image_sha256="a"*64, layout_sha256="b"*64, metadata_sha256=initial,
                        next_metadata_sha256=prefix(self.full, self.prefixes, 129),
                        initial_kv_sha256=self.prefixes[127], final_kv_sha256=self.prefixes[129],
                        header=dict(uart_rx_stream=2, firmware="test_only", elf_sha256="c"*64,
                                    startup=False, external_access=False, hardware_verified=False),
                        requests_sha256="d"*64, replies_sha256="e"*64, checkpoints_sha256=kv.sha(raw),
                        traffic=dict(restore=dict(frames=900), decode=dict(frames=36774, mcu_frames=100)))

    def exercise(self, peer=None):
        # Re-sign the synthetic files so the semantic checks actually run.
        c = dict(self.hal, mode="c", rx=None)
        if peer:
            c.update(peer)
        pins = {}
        for rel, doc in ((self.name, self.hal), (self.peer, c)):
            data = kv.canonical(doc)
            (self.root/rel).write_bytes(data)
            pins[rel] = kv.sha(data)
        self.row["report_sha256"] = pins[self.name]
        return f.segment(self.root, pins, self.row, self.host, self.full, self.pools, self.prefixes)

    def test_crossing(self):
        result = self.exercise()
        self.assertEqual([result[k] for k in ("first", "last", "rx")], [127, 128, 2])
        self.assertEqual(result["checkpoints_sha256"], kv.sha(self.file.read_bytes()))
        with self.assertRaisesRegex(ValueError, "C peer replies"):
            self.exercise(dict(replies_sha256="f"*64))
        self.hal["metadata_sha256"] = self.hal["next_metadata_sha256"]
        with self.assertRaisesRegex(ValueError, "metadata_sha256"):
            self.exercise()

    def test_bad_feedback_and_restore(self):
        self.hal["generated_ids"] = [128]
        with self.assertRaisesRegex(ValueError, "generated_ids"):
            self.exercise()
        self.hal["generated_ids"] = [128, 129]
        self.hal["traffic"]["restore"]["frames"] = 0
        with self.assertRaisesRegex(ValueError, "restore"):
            self.exercise()

    def test_last_row_corruption(self):
        raw = self.file.read_bytes()
        for pos, message in ((588288+4608, "p=128 KV layer=0 head=0 field=K"),
                             (-196609, "p=128 checkpoint"), (-1, "p=128 logits")):
            with self.subTest(offset=pos):
                altered = bytearray(raw)
                altered[pos] ^= 1
                self.file.write_bytes(altered)
                with self.assertRaisesRegex(ValueError, message):
                    self.exercise()
        self.file.write_bytes(raw[:-1])
        with self.assertRaisesRegex(ValueError, "extent"):
            self.exercise()


if __name__ == "__main__":
    unittest.main()
