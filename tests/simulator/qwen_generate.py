"""End-to-end bounded Qwen generation with sparse, locally generated weights."""
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from qwen_bounded import audit, read

CLI = Path(sys.argv.pop(1)).resolve()
ROOT = Path(sys.argv.pop(1)).resolve()
REFERENCE = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(CLI.parent))
from siant_qwen import MODEL, REVISION
from siant_qwen_layer import VOCAB, digest, layer_shapes


def synthetic_weights(root):
    # Retain official dimensions and the full vocabulary without a download.
    # Sparse zero projections preserve the residual. Rows 7 and 8 of the
    # tied table are equal, 248044 is orthogonal and 248319 is a weaker 7.
    root.mkdir()
    for i in range(25):
        kind = "lm_head" if i == 24 else "full_attention" if i % 4 == 3 else "linear_attention"
        folder = root / ("head" if i == 24 else f"layer-{i}")
        folder.mkdir()
        image = folder / ("head.bin" if i == 24 else "layer.bin")
        table = []
        cursor = 0
        with image.open("xb") as dst:
            def field(name, shape, bits):
                nonlocal cursor
                dtype = "f32" if bits == 32 else f"i{bits}"
                length = math.prod(shape) * bits // 8
                table.append(dict(name=name, dtype=dtype, bytes=length, shape=shape, offset=cursor))
                if name.endswith(".scale"):
                    dst.seek(cursor)
                    dst.write(struct.pack("<f", 1) * shape[0])
                if name == "model.embed_tokens.weight":
                    for token, index, code in ((7, 0, 127), (8, 0, 127), (248044, 1, 127),
                                               (VOCAB - 1, 0, 1)):
                        dst.seek(cursor + token * 1024 + index)
                        dst.write(bytes([code]))
                cursor += length

            for key, dims in layer_shapes(kind, 1):
                if len(dims) == 2 and key.endswith(".weight"):
                    field(key, dims, 8 if i == 24 else 4)
                    field(key + ".scale", [dims[0]], 32)
                else:
                    field(key, dims, 32)
            dst.truncate(cursor)
        with image.open("rb") as src:
            spec = dict(model_id=MODEL, revision=REVISION, schema_version="0.1",
                        layer_type=kind, layer_index=i, byte_order="little", precision="w4a8",
                        image=dict(file=image.name, bytes=cursor, sha256=digest(src)),
                        positions=1, tensors=list(reversed(table)))
        # No oracle IDs, reference logits or real checkpoint participate.
        (folder / "manifest.json").write_text(json.dumps(spec), encoding="utf-8")


