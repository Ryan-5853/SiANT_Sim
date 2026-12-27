"""Boundary checks and a small independent M7 isolation test. No model conversion or decode."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import feedback_port as fb

TINY = dict(model="tiny-dense", precision="w8a8", schedule="pipeline", prompt_ids=[2, 5, 7],
            max_new_tokens=3, eos_id=None, image_sha256=None)
ZERO = dict(TINY, model="tiny-zero", prompt_ids=[2, 5, 0], eos_id=0)
REAL = dict(TINY, model="smollm2", prompt_ids=[504, 3575, 282, 4649, 314], eos_id=0,
            image_sha256=fb.assets.DIGESTS["w8a8"])
MANIFEST = Path("manifest.json")
ST = WHEEL = None


class Inputs(unittest.TestCase):
    def test_allowed(self):
        for config, manifest in ((TINY, None), (ZERO, None), (REAL, MANIFEST)):
            for rx in (None, 0, 2):
                for schedule in ("paired", "pipeline"):
                    for precision in ("f32", "w8a8", "w4a8"):
                        cfg = dict(config, precision=precision, schedule=schedule,
                                   image_sha256=fb.assets.DIGESTS[precision] if manifest else None)
                        frozen = fb._settings(cfg, manifest, rx)
                        self.assertEqual(frozen, cfg)
                        self.assertIsNot(frozen["prompt_ids"], cfg["prompt_ids"])

    def test_reject_before_build(self):
        cases = [(dict(TINY, **values), None, None) for values in (
            dict(forced_ids=[]), dict(expected={}), dict(model="unknown"), dict(schedule=""), dict(precision="W8"),
            dict(max_new_tokens=3.0), dict(max_new_tokens=4), dict(prompt_ids=[2, 5, 7, 1]),
            dict(prompt_ids=[2.0, 5, 7]), dict(prompt_ids=(2, 5, 7)), dict(eos_id=0),
            dict(image_sha256=REAL["image_sha256"]))]
        cases.extend([(dict(ZERO, eos_id=False), None, 0), (dict(ZERO, prompt_ids=TINY["prompt_ids"]), None, 2),
                      (TINY, MANIFEST, None), (TINY, None, True), (ZERO, None, 1), (ZERO, None, 0.0),
                      (REAL, None, None), (dict(REAL, prompt_ids=REAL["prompt_ids"]+[1]), MANIFEST, None),
                      (dict(REAL, eos_id=False), MANIFEST, None), (dict(REAL, image_sha256="A"*64), MANIFEST, None),
                      ({k: v for k, v in TINY.items() if k != "image_sha256"}, None, None)])
        for cfg, manifest, rx in cases:
            with self.subTest(cfg=cfg, rx=rx), self.assertRaises(ValueError):
                fb.run_arm(None, manifest, cfg, None, None, rx)

    def test_no_scripts_or_links(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = folder/"script"
            script.write_bytes(b"#!/bin/sh\nexit 0\n")
            script.chmod(0o700)
            name = folder/fb.ENGINE
            name.symlink_to(script)
            with self.assertRaises((OSError, ValueError)):
                fb._stage_engine(name, folder)
            name.unlink()
            script.rename(name)
            with self.assertRaisesRegex(ValueError, "ELF64"):
                fb._stage_engine(name, folder)
            with self.assertRaisesRegex(ValueError, "expected siant-feedback-engine"):
                fb._stage_engine(Path("/usr/bin/python3"), folder)

    def test_staged_image_must_match(self):
        # A tiny stand-in for a previously verified file. Assert a changed
        # source copying the same number of bytes still fails the second hash.
        payload = bytes(range(64))
        digest = sha256(payload).hexdigest()
        doc = dict(model_id=fb.assets.MODEL, precision="w8a8",
                   image=dict(file="weights.bin", bytes=len(payload), sha256=digest))
        with TemporaryDirectory() as tmp, patch.object(fb.assets, "load_manifest", return_value=doc) as load:
            folder = Path(tmp)
            source = folder/"weights.bin"
            manifest = folder/"manifest.json"
            source.write_bytes(payload)
            out = folder/"ro"
            out.mkdir()
            with self.assertRaisesRegex(ValueError, "manifest disagrees"):
                fb._stage_image(manifest, REAL, out)
            with self.assertRaisesRegex(ValueError, "manifest disagrees"):
                fb._stage_image(manifest, dict(REAL, precision="f32", image_sha256=digest), out)
            fb._stage_image(manifest, dict(REAL, image_sha256=digest), out)
            load.assert_called_with(manifest, verify_image=True)
            self.assertEqual((out/"weights.bin").read_bytes(), payload)
            (out/"weights.bin").unlink()
            source.write_bytes(payload[::-1])
            with self.assertRaisesRegex(ValueError, "staged image checksum"):
                fb._stage_image(manifest, dict(REAL, image_sha256=digest), out)

    def test_watchdog_and_invalid_results(self):
        with patch.object(subprocess, "run") as launch:
            for config, budget in ((TINY, 600), (ZERO, 600), (REAL, 4200)):
                launch.return_value.stdout = b'{"ok":false,"reason":"test"}'
                result = fb._isolate(Path("ro"), Path("package"), config)
                self.assertEqual(result, dict(ok=False, reason="test"))
                call = launch.call_args
                self.assertEqual(call.kwargs["timeout"], budget)
                self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)
                self.assertTrue(call.kwargs["check"])
                self.assertTrue(set(("--unshare-all", "--clearenv", "--die-with-parent", "--new-session"))
                                <= set(call.args[0]))
            for raw in (b'[]', b'{"x":1,"x":2}', b'{"n":NaN}', b'{} {}'):
                launch.return_value.stdout = raw
                with self.assertRaises(ValueError):
                    fb._isolate(Path("ro"), Path("package"), TINY)
            launch.side_effect = subprocess.TimeoutExpired("bwrap", 600)
            with self.assertRaises(subprocess.TimeoutExpired):
                fb._isolate(Path("ro"), Path("package"), TINY)


class Isolation(unittest.TestCase):
    def test_live_arms(self):
        if not ST:
            self.skipTest("pass ST_ROOT and UNICORN_WHEEL to run the CPU probe")
        # Test the same stdin/stdout and temporary layout as the engine without
        # embedding any tokens, expected answers, captured frames or checkpoints.
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work/"probe.cpp"
            source.write_text(r"""
