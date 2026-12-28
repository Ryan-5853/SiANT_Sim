"""Verify replay identity checks and scratch cleanup without loading model weights."""
from argparse import Namespace
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay_combined_w4 as replay


class Replay(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.args = Namespace(models=self.root, baseline=self.root/"base", check=self.root,
                              simulator=self.root/"siant-sim")
        self.prior = dict(simulator="previous", engine="previous", models={"row": {"code": 0}})
        self.args.simulator.write_bytes(b"cli")
        engine = self.root/"siant-sim-engine"
        engine.write_bytes(b"engine")
        self.probe = dict(self.prior, simulator=replay.sha(self.args.simulator), engine=replay.sha(engine))
        (self.root/"admission.json").write_text(json.dumps(self.prior))
        for name in ("selection.json", "quality.json"):
            (self.root/name).write_bytes(b"{}\n")

    def test_build_change(self):
        replay.compare_probe(self.prior, self.probe, self.args.simulator)
        self.assertEqual(self.prior["engine"], "previous")
        for diff in (dict(engine="previous"), dict(simulator="previous"), dict(extra=True),
                     dict(models={"row": {"code": False}}), dict(models={"row": {"code": 2}})):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                replay.compare_probe(self.prior, dict(self.probe, **diff), self.args.simulator)

    @contextmanager
    def fake(self, bad=None):
        created = []
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}

        def run(command, **kwargs):
            self.assertTrue(kwargs["check"])
            if "--output" in command:
                dest = command[command.index("--output") + 1]
                self.assertEqual(dest.parent, kwargs["cwd"])
                created.append(dest.parent)
                dest.mkdir()
                for name in ("selection.json", "quality.json"):
                    (dest/name).write_bytes(b"bad" if bad == name else b"{}\n")
            if "--simulator" in command:
                if bad == "probe":
                    raise subprocess.CalledProcessError(2, command)
                return subprocess.CompletedProcess(command, 0, stdout=json.dumps(self.probe).encode())

        with patch.object(replay.subprocess, "run", side_effect=run), patch("builtins.print"):
            yield
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_cleanup(self):
        with self.fake():
            replay.replay(self.args)
        for name in ("selection.json", "quality.json", "probe"):
            with self.subTest(name=name), self.fake(name):
                with self.assertRaises(subprocess.CalledProcessError if name == "probe" else ValueError):
                    replay.replay(self.args)


if __name__ == "__main__":
    unittest.main()
