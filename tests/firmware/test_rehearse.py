"""Exercise real bundle snapshots. All erase, write and startup effects are synthetic."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
TARGET = ROOT / "configs/targets/node0.json"


class Rehearse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        cls.source = cls.work / "package"
        cls.report = json.loads(subprocess.check_output([CLI, "build", "--target", TARGET,
                                                        "--output", cls.source]))

    def invoke(self, *args, action="rehearse", target=TARGET, source=None, status=0):
        proc = subprocess.run([CLI, action, "--target", target, "--input", source or self.source, *args],
                              capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, status, proc.stderr or proc.stdout)
        r = json.loads(proc.stdout or proc.stderr)
        self.assertEqual(r["ok"], not status)
        return r

    def test_rebuild_independently_and_replay(self):
        audit = self.invoke(action="audit-build")
        self.assertEqual(audit["phase"], "preflight")
        self.assertTrue(audit["steps"][0]["identity_pending"])
        self.assertEqual(audit["image_sha256"], self.report["build"]["sha256"]["siant-command.bin"])
        result = self.invoke("--output", self.work / "replay")
        self.assertEqual(json.loads((self.work / "replay/evidence.json").read_bytes()), result)
        self.assertTrue(result["simulated"])
        self.assertFalse(result["deployable"] or result["hardware_verified"])
        self.assertEqual(result["affected_sectors"], [0])
        phases = {step["phase"]: step for step in result["steps"]}
        self.assertEqual(list(phases), ["preflight", "identity", "partition", "writing", "verify",
                                        "reset", "startup", "self_test"])
        self.assertEqual(phases["verify"]["readback_sha256"], audit["image_sha256"])
        self.assertTrue(phases["preflight"]["independently_rebuilt"])
        self.assertFalse(phases["startup"]["startup_observed"] or phases["self_test"]["arm_executed"])
        self.assertEqual(phases["startup"]["image_build_id"], self.report["build"]["build_id"])
        self.assertEqual(phases["self_test"]["method"], "host-c")
        self.assertEqual(phases["self_test"]["observed"][5], "- 2")
        self.assertEqual(phases["self_test"]["observed"], phases["self_test"]["expected"])

    def test_rejects_modified_and_extra_files_without_execution(self):
        for i, name in enumerate(("project/CMakeLists.txt", "project/verify.py", "project/command.c",
                                  "project/trap.py", "artifacts/siant-command.elf", "artifacts/siant-command.bin",
                                  "artifacts/siant-command.hex", "artifacts/siant-command.map",
                                  "artifacts/build.json", "artifacts/build.log", "capabilities.json")):
            with self.subTest(name=name):
                folder = self.work / f"case{i}"
                shutil.copytree(self.source, folder)
                path = folder / name
                updated = b"invalid\n"
                path.write_bytes(updated)
                r = self.invoke(source=folder, status=4)
                self.assertIn(r["error"]["code"], ("BUNDLE", "IMAGE"))
                self.assertEqual(path.read_bytes(), updated)
        folder = self.work / "links"
        shutil.copytree(self.source, folder)
        path = folder / "artifacts/siant-command.bin"
        path.unlink()
        path.symlink_to(self.source / "artifacts/siant-command.bin")
        self.assertEqual(self.invoke(source=folder, status=2)["error"]["code"], "INPUT")
        self.assertEqual(self.invoke("--fault", "EXEC", status=2)["error"]["code"], "UNSUPPORTED")

    def test_rejects_target_substitution_and_checks_other_node(self):
        folder = self.work / "configs"
        for sub in ("boards", "firmware", "targets"):
            shutil.copytree(ROOT / "configs" / sub, folder / sub)
        target = folder / "targets/node0.json"
        target.write_text(json.dumps(dict(json.loads(target.read_bytes()), node_id=31, target_id="node31")))
        self.assertEqual(self.invoke(target=target, status=4)["error"]["code"], "BUNDLE")
        source = self.work / "package-31"
        subprocess.check_output([CLI, "build", "--target", target, "--output", source])
        result = self.invoke(target=target, source=source)
        self.assertEqual(result["node_id"], 31)
        self.assertEqual(result["steps"][-1]["observed"][0][:12], "53410001811f")

    def test_faults_stop_at_the_correct_boundary(self):
        for fault, phase in (("UID_MISMATCH", "identity"), ("RESERVED_SECTOR", "partition"),
                             ("VERIFY_FAILED", "verify"), ("RESET_FAILED", "reset"),
                             ("STARTUP_TIMEOUT", "startup"), ("BUILD_MISMATCH", "startup"),
                             ("SELF_TEST_FAILED", "self_test")):
            with self.subTest(fault=fault):
                r = self.invoke("--fault", fault, status=4)
                self.assertEqual((r["code"], r["phase"]), (fault, phase))
                self.assertFalse(r["steps"][-1]["ok"])
                self.assertTrue(all(step["ok"] for step in r["steps"][:-1]))
                if phase in ("partition", "identity"):
                    self.assertNotIn("writing", [step["phase"] for step in r["steps"]])


if __name__ == "__main__":
    unittest.main()