#include <fstream>
#include <iostream>
#include <string>
int main() {
    std::string s;
    if (!std::getline(std::cin, s) || s != "probe")
        return 2;
    std::ofstream("layout.json") << "{\"probe\":true}";
    std::cout << "ok" << std::endl;
}
""", encoding="utf-8")
            fb.port.run(work, "c++", "-std=c++17", source, "-o", fb.ENGINE)
            for rx in (None, 0, 2):
                with self.subTest(rx=rx), patch.object(fb, "CONTROLLER", fb.HERE/"feedback_probe.py"), \
                        patch.dict(os.environ, SIANT_HOST_SENTINEL="not for the CPU"), \
                        redirect_stdout(StringIO()) as logs:
                    header, result = fb.run_arm(work/fb.ENGINE, None, TINY, ST, WHEEL, rx)
                    self.assertFalse(logs.getvalue())
                    self.assertEqual(header["uart_rx_stream"], rx)
                    self.assertFalse(header["hardware_verified"] or header["deployable"])
                    self.assertEqual(result["kind"], "feedback-isolation-test")
                    self.assertEqual(result["endpoints"], 8)
                    stats = result["stats"]
                    self.assertEqual(stats["arm_frames"], 8)
                    self.assertEqual(stats["mmio"], "synthetic")
                    self.assertEqual(stats.get("uart_rx_stream"), rx)
                    if rx is not None:
                        self.assertEqual(stats["uart_replies"], 8)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        ST, WHEEL = map(Path, sys.argv[1:])
    unittest.main(argv=[sys.argv[0]], verbosity=2)
