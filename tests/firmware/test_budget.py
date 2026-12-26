"""Link the relocated compute SDK inside each native memory envelope, without booting."""
import json
from pathlib import Path
import re
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
import unittest

from test_m7 import HERE, ROOT, TOOLCHAIN, library, run

sys.path.insert(0, str(ROOT / "tools/firmware"))
from verify import unpack_elf


class Budget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory(prefix="siant-budget-")
        cls.addClassCleanup(temp.cleanup)
        cls.work = Path(temp.name)
        cls.proof = library(cls.work)
        # The previously used build directory may not participate in consumption.
        (cls.work / "runtime-build").rename(cls.work / "unavailable")
        cls.sdk = cls.work / "sdk"
        public = sorted(p.name for p in (cls.sdk / "include/siant").iterdir())
        if public != ["command.h", "compute.h", "port_hal.h", "stream.h"]:
            raise RuntimeError("Unexpected SDK headers")
        for path in cls.sdk.rglob("*"):
            if path.is_file() and (path.suffix in {".elf", ".bin", ".hex"} or
                                   any(str(p).encode() in path.read_bytes() for p in (ROOT, cls.work))):
                raise RuntimeError("Boot artifact or absolute build dependency in SDK")

    def project(self, part, suffix=""):
        folder = self.work / (part + suffix)
        folder.mkdir()
        board = json.loads((ROOT / "configs/boards/h723-lab.json").read_text())
        profile = json.loads((ROOT / "configs/firmware/command.json").read_text())
        target = json.loads((ROOT / "configs/targets/node0.json").read_text())
        board["memory"]["partition"] = part
        profile["axi_pool_bytes"] -= int(part, 2) * 65536
        target.update(board="board.json", firmware="profile.json")
        for name, obj in (("target", target), ("board", board), ("profile", profile)):
            (folder / (name + ".json")).write_text(json.dumps(obj))
        run(folder, ROOT / "tools/firmware/siant-fw", "generate", "--target", "target.json",
            "--output", "native")
        project = folder / "native/project"
        for name in ("board.h", "config.h"):
            copyfile(project / name, folder / name)
        # Preserve the MEMORY declarations and linker assertions. The vector
        # space is a hole, and no reset handler or startup code is supplied.
        ld = (project / "h723.ld").read_text().replace("ENTRY(Reset_Handler)", "ENTRY(fw_hal_init)")
        ld = ld.replace(".isr_vector : { KEEP(*(.isr_vector)) }",
                        ".isr_vector (NOLOAD) : { . += (16 + 163) * 4; }")
        self.assertIn(".isr_vector (NOLOAD)", ld)
        (folder / "budget.ld").write_text(ld)
        run(folder, "cmake", "-G", "Ninja", "-S", HERE / "m7/budget", "-B", "consumer",
            f"-DCMAKE_TOOLCHAIN_FILE={TOOLCHAIN}", f"-DSDK={self.sdk}", f"-DPROFILE={folder}")
        return folder, json.loads((project / "resources.json").read_text())

    def test_all_shared_partitions(self):
        for part in ("00", "01", "10", "11"):
            with self.subTest(part=part):
                folder, resources = self.project(part)
                run(folder, "cmake", "--build", "consumer")
                elf = (folder / "consumer/budget.elf").read_bytes()
                _, _, sections, symbols = unpack_elf(elf)
                self.assertNotIn("Reset_Handler", symbols)
                self.assertTrue(sections[".isr_vector"]["noload"])
                self.assertEqual(sections[".isr_vector"]["bytes"], (16 + 163) * 4)
                for name in ("fw_compute_request", "fw_hal_init", "fw_hal_take", "fw_stream_push",
                             "fw_kernel", "application"):
                    self.assertIn(name, symbols)
                memory = resources["memory"]
                for name, p in memory["pools"].items():
                    region = sections["." + name + "_pool"]
                    self.assertTrue(region["noload"])
                    self.assertEqual((region["base"], region["bytes"]), (p["physical_base"], p["bytes"]))
                for name, item in resources["dma"].items():
                    region = sections[".dma_" + name]
                    self.assertTrue(region["noload"])
                    self.assertEqual((region["base"], region["bytes"]), (item["address"], item["bytes"]))
                axi, dtcm = (memory["pools"][p] for p in ("axi", "dtcm"))
                maps, stack = sections[".valid"], sections[".stack"]
                self.assertEqual(maps["base"], axi["physical_base"] + axi["bytes"])
                self.assertEqual(maps["bytes"], (axi["bytes"] + dtcm["bytes"]) // 8)
                self.assertEqual(stack["bytes"], memory["stack_bytes"])
                self.assertEqual(stack["base"] + stack["bytes"], 0x20020000)
                system_end = sections[".bss"]["base"] + sections[".bss"]["bytes"]
                self.assertGreaterEqual(sections[".data"]["base"], dtcm["physical_base"] + dtcm["bytes"])
                self.assertLessEqual(system_end, stack["base"])
                self.assertLessEqual(maps["bytes"], axi["reserved_bytes"])
                print(json.dumps(dict(partition=part, library=self.proof["archive_sha256"],
                                      axi_pool=axi["bytes"], dtcm_pool=dtcm["bytes"], bitmap=maps["bytes"],
                                      free_axi=axi["reserved_bytes"] - maps["bytes"],
                                      stack=stack["bytes"], free_system=stack["base"] - system_end,
                                      uart=sections[".dma_rx"]["bytes"] + sections[".dma_tx"]["bytes"],
                                      hardware_verified=False, deployable=False)))

    def test_insufficient_system_memory_is_rejected(self):
        folder, _ = self.project("00", "-overflow")
        ld = folder / "budget.ld"
        text, count = re.subn(r"(SYSTEM\s+\(rw\)\s+:[^\n]*LENGTH = )[^\n]+", r"\g<1>32", ld.read_text())
        self.assertEqual(count, 1)
        ld.write_text(text)
        with self.assertRaisesRegex(RuntimeError, r"(?s)SYSTEM.*overflow"):
            run(folder, "cmake", "--build", "consumer")


if __name__ == "__main__":
    unittest.main()
