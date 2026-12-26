"""Independent clean rebuild, rerouting and negative artifact tests, no devices."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools/firmware/siant-fw"
sys.path.insert(0, str(CLI.parent))
from verify import ImageError, inspect_image  # noqa: E402
from memory_usage import region, Invalid  # noqa: E402


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class OfflineBuild(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="siant fw ")
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        for group in ("boards", "targets", "firmware"):
            shutil.copytree(ROOT / "configs" / group, self.work / group)
        self.target = self.work / "targets/node0.json"
        self.board = self.work / "boards/h723-lab.json"

    def run_cli(self, action, name, status=0, env=None):
        result = subprocess.run([sys.executable, CLI, action, "--target", self.target, "--output", name],
                                env=env, cwd=self.work, capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        return json.loads(result.stderr if status else result.stdout)

    def measure(self, name, *, selftest=False, ok=True):
        args = [sys.executable, CLI.parent / "memory_usage.py", "--target", self.target, "--input", self.work / name]
        if selftest:
            args.append("--selftest")
        result = subprocess.run(args, cwd=self.work, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode == 0, ok, result.stderr or result.stdout)
        report = json.loads(result.stdout if ok else result.stderr)
        self.assertEqual(report["ok"], ok)
        if ok:
            self.assertTrue(report["independently_rebuilt"])
            self.assertFalse(report["hardware_verified"] or report["deployable"])
            self.assertIsNone(report["stack_peak_bytes"])
            for area in report["regions"].values():
                self.assertEqual(area["section_bytes"] + area["gap_bytes"], area["span_bytes"])
                self.assertEqual(area["span_bytes"] + area["tail_bytes"], area["capacity_bytes"])
                self.assertEqual(area["used_end"] + area["tail_bytes"], area["limit"])
                self.assertEqual(sum(g["end"] - g["begin"] for g in area["gaps"]), area["gap_bytes"])
        return report

    def test_extent_accounting(self):
        sample = {"b": (112, 4), "a": (105, 2)}
        area = region("test", 100, 24, sample, 118)
        self.assertEqual(area["section_bytes"], 6)
        self.assertEqual(area["gap_bytes"], 12)
        self.assertEqual(area["tail_bytes"], 6)
        self.assertEqual(area["gaps"], [dict(begin=100, end=105), dict(begin=107, end=112),
                                         dict(begin=116, end=118)])
        for origin, size, entries, end in [(100, 24, sample, 115), (100, 24, sample, 125),
                                           (106, 24, sample, None), (100, 15, sample, None),
                                           (100, 24, dict(sample, c=(106, 2)), None),
                                           (100, 24, dict(sample, c=(116, 0)), None),
                                           (2 ** 32 - 1, 2, {}, None)]:
            with self.assertRaises(Invalid):
                region("test", origin, size, entries, end)

    def test_generate_only_and_source_protection(self):
        env = dict(os.environ, PATH="")
        self.run_cli("generate", "generated", env=env)
        project = self.work / "generated/project"
        self.assertFalse((self.work / "generated/artifacts").exists())
        self.assertTrue((project / "startup.S").is_file())
        self.assertEqual(read(project / "vectors.json")["samples"][1]["request"],
                         "53410001010001000100000001000000130000000000000120000000a5000000"
                         "00000000000000000000000000000000c3f1e49f")
        (project / "user.c").write_text("// personal extension")
        (project / "main.c").write_text("// hand edited")
        self.assertEqual(self.run_cli("generate", "generated", 2)["error"]["code"], "OUTPUT_CONFLICT")
        conflict = self.run_cli("build", "generated", 2)["error"]
        self.assertEqual(conflict["code"], "OUTPUT_CONFLICT")
        self.assertIn("main.c", conflict["message"])
        self.assertIn("user.c", conflict["message"])
        self.assertEqual((project / "user.c").read_text(), "// personal extension")
        self.assertEqual((project / "main.c").read_text(), "// hand edited")
        self.assertEqual(self.run_cli("build", "no-tools", 3, env)["error"]["code"], "TOOL")
        self.assertFalse((self.work / "no-tools").exists())

    def test_native_zip_from_ioc_builds_with_identical_image(self):
        report = json.loads(subprocess.check_output([CLI, "import-ioc", "--input", self.board.with_suffix(".ioc")]))
        request = dict(schema_version=1, sample="h723-lab", settings=report["settings"])
        raw = subprocess.check_output([CLI, "preview-project"], input=json.dumps(request).encode())
        folder = self.work / "isolated"
        with ZipFile(io.BytesIO(raw)) as archive:
            archive.extractall(folder)
        project, binary = folder / "project", folder / "build"
        for cmd in (["cmake", "-S", project, "-B", binary, "-G", "Ninja"], ["cmake", "--build", binary]):
            subprocess.run(cmd, cwd=folder, check=True, capture_output=True, timeout=90)
        verified = inspect_image(project, binary)
        self.assertEqual(verified["build_id"], report["input_sha256"])
        self.board.write_text(json.dumps(report["resolved"]["board"]))
        native = self.run_cli("build", "reference")["build"]
        for ext in ("bin", "hex"):
            key = "siant-command." + ext
            self.assertEqual(verified["sha256"][key], native["sha256"][key])

    def test_relocatable_rebuild(self):
        result = self.run_cli("build", "original")
        self.assertTrue(result["build"]["verified"])
        self.assertEqual(result["capabilities"]["status"], "linked")
        self.assertFalse(result["capabilities"]["deployable"] or result["build"]["hardware_verified"])
        path = self.work / "original"
        log = read(path / "artifacts/build.json")
        for name, sha in log["sha256"].items():
            self.assertEqual(hashlib.sha256((path / "artifacts" / name).read_bytes()).hexdigest(), sha)
        binary = (path / "artifacts/siant-command.bin").read_bytes()
        sp, reset = struct.unpack_from("<II", binary)
        self.assertEqual(sp, 0x20020000)
        self.assertTrue(reset & 1 and 0x08000000 < reset < 0x08080000)
        self.assertEqual(log["affected_sectors"], [0])
        self.assertEqual(log["flash_used"], len(binary))
        self.assertEqual(log["bin_base"], 0x08000000)
        usage = self.measure("original")
        self.assertEqual(usage["binary_sha256"], log["sha256"]["siant-command.bin"])
        self.assertEqual(usage["regions"]["flash"]["span_bytes"], len(binary))
        self.assertEqual(usage["regions"]["axi_maps"]["section_bytes"], 45056)
        system = usage["regions"]["dtcm_system"]
        bss = log["sections"][".bss"]
        self.assertEqual(system["used_end"], bss["base"] + bss["bytes"])
        self.assertEqual(system["limit"], log["sections"][".stack"]["base"])
        data = log["sections"][".data"]
        diagnostic = log["sections"][".diagnostic"]
        self.assertEqual(system["gap_bytes"],
                         bss["base"] - system["begin"] - data["bytes"] - diagnostic["bytes"])
        self.measure("original", selftest=True, ok=False)
        copy = self.work / "independent copy"
        shutil.copytree(path / "project", copy)
        # No original config, project tree or CMake cache available to the second build.
        shutil.rmtree(path)
        for group in ("boards", "firmware", "targets"):
            shutil.rmtree(self.work / group)
        rebuild = self.work / "rebuild"
        for cmd in (["cmake", "-S", copy, "-B", rebuild, "-G", "Ninja"],
                    ["cmake", "--build", rebuild]):
            subprocess.run(cmd, cwd=self.work, check=True, capture_output=True, timeout=90)
        check = subprocess.run([sys.executable, copy / "verify.py", rebuild], cwd=self.work,
                               check=True, capture_output=True, text=True, timeout=20)
        verified = json.loads(check.stdout)
        for key in ("sections", "build_id", "loads", "bin_base", "entry"):
            self.assertEqual(verified[key], log[key])
        for suffix in ("hex", "bin"):
            name = "siant-command." + suffix
            self.assertEqual(log["sha256"][name], verified["sha256"][name])

    def test_preview_export_rebuild(self):
        request = dict(schema_version=1, sample="h723-lab",
                       settings=dict(rx_stream=7, tx_stream=4, tx_pin="PB10", rx_pin="PC11",
                                     uart_source="PCLK1", baud=115200, timeout_ms=50))
        process = subprocess.run([CLI, "preview"], input=json.dumps(request), cwd=self.work,
                                 capture_output=True, text=True, timeout=10, check=True)
        preview = json.loads(process.stdout)
        # Only the test owns these paths. The panel command does not write to them.
        for key, path in (("board", self.board), ("target", self.target),
                          ("firmware", self.work / "firmware/command.json")):
            path.write_text(json.dumps(preview["resolved"][key]), encoding="utf-8")
        result = self.run_cli("build", "from-panel")
        self.assertEqual(result["resources"], preview["resources"])
        self.assertEqual(result["hardware"], preview["hardware"])
        self.assertEqual(result["build"]["build_id"], preview["input_sha256"])
        self.assertFalse(result["build"]["deployable"])
        detached = self.work / "detached project"
        shutil.copytree(self.work / "from-panel/project", detached)
        build = self.work / "detached-build"
        for cmd in (["cmake", "-S", detached, "-B", build, "-G", "Ninja"],
                    ["cmake", "--build", build]):
            subprocess.run(cmd, cwd=self.work, capture_output=True, check=True, timeout=90)
        inspected = inspect_image(detached, build)
        for ext in ("bin", "hex"):
            name = "siant-command." + ext
            self.assertEqual(inspected["sha256"][name], result["build"]["sha256"][name])

    def test_stream_reroute(self):
        first = self.run_cli("build", "base")
        board = read(self.board)
        board["dma"]["rx"]["stream"] = 7
        self.board.write_text(json.dumps(board))
        second = self.run_cli("build", "rerouted")
        self.assertNotEqual(first["build"]["build_id"], second["build"]["build_id"])
        self.assertEqual(first["resources"]["dma"]["tx"], second["resources"]["dma"]["tx"])
        self.assertEqual(first["resources"]["clock"], second["resources"]["clock"])
        self.assertEqual(first["capabilities"]["node_id"], second["capabilities"]["node_id"])
        folder = self.work / "rerouted"
        header = (folder / "project/config.h").read_text()
        self.assertIn("#define RX_STREAM 7u", header)
        self.assertIn("#define RX_IRQ 47u", header)
        self.assertIn("#define RX_HANDLER DMA1_Stream7_IRQHandler", header)
        self.assertIn("#define TX_HANDLER DMA1_Stream1_IRQHandler", header)
        self.assertNotIn("DMA1_Stream0", (folder / "project/startup.S").read_text())
        self.assertNotIn("DMA1_Stream0", (folder / "artifacts/siant-command.map").read_text())
        for name, old_irq, new_irq in (("base", 47, 11), ("rerouted", 11, 47)):
            binary = (self.work / name / "artifacts/siant-command.bin").read_bytes()
            vectors = struct.unpack_from("<179I", binary)
            self.assertEqual(vectors[16 + old_irq], vectors[2])
            self.assertNotEqual(vectors[16 + new_irq], vectors[2])
            self.assertNotEqual(vectors[16 + 12], vectors[2])

    def test_other_board_layout(self):
        board = read(self.board)
        board["command"]["tx"]["pin"] = "PB10"
        board["clock"]["uart_source"] = "PCLK1"
        board["memory"].update(partition="11", flash_bytes=131072, reserved_sectors=[1, 2, 3])
        board["dma"]["rx"].update(offset=2048, bytes=1024)
        board["dma"]["tx"].update(offset=0)
        self.board.write_text(json.dumps(board))
        fw = self.work / "firmware/command.json"
        settings = read(fw)
        settings.update(optimization="-O2", axi_pool_bytes=65536, dtcm_pool_bytes=32, stack_bytes=24576)
        fw.write_text(json.dumps(settings))
        target = read(self.target)
        target["node_id"] = 31
        self.target.write_text(json.dumps(target))
        result = self.run_cli("build", "changed")
        project = self.work / "changed/project"
        header = (project / "config.h").read_text()
        self.assertIn("#define TX_PORT 1u", header)
        self.assertIn("#define UART_BRR 43u", header)
        self.assertIn("#define NODE_ID 31u", header)
        self.assertEqual(read(project / "vectors.json")["samples"][1]["request"][10:12], "1f")
        self.assertEqual(result["build"]["sections"][".axi_pool"]["bytes"], 65536)
        self.assertEqual(result["build"]["sections"][".dma_tx"]["base"], 0x30004000)
        self.assertEqual(result["build"]["sections"][".dma_rx"]["base"], 0x30004800)
        self.assertEqual(result["build"]["flash_free"], 131072 - result["build"]["flash_used"])
        areas = self.measure("changed")["regions"]
        d2 = areas["d2_dma"]
        self.assertEqual((d2["section_bytes"], d2["gap_bytes"], d2["span_bytes"], d2["tail_bytes"]),
                         (1088, 1984, 3072, 13312))
        self.assertEqual(areas["dtcm_stack"]["span_bytes"], 24576)
        self.assertEqual(areas["flash"]["capacity_bytes"], 131072)

    def test_failed_compiler_cannot_publish_stale_images(self):
        self.run_cli("build", "baseline")
        before = (self.work / "baseline/artifacts/siant-command.bin").read_bytes()
        # Version detection succeeds, but the compiler rejects every build.
        fake = self.work / "tools"
        fake.mkdir()
        wrapper = fake / "arm-none-eabi-gcc"
        wrapper.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo "fixture"; exit 0; fi\n'
                           'echo "intentional-build-failure" >&2\nexit 42\n')
        wrapper.chmod(0o755)
        env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ["PATH"])
        error = self.run_cli("build", "failed", 3, env)["error"]
        self.assertEqual(error["code"], "BUILD")
        self.assertIn("intentional-build-failure", error["message"])
        self.assertFalse((self.work / "failed").exists())
        self.assertEqual(before, (self.work / "baseline/artifacts/siant-command.bin").read_bytes())

    def test_generated_identity_and_startup_symbols(self):
        self.run_cli("build", "integrity")
        project = self.work / "integrity/project"
        output = self.work / "integrity/artifacts"
        manifest = project / "manifest.json"
        original = manifest.read_bytes()
        for name, key, value in (("capabilities.json", "deployable", True),
                                 ("capabilities.json", "hardware_verified", True),
                                 ("resources.json", "clock", {"cpu_hz": 1}),
                                 ("resolved.json", "target", {"node_id": 9})):
            with self.subTest(name=name, key=key):
                path = project / name
                old_data = path.read_bytes()
                data, expected = read(path), read(manifest)
                data[key] = value
                path.write_text(json.dumps(data))
                expected["source_sha256"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
                manifest.write_text(json.dumps(expected))
                with self.assertRaises(ImageError):
                    inspect_image(project, output)
                path.write_bytes(old_data)
                manifest.write_bytes(original)
        incomplete = read(manifest)
        del incomplete["source_sha256"]["config.h"]
        manifest.write_text(json.dumps(incomplete))
        with self.assertRaises(ImageError):
            inspect_image(project, output)
        manifest.write_bytes(original)
        linker_map = output / "siant-command.map"
        map_data = linker_map.read_bytes()
        linker_map.write_bytes(map_data.replace(b"_eitcm =", b"_wrong ="))
        with self.assertRaises(ImageError):
            inspect_image(project, output)
        linker_map.write_bytes(map_data)
        self.assertTrue(inspect_image(project, output)["verified"])

    def test_ram_loop_build_relocation_and_profile_isolation(self):
        result = self.run_cli("build-selftest", "loop")
        usage = self.measure("loop", selftest=True)
        self.assertEqual(usage["binary_sha256"], result["build"]["sha256"]["siant-selftest.bin"])
        self.assertEqual(usage["image"], "siant-selftest")
        self.measure("loop", ok=False)
        command = self.run_cli("build", "ordinary")
        self.assertNotEqual(result["build"]["build_id"], command["build"]["build_id"])
        self.assertEqual(result["capabilities"]["ops"], command["capabilities"]["ops"])
        self.assertFalse(result["capabilities"]["deployable"] or result["capabilities"]["data_port"])
        self.assertNotIn("boot_selftest", command["capabilities"])
        self.assertEqual(result["capabilities"]["boot_selftest"], "ram-loop-v1")
        check = result["build"]["boot_selftest"]
        self.assertEqual(check["status"], "linked_only")
        self.assertEqual(check["evidence_address"], result["build"]["diagnostic_address"] + 96)
        self.assertFalse(check["hardware_verified"] or check["physical_transfer"])
        self.assertEqual(result["build"]["sections"][".diagnostic"]["bytes"], 128)
        original = self.work / "loop" / "artifacts"
        self.assertFalse((original / "siant-command.bin").exists())
        command_dir = self.work / "ordinary" / "artifacts"
        project = self.work / "copied"
        shutil.copytree(self.work / "loop/project", project)
        output = self.work / "rebuilt"
        for cmd in (["cmake", "-S", project, "-B", output, "-G", "Ninja"],
                    ["cmake", "--build", output], [sys.executable, project / "verify.py", output]):
            subprocess.run(cmd, check=True, capture_output=True, timeout=90)
        for ext in ("bin", "hex"):
            key = "siant-selftest." + ext
            self.assertEqual((original / key).read_bytes(), (output / key).read_bytes())
        self.assertTrue(inspect_image(project, output)["verified"])
        for src, dst in ((project, command_dir), (self.work / "ordinary/project", original)):
            with self.assertRaises(ImageError):
                inspect_image(src, dst)
        for action in ("audit-build", "rehearse"):
            proc = subprocess.run([CLI, action, "--target", self.target, "--input", self.work / "loop"],
                                  cwd=self.work, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(json.loads(proc.stderr or proc.stdout)["ok"])
        source = project / "ram_loop.c"
        source.write_bytes(source.read_bytes() + b" /* modified */")
        with self.assertRaisesRegex(ImageError, "ram_loop.c"):
            inspect_image(project, output)

    def test_ram_loop_minimum_pools_and_other_partition(self):
        profile = self.work / "firmware/command.json"
        fw = read(profile)
        fw.update(axi_pool_bytes=64)
        profile.write_text(json.dumps(fw))
        self.assertEqual(self.run_cli("build-selftest", "toosmall", 2)["error"]["code"], "POOL")
        self.assertFalse((self.work / "toosmall").exists())
        self.assertTrue(self.run_cli("build", "small")["build"]["verified"])
        fw.update(axi_pool_bytes=96, dtcm_pool_bytes=32, optimization="-O2")
        profile.write_text(json.dumps(fw))
        board = read(self.board)
        board["memory"]["partition"] = "11"
        self.board.write_text(json.dumps(board))
        result = self.run_cli("build-selftest", "minimum")
        self.assertEqual(result["build"]["sections"][".axi_pool"]["bytes"], 96)
        self.assertEqual(result["build"]["sections"][".dtcm_pool"]["bytes"], 32)

    def test_corruption(self):
        self.run_cli("build", "good")
        project = self.work / "good/project"
        output = self.work / "good/artifacts"
        for name in ("siant-command.elf", "siant-command.hex", "siant-command.bin",
                     "siant-command.map", "config.h"):
            with self.subTest(name=name):
                path = (project if name == "config.h" else output) / name
                original = path.read_bytes()
                if name.endswith(".map"):
                    path.write_bytes(original.replace(b".dtcm_pool", b".dtcm_BAD!"))
                elif name.endswith(".elf"):
                    path.write_bytes(original[:20] + b"\0\0\0\0" + original[24:])
                else:
                    path.write_bytes(original[:-4])
                with self.assertRaises(ImageError):
                    inspect_image(project, output)
                self.measure("good", ok=False)
                path.write_bytes(original)
        self.assertTrue(inspect_image(project, output)["verified"])


if __name__ == "__main__":
    unittest.main()
