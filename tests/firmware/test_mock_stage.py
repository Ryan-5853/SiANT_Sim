"""Offline mock stage protocol and protection checks. No device, toolchain or router."""
from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
sys.path.insert(0, str(CLI.parent))
from config import Invalid  # noqa: E402
from mock_stage import read_stage, stage  # noqa: E402
from verify import affected_sectors, ImageError  # noqa: E402

PHASES = ("preflight", "identity", "writing", "verify", "reset", "startup", "self_test")


def request(node=0):
    target = dict(target_id="sim-" + "abcde"[node], node_id=node, part="STM32H723ZET6",
                  board_revision="A", expected_uid="DEMO-UID-" + "ABCDE"[node],
                  actual_uid=None, generation=0)
    return dict(schema_version=1, simulated=True, phase="preflight", target=target,
                artifact=None, previous=None, fault=None)


def advance(req, reply):
    req["target"].update(actual_uid=req["target"]["expected_uid"], generation=19)
    req.update(phase=PHASES[PHASES.index(req["phase"]) + 1], previous=reply["evidence"],
               artifact=reply["artifact"])


def until(phase, node=0):
    req = request(node)
    while req["phase"] != phase:
        advance(req, stage(req))
    return req


class MockStageTest(unittest.TestCase):
    def test_cli_chain_from_unrelated_directory(self):
        req = request(1)
        outputs = {}
        with tempfile.TemporaryDirectory() as temp:
            for phase in PHASES:
                result = subprocess.run([CLI, "mock-stage"], input=json.dumps(req), capture_output=True,
                                        text=True, check=True, timeout=10, cwd=temp)
                self.assertEqual(result.stderr, "")
                output = json.loads(result.stdout)
                self.assertEqual(output["phase"], phase)
                self.assertEqual(output["code"], "OK")
                self.assertTrue(output["ok"] and output["simulated"])
                self.assertFalse(output["hardware_verified"] or output["artifact"]["deployable"])
                self.assertEqual(output["artifact"]["affected_sectors"], [0])
                self.assertEqual(output["artifact"]["build_id"], "cmd.043")
                outputs[phase] = output["evidence"]
                if phase != "self_test":
                    advance(req, output)
            self.assertEqual(list(Path(temp).iterdir()), [])
        self.assertTrue(outputs["preflight"]["identity_pending"])
        self.assertEqual(outputs["identity"]["actual_uid"], "DEMO-UID-B")
        self.assertTrue(outputs["writing"]["write_completed"])
        self.assertNotIn("content_verified", outputs["writing"])
        self.assertTrue(outputs["verify"]["content_verified"])
        self.assertNotIn("running_build", outputs["verify"])
        self.assertNotIn("command_passed", outputs["startup"])
        self.assertEqual(outputs["startup"]["running_build"], "cmd.043")
        self.assertEqual(outputs["self_test"]["destination_hex"], "a5" * 32)
        self.assertTrue(outputs["self_test"]["command_passed"])
        self.assertEqual(outputs["self_test"]["executions_after_retry"], 2)
        self.assertTrue(outputs["self_test"]["bad_crc_dropped"])
        self.assertTrue(outputs["self_test"]["next_frame_accepted"])

    def test_all_registered_mock_targets(self):
        with patch("subprocess.run", side_effect=AssertionError("no process launches")):
            replies = [stage(until("self_test", node)) for node in range(5)]
        self.assertTrue(all(r["ok"] for r in replies))
        self.assertEqual(len({r["artifact"]["image_sha256"] for r in replies}), 5)

    def test_frozen_input_changes(self):
        req = until("identity")
        with patch("mock_stage.check") as swapped:
            from h723 import check
            changed = check(ROOT / "configs/targets/node0.json")
            changed["resolved"]["board"]["command"]["timeout_ms"] += 1
            swapped.return_value = changed
            self.assertEqual(stage(req)["code"], "ARTIFACT_MISMATCH")

    def test_reject_non_mock_unknown_fields_and_duplicate_keys(self):
        for key, item in (("simulated", False), ("schema_version", True), ("phase", "deploy"),
                          ("path", "/dev/ttyS0"), ("fault", "SELF_TEST_FAILED")):
            req = request()
            req[key] = item
            with self.subTest(key=key), self.assertRaises(Invalid):
                stage(req)
        req = request()
        req["target"]["target_id"] = "node0"
        with self.assertRaises(Invalid):
            stage(req)
        for raw in (b'{"phase":"preflight","phase":"writing"}', b'{"x":NaN}', b'x' * 65537):
            with self.assertRaises(Invalid):
                read_stage(io.BytesIO(raw))

    def test_probe_uid_and_board(self):
        req = until("identity", 1)
        req["target"]["actual_uid"] = "DEMO-UID-MISMATCH"
        failed = stage(req)
        self.assertEqual(failed["code"], "UID_MISMATCH")
        self.assertNotIn("write_started", failed["evidence"])
        advance(req, failed)
        self.assertEqual(stage(req)["code"], "PREVIOUS_MISMATCH")
        req = until("identity", 1)
        req["target"]["board_revision"] = "B"
        self.assertEqual(stage(req)["code"], "BOARD_MISMATCH")
        req["target"].update(board_revision="A", node_id=0)
        self.assertEqual(stage(req)["code"], "BINDING_MISMATCH")

    def test_stage_fault_evidence(self):
        expected = {
            "preflight": ("BUILD_FAILED", "BAD_DIGEST", "RESERVED_SECTOR", "OUT_OF_RANGE"),
            "identity": ("PROBE_MISSING", "PROBE_AMBIGUOUS", "UID_MISMATCH", "PART_MISMATCH",
                         "REVISION_MISMATCH", "FLASH_MISMATCH", "PARTITION_MISMATCH", "BOOST_MISMATCH"),
            "writing": ("WRITE_FAILED", "WRITE_TIMEOUT"),
            "verify": ("VERIFY_FAILED",),
            "reset": ("RESET_FAILED",),
            "startup": ("STARTUP_TIMEOUT", "BUILD_MISMATCH"),
            "self_test": ("SELF_TEST_FAILED", "REPORT_MISMATCH", "REPLAY_FAILED", "CRC_FAILED"),
        }
        for phase, faults in expected.items():
            req = until(phase)
            for fault in faults:
                with self.subTest(phase=phase, fault=fault):
                    result = stage(dict(req, fault=fault))
                    self.assertFalse(result["ok"] or result["hardware_verified"])
                    self.assertEqual(result["code"], fault)
                    self.assertEqual(result["evidence"]["phase"], phase)
                    self.assertNotIn("command_passed", result["evidence"])
                    if phase != "self_test":
                        follow = deepcopy(req)
                        advance(follow, result)
                        self.assertFalse(stage(follow)["ok"])
        self.assertTrue(stage(dict(until("writing"), fault="WRITE_TIMEOUT"))["evidence"]["requires_review"])

    def test_tampering_and_generation_change(self):
        req = until("verify")
        bad = deepcopy(req)
        bad["artifact"]["image_sha256"] = "0" * 64
        self.assertEqual(stage(bad)["code"], "ARTIFACT_MISMATCH")
        bad = deepcopy(req)
        bad["target"]["generation"] += 1
        self.assertEqual(stage(bad)["code"], "PREVIOUS_MISMATCH")
        bad = deepcopy(req)
        bad["previous"]["ok"] = 1  # JSON booleans and integers are distinct
        self.assertEqual(stage(bad)["code"], "PREVIOUS_MISMATCH")
        bad = deepcopy(req)
        bad["target"]["actual_uid"] = None
        self.assertEqual(stage(bad)["code"], "UID_MISMATCH")
        self.assertEqual(stage(dict(req, phase="self_test"))["code"], "PREVIOUS_MISMATCH")

    def test_sector_footprint(self):
        flash = stage(request())["artifact"]["flash"]
        start, sector = flash["origin"], flash["sector_bytes"]

        def footprint(a, size, **changes):
            return affected_sectors(dict(flash, **changes), [dict(base=start + a, bytes=size)])

        self.assertEqual(footprint(0, sector), [0])
        self.assertEqual(footprint(sector - 1, 2), [0, 1])
        self.assertEqual(footprint(4 * sector - 1, 1), [3])
        self.assertEqual(footprint(sector, sector, reserved_sectors=[0, 2]), [1])
        image = [dict(base=start, bytes=4)]
        self.assertEqual(affected_sectors(flash, image, [dict(base=start + sector, bytes=1)]), [0])
        with self.assertRaises(ImageError):
            affected_sectors(flash, image, [dict(base=start + sector - 1, bytes=1)])
        for offset, size, changes in ((0, 0, {}), (-1, 1, {}), (4 * sector - 1, 2, {}),
                                      (0, sector + 1, {"reserved_sectors": [1]}),
                                      (sector, 1, {"bytes": sector + 1}),
                                      (0, 1, {"sector_bytes": sector // 2})):
            with self.subTest(offset=offset, size=size), self.assertRaises(ImageError):
                footprint(offset, size, **changes)


if __name__ == "__main__":
    unittest.main()