class Generation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Qwen generation ", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.index = 0

    def run_cli(self, *args, output=None, code=0):
        self.index += 1
        folder = output or self.temp / f"case {self.index}"
        p = subprocess.run([CLI, "--stack", self.root, "--output", folder, *args],
                           cwd=self.temp, text=True, capture_output=True, timeout=1800)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        if code:
            return p.stderr
        report = audit(folder).result
        self.assertIsNone(report["numeric_valid"])
        self.assertFalse(report["numeric_checked"])
        self.assertEqual(report["positions"], report["commits"])
        self.assertEqual(report["host_logits_read_bytes"], report["positions"] * VOCAB * 4)
        self.assertEqual(report["input_ids"], report["prompt_ids"] + report["generated_ids"][:-1])
        if report["max_new_tokens"]:
            self.assertEqual(report["generated_ids"], report["top1"][len(report["prompt_ids"]) - 1:])
        return folder, report

    def grouped(self, baseline, original, *args):
        directory, group = self.run_cli(*args, "--projection=group")
        self.assertEqual(original["projection"], "tile")
        self.assertEqual(group["projection"], "group")
        self.assertEqual(original["projection_groups"], original["projection_tiles"])
        self.assertLess(group["projection_groups"], original["projection_groups"])
        self.assertEqual(group["max_projection_group_rows"], 6144)
        for key in ("status", "precision", "input_ids", "generated_ids", "top1", "positions",
                    "attempts", "aborted", "aborted_tensor_bytes", "rollback_verified",
                    "projection_tiles", "projection_macs", "ddr_read_bytes", "ddr_write_bytes",
                    "axi_reserved_bytes", "dtcm_reserved_bytes", "layout_sha256", "logits_sha256"):
            self.assertEqual(group[key], original[key], key)
        self.assertEqual((directory / "layout.json").read_bytes(), (baseline / "layout.json").read_bytes())
        self.assertTrue((directory / "logits.bin").read_bytes() == (baseline / "logits.bin").read_bytes())
        # One saved scale fetch and one saved result store per avoided
        # group. These tests use 64 KiB windows, so no transfer splits.
        saved = original["projection_groups"] - group["projection_groups"]
        for key, factor in (("requests", 5), ("replies", 5), ("dma_locks_checked", 2),
                            ("flush_visibility_checked", 1), ("request_bytes", 260),
                            ("response_bytes", 260)):
            self.assertEqual(original["device"][key] - group["device"][key], factor * saved, key)

    def cancellation(self):
        if sys.platform != "linux":
            return
        import signal
        helper = Path(__file__).resolve().with_name("qwen_cancel.py")
        for mode in ("before", "spawn", "waiting", "after", "published", "conflict"):
            with self.subTest(signal_at=mode):
                cwd = self.temp / mode
                cwd.mkdir()
                result = subprocess.run([sys.executable, "-B", helper, CLI, mode],
                                        cwd=cwd, capture_output=True, timeout=15)
                expected = -signal.SIGINT if mode == "waiting" else -signal.SIGTERM
                self.assertEqual(result.returncode, 5 if mode == "conflict" else expected, result.stderr)
                status = cwd / "reaped"
                if mode == "before":
                    self.assertFalse(status.exists())
                else:
                    code = -signal.SIGTERM if mode in ("spawn", "waiting") else 0
                    self.assertEqual(int(status.read_text()), code)
                out = cwd / "report"
                self.assertEqual((out / "unrelated").read_bytes(), b"keep")
                kept = {"unrelated"}
                if mode == "published":
                    kept.update(("manifest.json", "layout.json", "operations.jsonl", "logits.bin", "result.json"))
                    self.assertEqual((out / "logits.bin").read_bytes(), b"one row")
                if mode == "conflict":
                    kept.add("logits.bin")
                    self.assertEqual((out / "logits.bin").read_bytes(), b"other")
                self.assertEqual({p.name for p in out.iterdir()}, kept)

    def publication(self):
        """Inject errors only into a private copy of the CLI's Python entry point."""
        from contextlib import redirect_stderr
        import errno
        from io import StringIO
        import runpy
        from unittest.mock import patch

        entry = runpy.run_path(str(CLI))["main"]
        link, unlink = Path.hardlink_to, Path.unlink
        save = entry.__globals__["save"]
        names = ("manifest.json", "layout.json", "operations.jsonl", "logits.bin", "result.json")

        def generate(args, stage, run):
            (out / "other").write_bytes(b"keep")
            if mode == "error_conflict":
                (out / "result.json").write_bytes(b"other report")
            if mode.startswith("error_"):
                raise ValueError("test configuration")
            for name in names:
                (stage / name).write_bytes(b"complete")
            return {}

        def late_failure(dst, src):
            if mode == "conflict" and dst.name == "operations.jsonl":
                dst.write_bytes(b"other log")
            if dst.name == "result.json" and mode in ("full", "replaced", "symlink", "cleanup"):
                if mode in ("replaced", "symlink"):
                    target = out / "manifest.json"
                    target.unlink()
                    if mode == "symlink":
                        # Follows to the same file until the private directory is cleaned.
                        target.symlink_to(src.parent / target.name)
                    else:
                        target.write_bytes(b"other manifest")
                raise OSError(errno.ENOSPC, "test full")
            link(dst, src)

        def incomplete(path, content):
            if mode == "error_full":
                with path.open("xb") as stream:
                    stream.write(b'{"status":')
                raise OSError(errno.ENOSPC, "test full")
            save(path, content)

        def remove(path, *args, **kwargs):
            if mode == "cleanup" and path == out / "layout.json":
                raise PermissionError(errno.EACCES, "test cleanup")
            unlink(path, *args, **kwargs)

        for mode in ("conflict", "full", "replaced", "symlink", "cleanup", "error_conflict", "error_full"):
            with self.subTest(publication=mode):
                out = self.temp / ("publication-" + mode)
                argv = [str(CLI), "--stack", "unused", "--prompt-ids", "7", "--output", str(out),
                        "--wire-log", "--save-logits"]
                with (patch.dict(entry.__globals__, generate=generate, save=incomplete),
                      patch.object(sys, "argv", argv), patch.object(Path, "hardlink_to", late_failure),
                      patch.object(Path, "unlink", remove), redirect_stderr(StringIO()) as errors,
                      self.assertRaises(OSError) as error):
                    entry()
                self.assertEqual(error.exception.errno, errno.EEXIST if mode.endswith("conflict") else errno.ENOSPC)
                kept = {"other": b"keep"}
                if mode == "cleanup":
                    self.assertIn("rollback failed", errors.getvalue())
                    kept["layout.json"] = b"complete"
                if mode == "conflict":
                    kept["operations.jsonl"] = b"other log"
                if mode == "replaced":
                    kept["manifest.json"] = b"other manifest"
                if mode == "error_conflict":
                    kept["result.json"] = b"other report"
                if mode == "symlink":
                    self.assertTrue((out / "manifest.json").is_symlink())
                    (out / "manifest.json").unlink()
                self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, kept)

    def synthetic(self):
        self.cancellation()
        self.publication()
        self.root = self.temp / "synthetic weights"
        synthetic_weights(self.root)
        for value in ("", ",0", "1,", "0,,1", "01", "0 1", "0, 1", "True", "1e2", "3.0",
                      "_1", "0_0", "+1", "-1", "９", str(VOCAB), "1" * 4097):
            self.run_cli("--prompt-ids=" + value, code=2)
        for value in ("--max-new-tokens=2.0", "--max-new-tokens=-1", "--max-new-tokens=513",
                      "--max-new-tokens=False", "--eos-id=-1", "--eos-id=248320", "--context=0",
                      "--context=513", "--tile-cols=17", "--wire-log=True", "--prompt-ids=8",
                      "--interrupt=1:head:commit", "--interrupt=0:3:history"):
            self.run_cli("--prompt-ids=0", value, code=2)
        self.run_cli("--prompt-ids=0", "--projection=invalid", code=2)
        self.run_cli("--prompt-ids=0", "--no-eos", "--eos-id=0", code=2)
        self.run_cli("--prompt-ids=0", "--context=2", "--max-new-tokens=4", code=2)
        self.run_cli("--prompt-ids=0,1", "--context=1", code=2)
        self.run_cli("--prompt-ids=0", "--max-new-tokens=0", "--context=0", code=2)
        occupied = self.temp / "occupied"
        occupied.mkdir()
        marker = occupied / "marker"
        marker.write_bytes(b"unchanged")
        for target in (occupied, marker):
            self.run_cli("--prompt-ids=0", output=target, code=2)
        self.assertEqual(list(occupied.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"unchanged")
        link = self.temp / "linked"
        empty = self.temp / "empty"
        empty.mkdir()
        link.symlink_to(empty, target_is_directory=True)
        self.run_cli("--prompt-ids=0", output=link, code=2)
        self.assertEqual(list(empty.iterdir()), [])
        inputs = ("--prompt-ids=248319", "--context=2", "--max-new-tokens=2", "--no-eos",
                  "--save-logits", "--interrupt=0:head:commit", "--axi-bytes=250368",
                  "--dtcm-bytes=11456", "--ddr-bytes=549261440")
        short = self.temp / "one byte short"
        message = self.run_cli(*inputs[:-1], "--ddr-bytes=549261439", output=short, code=2)
        self.assertIn("pool capacity exceeded by scratch.logits", message)
        self.assertFalse((short / "logits.bin").exists())
        self.assertFalse((short / "logits.partial").exists())
        out, report = self.run_cli(*inputs, output=empty)
        self.assertFalse((out / "logits.partial").exists())
        self.grouped(out, report, *inputs, "--wire-log")
        self.assertEqual(report["generated_ids"], [7, 7])
        self.assertEqual(report["top1"], [7, 7])
        self.assertEqual(report["stop_reason"], "max_new_tokens")
        self.assertIsNone(report["eos_id"])
        self.assertTrue(report["rollback_verified"])
        self.assertEqual(report["aborted"], 1)
        raw = (out / "logits.bin").read_bytes()
        self.assertEqual(len(raw), 2 * VOCAB * 4)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), report["logits_sha256"])
        seven, eight = struct.unpack_from("<ff", raw, 7 * 4)
        self.assertEqual(seven, eight)
        self.assertGreater(seven, 0)
        for token, extra in ((248044, []), (0, ["--eos-id=0"])):
            out, report = self.run_cli(f"--prompt-ids={token}", "--max-new-tokens=3", *extra)
            self.assertEqual(report["generated_ids"], [token])
            self.assertEqual(report["input_ids"], [token])
            self.assertEqual(report["stop_reason"], "eos")
            self.assertEqual(report["eos_id"], token)
            self.assertFalse((out / "logits.bin").exists())
        _, report = self.run_cli("--prompt-ids=7", "--max-new-tokens=0", "--context=1", "--wire-log")
        self.assertEqual(report["stop_reason"], "prefill_only")
        self.assertEqual(report["generated_ids"], [])
        self.assertEqual(report["top1"], [7])
        self.assertEqual(report["positions"], 1)

    def assets(self):
        self.root = ROOT
        inputs = ("--prompt-ids=32,2526,14034", "--context=6", "--max-new-tokens=4", "--save-logits")
        out, result = self.run_cli(*inputs)
        self.grouped(out, result, *inputs)
        self.assertEqual(result["positions"], 6)
        self.assertEqual(len(result["generated_ids"]), 4)
        from qwen_greedy_reference import verify
        check = verify(out, REFERENCE)
        self.assertEqual(check["status"], "OK", str(check))
        self.assertEqual(check["elements"], 6 * VOCAB)
        self.assertEqual(check["mismatches"], 0)
        with (out / "logits.bin").open("r+b") as raw:
            data = raw.read(1)
            raw.seek(0)
            raw.write(bytes([data[0] ^ 1]))
        with self.assertRaisesRegex(ValueError, "host read evidence"):
            verify(out, REFERENCE)


if __name__ == "__main__":
    unittest.main()
