#!/usr/bin/env python3
"""Portable generation replay checks. Standard library only, including with -O."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay_smollm2_generation as replay


class Portable(unittest.TestCase):
    def setUp(self):
        config = dict(hardware="../../absent/hw.json", model="../../../absent/model.json",
                      forced_ids=[260], eos_id=260)
        manifest = dict(experiment=dict(config, norm_policy="stream"), hardware=dict(node_count=4),
                        build=dict(revision="unversioned", type="Release"))
        summary = dict(wall_time_ns=12, sim_time_ns=442, generated_ids=[3575, 282],
                       stop_reason="max_new_tokens", batch_count=1, batches_sha256="abc")
        reference = dict(manifest_sha256="old manifest", summary_sha256="old summary",
                         differing_binary32=0, numeric_valid=True, first_mismatch=None)
        self.old = {"config": config, "manifest": manifest, "summary": summary, "reference-check": reference}
        self.pins = {k: "old "+k for k in ("config", *replay.REPORTS, *replay.RAW)}
        self.pins["result"] = self.pins["summary"]
        self.current = deepcopy(self.old)
        self.current["manifest"]["experiment"].update(hardware="lab-4.json", model="manifest.json")
        self.current["manifest"]["build"].update(revision="123456789abc")
        self.current["summary"].update(wall_time_ns=99)
        self.current["reference-check"].update(manifest_sha256="new manifest", summary_sha256="new summary")
        self.fresh = dict(self.pins, manifest="new manifest", summary="new summary", result="new summary")

    def test_rebased_sources_without_mutating_archive(self):
        original = deepcopy(self.old)
        replay.compare(self.old, self.current, self.pins, self.fresh)
        self.assertEqual(self.old, original)

    def test_build_workload_results_and_links(self):
        for path, bad in (
            (("manifest", "build", "type"), "Debug"),
            (("manifest", "build", "revision"), ""),
            (("manifest", "experiment", "forced_ids"), []),
            (("manifest", "experiment", "model"), "other.json"),
            (("manifest", "hardware", "node_count"), 3),
            (("summary", "stop_reason"), "eos"),
            (("summary", "generated_ids"), [3575]),
            (("summary", "wall_time_ns"), False),
            (("summary", "sim_time_ns"), 443),
            (("summary", "batch_count"), True),
            (("summary", "batches_sha256"), "xyz"),
            (("reference-check", "manifest_sha256"), "old manifest"),
            (("reference-check", "summary_sha256"), "old summary"),
            (("reference-check", "differing_binary32"), 1),
        ):
            with self.subTest(path=path):
                changed = deepcopy(self.current)
                field = changed
                for key in path[:-1]:
                    field = field[key]
                field[path[-1]] = bad
                with self.assertRaises(ValueError):
                    replay.compare(self.old, changed, self.pins, self.fresh)

    def test_reject_changed_vectors_plan_and_result(self):
        for key in (*replay.RAW, "result"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                replay.compare(self.old, self.current, self.pins, dict(self.fresh, **{key: "changed"}))

    def test_invalid_index_under_optimization(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root/"744dd9c"
            archive.mkdir()
            index = archive/"files.json"
            index.write_bytes(b"{}")
            proc = subprocess.run([sys.executable, "-IBSO", replay.__file__, "--runs", root,
                                   "--images", root, "--simulator", root/"not-called"], capture_output=True)
            self.assertEqual(proc.returncode, 1)
            self.assertIn(b"changed input", proc.stderr)
            self.assertEqual(proc.stdout, b"")
            self.assertEqual(index.read_bytes(), b"{}")

    def test_partial_run_reclaimed_at_either_child_failure(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            sentinel = root/"existing"
            sentinel.write_bytes(b"keep")
            args = SimpleNamespace(images=root, simulator=sentinel, runs=root)
            for failure in (1, 2):
                calls = []

                def fail(command, *, timeout):
                    calls.append(command)
                    if len(calls) == 1:
                        config = Path(command[2])
                        self.assertEqual(replay.read_json(config.read_bytes())["hardware"], "lab-4.json")
                        out = Path(command[4])
                        out.mkdir()
                        (out/"validation.json").write_bytes(b"incomplete")
                    if len(calls) == failure:
                        raise subprocess.CalledProcessError(4, command)

                def temporary(**kw):
                    return TemporaryDirectory(dir=root, **kw)

                commands = SimpleNamespace(check=lambda: None, run=fail)
                with self.subTest(failure=failure), \
                     patch.object(replay, "sources", return_value={"one": (self.old, self.pins)}), \
                     patch.object(replay.assets, "locked", return_value=b'{"node_count":4}'), \
                     patch.object(replay, "load_manifest", return_value={"image": {"sha256": replay.assets.WEIGHTS["w8"]}}), \
                     patch.object(replay, "content_sha256", return_value="test"), \
                     patch.object(replay, "TemporaryDirectory", temporary), \
                     self.assertRaises(subprocess.CalledProcessError):
                    replay.replay(commands, args)
                self.assertEqual(len(calls), failure)
                self.assertEqual(list(root.iterdir()), [sentinel])
                self.assertEqual(sentinel.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
