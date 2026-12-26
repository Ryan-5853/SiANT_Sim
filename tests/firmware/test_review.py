"""Independent command-plan reference checks and optional native-ELF CPU replay."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
TARGET = ROOT / "configs/targets/node0.json"
sys.path.insert(0, str(CLI.parent))
from command_plan import MAX_IO, Plan, acceptance, control, frame, workload
from config import Invalid
from h723 import check
from project import vectors
from review import same

AXI, DTCM = 0x01000000, 0x02000000
WHEEL = None


def op(code, a=0, b=0, c=0):
    return struct.pack("<B3xIII16x", code, a, b, c)


def line(data, label="sample", detail=(0,) * 5):
    node, count, epoch, seq = struct.unpack_from("<BHII", data, 5)
    reply = frame(node, epoch, seq, struct.pack("<HH7I", 0, 65535, count, 0, *detail), 129)
    return dict(command=data.hex(), label=label, expected=reply.hex())


def encode(lines):
    return b"".join(json.dumps(item).encode() + b"\n" for item in lines)


def scenario():
    # Same-batch overlay, both pool ends, DMA receive ring rollover, HALT and a probe.
    data = op(19, AXI + 262144 - 32, 32, 0xfe)
    data += op(18, DTCM + 98304 - 32, AXI + 262144 - 32, 32)
    batch = line(frame(0, 7, 1, data + op(0) * 14), "full")
    halt = line(frame(0, 7, 2, op(1)), "halt")
    report = line(control(0, 3), "halted", (3, 7, 3, 262144, 98304))
    return [line(control(0, 2, 7), "reset"), batch, batch, batch, halt, report]


class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "plan.jsonl"
        self.caps = check(TARGET)["capabilities"]

    def run_plan(self, data):
        self.path.write_bytes(data if isinstance(data, bytes) else encode(data))
        return workload(self.caps, self.path)

    def bad(self, code, data):
        with self.assertRaises(Invalid) as got:
            self.run_plan(data)
        self.assertEqual(got.exception.error["code"], code, got.exception.error)

    def test_builtins_and_smallest_pools(self):
        self.caps["node_id"] = 31
        for p in self.caps["pools"].values():
            p["bytes"] = 32
        result = acceptance(self.caps, vectors(31))
        self.assertEqual(len(result["steps"]), 10)
        self.assertEqual(result["steps"][5]["response"], "-")
        self.assertEqual([s["executions"] for s in result["steps"]], [0, 0, 1, 2, 2, 2, 2, 2, 0, 0])
        self.assertEqual(result["steps"][-1]["link_errors"], 0)
        self.assertEqual(result["pools"]["dtcm"]["first32"], "a5" * 32)
        self.assertEqual(Plan(self.caps).node, 31)

    def test_full_batches_and_maximums(self):
        lines = scenario()
        result = self.run_plan(lines)[1]
        req = result["requirements"]
        self.assertEqual(req["required_pool_bytes"], {"axi": 262144, "dtcm": 98304})
        self.assertEqual((req["max_batch"], req["local_io_bytes"]), (16, 96))
        self.assertEqual([s["executions"] for s in result["steps"]], [0, 16, 16, 16, 17, 17, 17, 0, 0])
        self.assertEqual(result["pools"]["dtcm"]["sha256"],
                         sha256(bytes(98304 - 32) + b"\xfe" * 32).hexdigest())
        fill = op(19, AXI, 262144, 42)
        limit = [lines[0], line(frame(0, 7, 1, fill * 8))]
        self.assertEqual(self.run_plan(limit)[1]["requirements"]["local_io_bytes"], MAX_IO)
        self.bad("BUDGET", limit + [line(frame(0, 7, 2, op(19, AXI, 1)))])
        probe = line(control(0, 3), detail=(1, 7, 1, 262144, 98304))
        self.assertEqual(len(self.run_plan([lines[0]] + [probe] * 63)[1]["steps"]), 67)

    def test_format_and_capacity(self):
        reset = scenario()[0]
        raw = encode([reset])
        for code, data in (
            ("SIZE", b""), ("SIZE", b" " * 65537), ("SIZE", raw * 65),
            ("SIZE", b" " * 2048 + raw), ("JSON", b"\xff"), ("JSON", b"\n"),
            ("DUPLICATE", b'{"command":"x","command":"y"}'),
            ("PROFILE", [reset | {"command": "W 0 0001"}]),
            ("PROFILE", [reset | {"command": "R 0 32"}]),
            ("UNKNOWN", [reset | {"executable": "no"}]), ("TYPE", [reset | {"expected": 1}]),
            ("LABEL", [reset | {"label": "a\n"}]), ("LABEL", [reset | {"label": "a" * 97}]),
            ("FRAME", [reset | {"command": "0" * 1066}]), ("EXPECTED", [reset | {"expected": "-"}]),
            ("CRC", [reset | {"command": reset["command"][:-8] + "00000000"}]),
            ("ENDPOINT", [line(control(128, 2, 1))]), ("ENDPOINT", [line(control(1, 2, 1))]),
        ):
            with self.subTest(code=code):
                self.bad(code, data)
        link = self.path.with_name("link")
        link.symlink_to(self.path)
        with self.assertRaises(Invalid):
            workload(self.caps, link)

    def test_unsupported_ops_and_local_ranges(self):
        reset = scenario()[0]
        for code, body in (
            ("PROFILE", op(0x10)), ("PROFILE", op(0x21)), ("PROFILE", op(0x2d)),
            ("FORMAT", b"\x00\x01" + bytes(30)), ("FORMAT", op(19, AXI, 32, 1)[:31] + b"\x01"),
            ("FORMAT", op(3, 1)), ("SHAPE", op(19, AXI, 0)), ("SHAPE", op(19, AXI, 1, 256)),
            ("RANGE", op(19, AXI + 262144 - 1, 2)), ("RANGE", op(19, 0xffffffff, 2)),
            ("RANGE", op(18, DTCM, 0, 1)), ("RANGE", op(19, 0x24000000, 1)),
            ("HAZARD", op(19, AXI, 16, 1) + op(18, DTCM, AXI, 17)),
            ("HAZARD", op(19, AXI, 32, 1) + op(18, AXI + 1, AXI, 16)),
            ("STATE", op(1) + op(0)), ("STATE", op(0) + op(3)), ("STATE", op(2) + op(1)),
        ):
            with self.subTest(code=code, body=body[:16].hex()):
                self.bad(code, [reset, line(frame(0, 7, 1, body))])

    def test_sequence(self):
        reset, batch, _, _, halt, report = scenario()
        for code, data in (
            ("SEQUENCE", [batch]), ("SEQUENCE", [reset, halt]), ("SEQUENCE", [reset, line(control(0, 2, 1))]),
            ("SEQUENCE", [reset, batch, line(frame(0, 7, 1, op(0)))]),
            ("RETRIES", [reset] + [batch] * 4),
            ("HANDOFF", [line(control(0, 2, 0xffffffff))]),
            ("HANDOFF", [reset, line(control(0, 2, 8))]),
            ("STATE", [reset, batch, halt, report, line(frame(0, 7, 3, op(0)))]),
        ):
            with self.subTest(code=code):
                self.bad(code, data)

    def test_record_matching_is_strict(self):
        truth = dict(uid=None, boot=[True, dict(value=1)])
        same(truth, deepcopy(truth), "record", "RECORD")
        for bad in (dict(uid=1), dict(boot=[]), dict(boot=[1, dict(value=1)]),
                    dict(boot=[True, dict(value=True)]), dict(generation="1")):
            with self.assertRaises(Invalid) as exc:
                same(truth, truth | bad, "record", "RECORD")
            self.assertEqual(exc.exception.error["code"], "RECORD")


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not WHEEL:
            raise unittest.SkipTest("Use the pinned SIANT_FW_UNICORN_WHEEL for Cortex-M7 execution")
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.work = Path(tmp.name)
        cls.plan = cls.work / "commands.jsonl"
        cls.plan.write_bytes(encode(scenario()))
        cls.package = cls.work / "bundle"
        cls.selftest = cls.work / "selftest"
        for name, dest in (("build", cls.package), ("build-selftest", cls.selftest)):
            subprocess.run([CLI, name, "--target", TARGET, "--output", dest], check=True,
                           timeout=90, stdout=subprocess.DEVNULL)

    def invoke(self, *args, code=None, source=None, target=TARGET):
        cmd = [sys.executable, "-B", CLI.parent / "review.py", "--target", target,
               "--wheel", WHEEL, "--input", source or self.package, *args]
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
        self.assertEqual(proc.returncode == 0, code is None, proc.stderr or proc.stdout)
        result = json.loads(proc.stderr if code else proc.stdout)
        if code:
            self.assertEqual(result["error"]["code"], code, result)
        self.assertIs(result["ok"], code is None)
        self.assertIs(result["simulated"], True)
        for name in ("hardware_verified", "deployable", "host_release_allowed"):
            self.assertIs(result[name], False)
        self.assertIn("actual_uid", result["external_missing"])
        self.assertIn("physical_readback_sha256", result["external_missing"])
        return result

    def test_cold_boot_and_separate_plan(self):
        out = self.work / "observed"
        report = self.invoke("--plan", self.plan, "--output", out)
        record = out / "evidence.json"
        self.assertEqual(report, json.loads((out / "review.json").read_bytes()))
        self.assertEqual(report["firmware_revision"], sha256(subprocess.check_output(
            [CLI, "check", "--target", TARGET])).hexdigest())
        self.assertEqual(report["plan_digest"], sha256(self.plan.read_bytes()).hexdigest())
        self.assertEqual(report["evidence_sha256"], sha256(record.read_bytes()).hexdigest())
        self.assertIsNone(report["matched_record"])
        run = json.loads(record.read_bytes())["observed"]
        self.assertEqual(set(run), {"acceptance", "plan"})
        self.assertTrue(all(item["validity_cleared"] for item in run.values()))
        self.assertEqual(len(run["acceptance"]["steps"]), 10)
        audit = run["acceptance"]["steps"]
        self.assertEqual(audit[6]["link_errors"], 1)
        self.assertEqual(audit[2]["pools"]["axi"]["first32"], "a5" * 32)
        self.assertEqual(audit[2]["pools"]["dtcm"]["first32"], "00" * 32)
        self.assertEqual(audit[3]["pools"]["dtcm"]["first32"], "a5" * 32)
        self.assertTrue(all(step["pools"] == audit[3]["pools"] for step in audit[4:]))
        self.assertEqual(run["plan"]["steps"][4]["executions"], 17)
        self.assertEqual(run["plan"]["startup"]["running_build"], report["build_id"])
        self.assertEqual(run["plan"]["pools"]["dtcm"]["sha256"],
                         sha256(bytes(98304 - 32) + b"\xfe" * 32).hexdigest())
        repeat = self.invoke("--plan", self.plan, "--record", record)
        self.assertIs(repeat["matched_record"], True)
        self.assertEqual(repeat["evidence_sha256"], report["evidence_sha256"])
        self.invoke("--plan", self.plan, "--output", out, code="OUTPUT_CONFLICT")
        altered = self.work / "altered.json"
        content = json.loads(record.read_bytes())
        content["host_release_allowed"] = True
        altered.write_text(json.dumps(content))
        fail = self.invoke("--plan", self.plan, "--record", altered, code="RECORD")
        self.assertEqual(fail["error"]["field"], "record.host_release_allowed")
        self.invoke("--record", record, code="RECORD")

    def test_startup_loop_and_maximum_local_io(self):
        path = self.work / "max.jsonl"
        body = op(19, AXI, 262144, 42) * 8
        path.write_bytes(encode([scenario()[0], line(frame(0, 7, 1, body))]))
        out = self.work / "loop"
        r = self.invoke("--selftest", "--plan", path, "--output", out, source=self.selftest)
        self.assertEqual(r["requirements"]["plan"]["local_io_bytes"], MAX_IO)
        self.assertEqual(r["profile"], "command")
        run = json.loads((out / "evidence.json").read_bytes())["observed"]
        self.assertEqual(run["plan"]["startup"]["ram_loop"][-2:], [0x41100000, 0x41200000])
        self.assertEqual(run["plan"]["pools"]["axi"]["sha256"], sha256(b"*" * 262144).hexdigest())
        path.write_bytes(encode([scenario()[0], line(frame(0, 7, 1, op(0x21)))]))
        self.invoke("--selftest", "--plan", path, source=self.selftest, code="PROFILE")

    def test_remapped_node_and_minimum_pools(self):
        folder = self.work / "node31"
        folder.mkdir()
        target = json.loads(TARGET.read_bytes())
        board = json.loads((TARGET.parent / target["board"]).read_bytes())
        profile = json.loads((TARGET.parent / target["firmware"]).read_bytes())
        target.update(node_id=31, target_id="small", board="board.json", firmware="profile.json")
        profile.update(axi_pool_bytes=32, dtcm_pool_bytes=32, optimization="-O2")
        board["dma"]["rx"].update(stream=2)
        for name, value in (("target", target), ("board", board), ("profile", profile)):
            (folder / (name + ".json")).write_text(json.dumps(value))
        config = folder / "target.json"
        bundle = folder / "bundle"
        subprocess.run([CLI, "build", "--target", config, "--output", bundle],
                       check=True, timeout=90, stdout=subprocess.DEVNULL)
        report = self.invoke("--output", folder / "result", target=config, source=bundle)
        self.assertEqual((report["node_id"], report["target_id"]), (31, "small"))
        evidence = json.loads((folder / "result/evidence.json").read_bytes())
        fill = evidence["observed"]["acceptance"]["steps"][2]
        self.assertEqual(bytes.fromhex(fill["command"])[5], 31)
        self.assertEqual(fill["pools"]["axi"]["sha256"], sha256(b"\xa5" * 32).hexdigest())
        self.invoke("--plan", self.plan, target=config, source=bundle, code="ENDPOINT")

    def test_unsafe_inputs(self):
        self.invoke("--output", self.package / "nested", code="OUTPUT_CONFLICT")
        self.invoke(target=self.package / "resolved.json", code="SOURCE")
        self.invoke(source=self.selftest, code="BUNDLE")
        copy = self.work / "modified"
        shutil.copytree(self.package, copy)
        marker = self.work / "unsafe"
        (copy / "project/CMakeLists.txt").write_text(f'file(WRITE "{marker}" "unexpected")\n')
        self.invoke(source=copy, code="BUNDLE")
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    if "--wheel" in sys.argv:
        i = sys.argv.index("--wheel")
        WHEEL = Path(sys.argv[i + 1])
        del sys.argv[i:i + 2]
    unittest.main()
