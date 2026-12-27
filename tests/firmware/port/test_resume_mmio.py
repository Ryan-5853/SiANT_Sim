"""Small contract tests. Actual MMIO traffic is checked by steady_mmio and steady_ingress."""
import copy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import resume_mmio as route


class Modes(unittest.TestCase):
    def test_static_inputs(self):
        stamps = {}
        with TemporaryDirectory() as tmp:
            for mode in ("pages", "audit"):
                boot = Path(tmp)/mode
                folder = boot/"fixtures"
                folder.mkdir(parents=True)
                route.install(boot, mode)
                self.assertEqual((folder/"mmio.txt").read_bytes(), (mode+"\n").encode("ascii"))
                for name, source in (("resume_entry.py", "resume_entry.py"), ("steady_mmio.py", "steady_mmio.py"),
                                     ("firmware_feedback.py", "resume_mmio_entry.py")):
                    self.assertEqual((folder/name).read_bytes(), (HERE/source).read_bytes())
                stamps[mode] = route.segment.frozen(boot)
                self.assertFalse({"fixtures/"+k for k in ("config.json", "keys.bin", "values.bin")} & stamps[mode].keys())
                with self.assertRaisesRegex(ValueError, "duplicate staged"):
                    route.install(boot, mode)
            left, right = stamps.values()
            self.assertEqual(left.keys(), right.keys())
            self.assertEqual([k for k in left if left[k] != right[k]], ["fixtures/mmio.txt"])
            self.assertNotEqual(route.digest(route.encoded(left)), route.digest(route.encoded(right)))

    def test_reject_mode_drift(self):
        for field, invalid in (("mode", "c"), ("mmio", "hooks"), ("mmio", None), ("rx", 1), ("rx", False)):
            args = dict(planner=None, manifest=None, st_root=None, suite=None, wheel=None,
                        schedule="paired", mode="hal", mmio="pages", rx=0)
            args[field] = invalid
            with self.subTest(field=field, value=invalid), self.assertRaisesRegex(ValueError, "expected HAL"):
                with route.prepared(**args):
                    self.fail("unexpected usable runtime")

    def test_counts_and_frozen_binding(self):
        records = [dict(accesses=42, counts=dict(r4=24, w1=4, w4=14),
                        page_state_sha256="a"*64, guest_trace_sha256="b"*64) for _ in range(4)]
        for mode in ("audit", "pages"):
            files = {"fixtures/mmio.txt": route.digest((mode+"\n").encode("ascii"))}
            original = dict(mmio=dict(mode=mode, nodes=records))
            copy_result = copy.deepcopy(original)
            route.bind(copy_result, mode, files)
            self.assertEqual(copy_result["mmio"].pop("runtime_files"), files)
            self.assertEqual(copy_result, original)
            for bad in ("other", "frozen", "short", "wide", "bool", "count", "trace", "extra"):
                result = copy.deepcopy(original)
                node, manifest = result["mmio"]["nodes"][3], dict(files)
                if bad == "other":
                    result["mmio"]["mode"] = "pages" if mode == "audit" else "audit"
                elif bad == "frozen":
                    manifest["fixtures/mmio.txt"] = route.digest(mode.encode())
                elif bad == "short":
                    result["mmio"]["nodes"].pop()
                elif bad == "wide":
                    node["counts"]["w8"] = node["counts"].pop("w1")
                elif bad == "bool":
                    node["counts"]["w1"] = True
                    node["accesses"] = 39
                elif bad == "count":
                    node["accesses"] -= 1
                elif bad == "trace":
                    node["guest_trace_sha256"] = "0"*63
                else:
                    node["extra"] = True
                with self.subTest(mode=mode, bad=bad), self.assertRaises(ValueError):
                    route.bind(result, mode, manifest)


if __name__ == "__main__":
    unittest.main()
