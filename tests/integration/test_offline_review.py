#!/usr/bin/env python3
"""Exercise the small offline review, including rollback and incorrect provenance."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[2]/"tools/review"
sys.path.insert(0, str(HERE))
import collect
import render


INFO = dict(revision="a"*40, hal="b"*64, wire="c"*64, preview=True,
            timing="4bb19551c3552e601a6f1d90fb9b2e3c1e4c6b79e9ed950592a55e9b1727493a")


class Sources(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.item = self.root/"abc/one.json"
        collect.write_new(self.item, b'{"ok":true}\n')

    def test_metadata(self):
        pins = render.pinned_inputs(INFO)
        self.assertEqual(pins["d9387a0/wire.json"], INFO["wire"])
        self.assertEqual(pins["d9387a0/review.json"], INFO["hal"])
        for key, value in (("revision", "0"), ("wire", "a"*63), ("timing", "f"*64),
                           ("hal", "A"*64), ("extra", True), ("preview", 1)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                render.pinned_inputs(dict(INFO, **{key: value}))

    def test_list(self):
        for name in ("../bad", "abc/../bad", "/absolute", "d9387a0/other", "abc//name"):
            (self.root/"inputs.sha256").write_text("b"*64+"  "+name+"\n")
            with self.subTest(name=name), patch.object(render, "ROOT", self.root), self.assertRaises(ValueError):
                render.pinned_inputs(INFO)
        (self.root/"inputs.sha256").write_text(("b"*64+"  abc/one.json\n")*2)
        with patch.object(render, "ROOT", self.root), self.assertRaises(ValueError):
            render.pinned_inputs(INFO)

    def test_same_bytes(self):
        pins = {"abc/one.json": render.sha(self.item.read_bytes())}
        with patch.object(render, "pinned_inputs", return_value=pins):
            reader = render.Sources(self.root, INFO)
            with self.assertRaisesRegex(ValueError, "unused review inputs"):
                reader.finish()
            with self.assertRaisesRegex(ValueError, "unlisted review input"):
                reader.read(self.root/"abc/unlisted.json")
            self.assertEqual(reader.read(self.item), self.item.read_bytes())
            reader.finish()
            self.item.write_bytes(self.item.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError, "changed review input"):
                reader.read(self.item)

    def test_failed_collection_resets_sources(self):
        with self.assertRaises(ValueError):
            render.collect(self.root, INFO)
        self.assertIsNone(render.ACTIVE.get())
        self.assertTrue(render.read(self.item)["ok"])

    def test_json_embedding(self):
        hostile = {"note": "</script>\n<em>内联</em>"}
        with patch.object(render, "collect", return_value=hostile):
            out = render.render(None, None, "@@DATA@@")
            self.assertNotIn(b"<", out)
            self.assertEqual(json.loads(out), hostile)
            for template in ("", "@@DATA@@@@DATA@@"):
                with self.assertRaises(ValueError):
                    render.render(None, None, template)

    @unittest.skipUnless(sys.platform == "linux", "Linux exclusive publication")
    def test_exclusive(self):
        stage, dest = self.root/"new", self.root/"existing"
        stage.mkdir()
        dest.mkdir()
        with self.assertRaises(FileExistsError):
            collect.publish(stage, dest)
        self.assertTrue(stage.is_dir() and dest.is_dir())
        with self.assertRaises(FileExistsError):
            collect.write_new(self.item, b"overwritten")
        self.assertTrue(render.read(self.item)["ok"])

    @unittest.skipUnless(sys.platform == "linux", "Linux staging")
    def test_failed_export(self):
        folder = self.root/"runs/d9387a0"
        index = dict(schema="siant-generation-evidence-v1", timed=False, hardware_verified=False,
                     deployable=False, raw_checkpoints_included=False, raw_kv_included=False,
                     review_sha256=INFO["hal"], wire_sha256=INFO["wire"])
        raw = json.dumps(index).encode()
        collect.write_new(folder/"index.json", raw)
        args = argparse.Namespace(runs=self.root/"runs", generation=None, index_sha256=render.sha(raw),
                                  output=self.root/"report", revision=INFO["revision"], preview=True)
        def fail(*items):
            collect.write_new(items[-1]/"partial", b"incomplete")
            raise OSError("interrupted")
        with patch.object(collect, "copy_inputs", side_effect=fail), self.assertRaisesRegex(OSError, "interrupted"):
            collect.assemble(args)
        self.assertFalse(args.output.exists())
        self.assertFalse(list(self.root.glob(".siant-review-*")))
        self.assertEqual((folder/"index.json").read_bytes(), raw)


    def test_layer_edges(self):
        def channels(data):
            import struct
            return {key: {"first_f32le": struct.pack("<f", data.get(key, 0.)).hex()}
                    for key in render.LAYER_WIDTHS}
        inputs = dict(embedding=1., o=2., h=3., silu=-2., up=4., product=-8., down=-5., x=-2.)
        self.assertEqual(render.validate_layer_edge(channels(inputs), "first_f32le")["x"], -2.)
        for field in ["x", "product", "h", "o", "embedding", "down", "up", "silu"]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                render.validate_layer_edge(channels({**inputs, field: 0.}), "first_f32le")
        with self.assertRaises(ValueError):
            render.validate_layer_edge(channels({"x": -0.}), "first_f32le")
        with self.assertRaises(ValueError):
            render.validate_layer_edge(channels({"heads": float("inf")}), "first_f32le")

    def test_all_queries(self):
        ids = list(range(512))
        old = dict(precision="w4a8", weights_sha256="w", manifest_sha256="m", trajectory_sha256="t",
                   input_ids_sha256="i", probe_stdin_sha256="stdin", probe_stdout_sha256="stdout",
                   rows_sha256={}, batches=74496, att_steps=11520, att_ends=4608,
                   selections=[{"blocks": [dict(node_batches=[117, 123, 129])]}])
        rows = [dict(position=i, input_id=i, batches=132+9*(i//128), att_steps=9*(i//128+1),
                     att_ends=9, max_abs_ordered=0., sha256=render.sha(str(i).encode())) for i in ids]
        aggregate = render.sha(b"".join(bytes.fromhex(r["sha256"]) for r in rows))
        full = dict(old, checked_heads=4608, checked_states=11520, checked_binary32=1972736,
                    four_stdout_sha256="stdout", fp64_samples=old["selections"],
                    positions=rows, positions_sha256=aggregate)
        result = render.all_queries(full, old, ids)
        self.assertEqual(result[384], [159, 36, rows[384]["sha256"]])
        for obj, key, value in [
            (rows[0], "position", 1), (rows[255], "input_id", 254), (rows[384], "att_steps", 27),
            (rows[4], "att_ends", 8), (rows[383], "batches", 159), (rows[508], "max_abs_ordered", 1e-21),
            (rows[3], "sha256", rows[4]["sha256"]), (full, "four_stdout_sha256", "other"),
            (full, "positions", rows[:-1]), (full, "fp64_samples", []), (full, "checked_heads", 36),
            (full, "checked_binary32", 1972735), (full, "trajectory_sha256", "mismatch"),
            (old["selections"][0]["blocks"][0], "node_batches", [117, 124, 129]),
        ]:
            with self.subTest(key=key), patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                render.all_queries(full, old, ids)


if __name__ == "__main__":
    unittest.main()
