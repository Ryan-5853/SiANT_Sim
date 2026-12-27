"""Exercise real bundle snapshots. All erase, write and startup effects are synthetic."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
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

    def changed_bundle(self, source, case, filename, data):
        # Simulate inconsistent linker output with internally consistent hashes.
        folder = self.work / case
        shutil.copytree(source, folder)
        (folder / "artifacts" / filename).write_bytes(data)
        for key, path in (("sha256", folder / "artifacts/build.json"),
                          ("artifact_sha256", folder / "capabilities.json")):
            report = json.loads(path.read_bytes())
            report[key][filename] = sha256(data).hexdigest()
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        return folder

    def test_rechecks_linker_records_despite_matching_bundle_digests(self):
        folder = self.source / "artifacts"
        linkmap = (folder / "siant-command.map").read_bytes()
        duplicate = linkmap + b"                0x0000000020018024                siant_diagnostic\n"
        bad = self.changed_bundle(self.source, "extra-symbol", "siant-command.map", duplicate)
        r = self.invoke(action="audit-build", source=bad, status=4)
        self.assertEqual((r["error"]["code"], r["error"]["field"]), ("BUNDLE", "siant-command.map"))

        # Vary only metadata in copies of this test's ELF. Flash bytes stay identical.
        raw = (folder / "siant-command.elf").read_bytes()
        phoff, shoff = struct.unpack_from("<II", raw, 28)
        phnum, _, shnum = struct.unpack_from("<3H", raw, 44)
        load = next(i for i in range(phoff, phoff + 32 * phnum, 32)
                    if struct.unpack_from("<I", raw, i)[0] == 1)
        sections = [struct.unpack_from("<10I", raw, shoff + i * 40) for i in range(shnum)]
        text = next(i for i, row in enumerate(sections) if row[2] & 4)
        sym = next(row for row in sections if row[1] == 2)
        strings = sections[sym[6]][4]
        request = next(i for i in range(sym[4], sym[4] + sym[5], 16)
                       if raw.startswith(b"fw_request\x00", strings + struct.unpack_from("<I", raw, i)[0]))
        for case, at, flag in (("load-permission", load + 24, 2),
                               ("section-permission", shoff + 40 * text + 8, 1),
                               ("runtime-address", request + 4, 2)):
            with self.subTest(case=case):
                changed = bytearray(raw)
                changed[at] ^= flag
                bad = self.changed_bundle(self.source, case, "siant-command.elf", changed)
                r = self.invoke(action="audit-build", source=bad, status=4)
                self.assertEqual((r["error"]["code"], r["error"]["field"]), ("BUNDLE", "siant-command.elf"))

    def test_selftest_relocation_and_duplicate_section(self):
        directory = self.work / "a-different-build-path"
        directory.mkdir()
        bundle = directory / "selftest"
        subprocess.run([CLI, "build-selftest", "--target", TARGET, "--output", bundle], check=True,
                       stdout=subprocess.DEVNULL, timeout=60)
        usage = [sys.executable, "-B", CLI.parent / "memory_usage.py", "--target", TARGET, "--selftest", "--input"]
        report = json.loads(subprocess.check_output([*usage, bundle], timeout=60))
        self.assertTrue(report["independently_rebuilt"])
        self.assertFalse(report["hardware_verified"] or report["deployable"])
        name = "siant-selftest.map"
        raw = (bundle / "artifacts" / name).read_bytes()
        extra = next(line for line in raw.splitlines() if line.startswith(b".diagnostic "))
        bad = self.changed_bundle(bundle, "extra-section", name, raw + extra + b"\n")
        check = subprocess.run([*usage, bad], capture_output=True, timeout=60)
        self.assertEqual(check.returncode, 4, check.stdout or check.stderr)
        error = json.loads(check.stderr)["error"]
        self.assertEqual((error["code"], error["field"]), ("BUNDLE", name))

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
