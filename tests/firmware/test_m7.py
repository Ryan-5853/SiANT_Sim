"""Compile the freestanding Cortex-M7 library and replay host oracles under MPS2 AN500."""
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import test_compute

HERE = Path(__file__).resolve().parent
RUNTIME = HERE.parents[1] / "firmware/runtime"
ROOT = HERE.parents[1]
TOOLCHAIN = ROOT / "firmware/h723/arm-none-eabi.cmake"
LIBRARY = "sdk/lib/libsiant-compute.a"
ARCH = ["-mcpu=cortex-m7", "-mthumb", "-mfpu=fpv5-d16", "-mfloat-abi=hard"]
FLAGS = [*ARCH, "-Os", "-std=c11", "-ffreestanding", "-Wall", "-Wextra", "-Werror",
         "-fstack-usage", "-fdata-sections", "-ffunction-sections", "-ffp-contract=off", "-fno-fast-math",
         "-I", RUNTIME, "-I", HERE, "-I", ROOT / "firmware/selftest", "-I", ROOT / "firmware/bench"]
QEMU_SHA256 = "bf53f97051acb4534d77976099784d98399776408d11507b27c2f9e047f1768c"


class Recorder(test_compute.Compute):
    actions = []

    def setUp(self):
        self.actions.append(("INIT", "", self.id()))
        super().setUp()

    def line(self, text):
        result = super().line(text)
        self.actions.append((text, result, self.id()))
        return result


def record_tape(driver, path):
    """Only known fixture operations, with expected replies checked before emulation."""
    if path.stat().st_size > 4 << 20:
        raise ValueError("Tape too large")
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if not records:
        raise ValueError("Empty replay tape")
    frames = resets = retries = reads = zeros = writes = 0
    commands = []
    for item in records:
        if set(item) != {"command", "expected", "label"} or not all(type(v) is str for v in item.values()):
            raise ValueError("Expected one command, expected response and label per line")
        cmd = item["command"]
        if re.fullmatch(r"W [0-9]{1,7} (?:[0-9a-f]{2})+", cmd):
            writes += 1
        elif re.fullmatch(r"R [0-9]{1,7} [0-9]{1,5}", cmd):
            size = int(cmd.split()[2])
            if not size or size % 4 or size > 65536:
                raise ValueError("Expected bounded F32 readback")
            reads += size // 4
        elif re.fullmatch(r"5341(?:[0-9a-f]{2}){50,530}", cmd):
            frames += 1
            if commands and cmd == commands[-1]:
                retries += 1
            elif len(cmd) == 104 and cmd[32:34] == "02":
                resets += 1
        else:
            raise ValueError("Unexpected tape command")
        commands.append(cmd)
    answers = subprocess.run([driver], input="\n".join(commands) + "\n", capture_output=True, text=True,
                             check=True, timeout=30).stdout.splitlines()
    if not reads or not writes or not frames or len(records) != len(answers):
        raise ValueError("Incomplete tape or host exchange")
    Recorder.actions.append(("INIT", "", path.name))
    for item, answer in zip(records, answers):
        expected, cmd = item["expected"], item["command"]
        if answer != expected:
            if not cmd.startswith("R ") or len(expected) != len(answer):
                raise ValueError("Host reply mismatch: " + item["label"])
            for j in range(0, len(answer), 8):
                x, y = answer[j:j+8], expected[j:j+8]
                if x != y:
                    if {x, y} != {"00000000", "00000080"}:
                        raise ValueError("Host F32 mismatch: " + item["label"])
                    zeros += 1  # JSON normalization. The embedded oracle uses the original host bits.
        if answer in ("!", "-") or (cmd.startswith("R ") and len(answer) != 2 * int(cmd.split()[2])):
            raise ValueError("Unexpected empty reply")
        Recorder.actions.append((cmd, answer, f"{path.name} {item['label']}"))
    return dict(tape=path.name, batches=frames - retries - resets, resets=resets, retries=retries, floats=reads,
                host_json_signed_zeros=zeros, writes=writes, sha256=sha256(path.read_bytes()).hexdigest())


def trace(driver, tapes):
    test_compute.DRIVER = driver
    Recorder.actions.clear()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Recorder)
    outcome = unittest.TextTestRunner().run(suite)
    if not outcome.wasSuccessful() or outcome.skipped:
        raise RuntimeError("The host reference did not pass")
    if len(tapes) > 6:
        raise ValueError("At most six Tiny fixture tapes per emulation")
    summaries = [record_tape(driver, path) for path in tapes]
    data = bytearray()
    for text, answer, _ in Recorder.actions:
        kind = text[0]
        addr = length = 0
        sent = expected = b""
        if text in ("INIT", "FAULT"):
            pass
        elif text == "STATS":
            expected = struct.pack("<4I", *map(int, answer.split()))
        elif kind in "LRW":
            _, at, body = text.split()
            addr = int(at)
            if kind == "W":
                sent = bytes.fromhex(body)
            else:
                length = int(body)
                expected = b"" if answer == "!" else bytes.fromhex(answer)
        else:
            kind = "P"
            sent = bytes.fromhex(text)
            expected = b"" if answer == "-" else bytes.fromhex(answer)
        data.extend(struct.pack("<B4I", ord(kind), addr, length, len(sent), len(expected)))
        data.extend(sent + expected)
    if len(data) > 3 << 20:
        raise ValueError('Replay exceeds the MPS2 fixture budget')
    return bytes(data), summaries


def run(folder, *args, timeout=30):
    command = subprocess.run(args, cwd=folder, capture_output=True, text=True, timeout=timeout)
    if command.returncode:
        raise RuntimeError(f"{args[0]} failed {command.returncode}\n{command.stdout}\n{command.stderr}")
    return command.stdout


def library(folder):
    run(folder, "cmake", "-G", "Ninja", "-S", RUNTIME, "-B", "runtime-build",
        f"-DCMAKE_TOOLCHAIN_FILE={TOOLCHAIN}")
    run(folder, "cmake", "--build", "runtime-build", "-j2")
    run(folder, "cmake", "--install", "runtime-build", "--prefix", folder / "installed")
    (folder / "installed").rename(folder / "sdk")  # Catch hard-coded paths.
    manifest = json.loads((folder / "sdk/share/siant/compute.json").read_text())
    digest = sha256((folder / LIBRARY).read_bytes()).hexdigest()
    if manifest["archive_sha256"] != digest or manifest["hardware_verified"] or manifest["deployable"] or (
            manifest["startup"] or manifest["physical_transport"] is not None):
        raise RuntimeError("Incorrect offline capability declaration")
    sources = {"command.c", "stream.c", "compute.c", "layout.c", "kernels.c", "port_hal.c", "command.h",
               "stream.h", "compute.h", "port_hal.h", "compute_internal.h", "CMakeLists.txt", "describe.cmake"}
    if set(manifest["source_sha256"]) != sources:
        raise RuntimeError("Missing SDK source digest")
    for name, expected in manifest["source_sha256"].items():
        if Path(name).name != name or sha256((RUNTIME / name).read_bytes()).hexdigest() != expected:
            raise RuntimeError("Unexpected SDK input " + name)
    names = ("NOP HALT RESET REPORT WAIT SIGNAL LOAD STORE COPY FILL LOAD_ASYNC STORE_ASYNC "
             "DOT GEMV GEMM ADD MUL SCALE RMSNORM SOFTMAX SILU ROPE QUANTIZE DEQUANTIZE "
             "ATT_STEP ATT_END UNPACK4").split()
    if manifest["ops"] != names or manifest["line_bytes"] != 32 or manifest["dma_channels"] != 1:
        raise RuntimeError("Unexpected ISA capability set")
    # Retain the command stream and compute entry points and all math dependencies. This link-only
    # check has no boot vector, startup code or physical IO.
    run(folder, "arm-none-eabi-gcc", *ARCH, "-nostdlib", "-Wl,-e,fw_compute_request,-u,fw_compute_init",
        "-Wl,-u,fw_hal_init,-u,fw_hal_take,-u,fw_stream_push",
        "-Wl,--gc-sections,--build-id=none,-Map=check.map", LIBRARY, "-lm", "-lc", "-lgcc",
        "-o", "check.elf")
    symbols = run(folder, "arm-none-eabi-nm", "check.elf")
    for symbol in ("fw_compute_init", "fw_compute_request", "fw_kernel", "fw_layout", "fw_crc32",
                   "fw_hal_init", "fw_hal_take", "fw_stream_push", "fw_stream_dispatch"):
        if not re.search(r" T " + symbol + "$", symbols, re.M):
            raise RuntimeError("Missing linked symbol " + symbol)
    if run(folder, "arm-none-eabi-nm", "-u", "check.elf").strip():
        raise RuntimeError("Unresolved math or runtime dependency")
    if re.search(r"\b(?:malloc|calloc|realloc|free|_sbrk|_write|Reset_Handler|main)$", symbols, re.M):
        raise RuntimeError("Unexpected heap, startup or operating system symbols")
    frames = []
    for path in (folder / "runtime-build/CMakeFiles/compute.dir").glob("*.su"):
        for line in path.read_text().splitlines():
            name, size, mode = line.split("\t")
            if mode != "static":
                raise RuntimeError("Unbounded stack " + name)
            frames.append((int(size), name.split(":")[-1]))
    largest, function = max(frames)
    if largest > 2048:
        raise RuntimeError("Stack frame exceeds 2 KiB")
    size = run(folder, "arm-none-eabi-size", "check.elf").splitlines()[-1].split()
    run(folder, "arm-none-eabi-gcc", *FLAGS, "-c", ROOT / "firmware/bench/dot.c", "-o", "dot.o")
    for module in ("bench", "counter"):
        run(folder, "arm-none-eabi-gcc", *FLAGS, "-c", ROOT / f"firmware/bench/{module}.c", "-o", f"{module}.o")
    instructions = run(folder, "arm-none-eabi-objdump", "-d", "dot.o").lower()
    if (len(re.findall(r"\bsmlad\b", instructions)) < 2 or len(re.findall(r"\bsxtb16\b", instructions)) < 4 or
            len(re.findall(r"\bror\s+#8\b", instructions)) < 2):
        raise RuntimeError("Q8 prototype missing signed extraction, rotation or dual multiply-add")
    return dict(arm_dsp_prototype="compiled_only", arch="cortex-m7", hard_float="fpv5-d16", text_bytes=int(size[0]), data_bytes=int(size[1]),
                bss_bytes=int(size[2]), largest_frame=largest, function=function,
                archive_sha256=digest,
                hardware_verified=False, deployable=False)


def replay(folder, driver, root, tapes):
    qemu = root / "usr/bin/qemu-system-arm"
    if sha256(qemu.read_bytes()).hexdigest() != QEMU_SHA256:
        raise RuntimeError("Expected the pinned Ubuntu Jammy QEMU 6.2.0 binary")
    data, summaries = trace(driver, tapes)
    (folder / "trace.bin").write_bytes(data)
    run(folder, "arm-none-eabi-gcc", *FLAGS, "-c", HERE / "m7/runner.c", "-o", "runner.o")
    run(folder, "arm-none-eabi-gcc", *FLAGS, "-c", ROOT / "firmware/selftest/ram_loop.c", "-o", "ram_loop.o")
    run(folder, "arm-none-eabi-gcc", *ARCH, "-c", HERE / "m7/fixture.S", "-o", "fixture.o")
    run(folder, "arm-none-eabi-gcc", *ARCH, "-nostdlib", "-Wl,--gc-sections,--build-id=none,-Map=lab.map",
        "-T", HERE / "m7/mps2.ld", "runner.o", "ram_loop.o", "dot.o", "bench.o", "counter.o", "fixture.o", LIBRARY, "-lm", "-lc", "-lgcc",
        "-o", "lab.elf")
    # No network, device passthrough, writable host paths or caller-supplied
    # firmware. BKPT semihosting in this locally compiled runner prints and exits.
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib", "--ro-bind", "/lib64", "/lib64",
           "--ro-bind", root, "/qemu", "--ro-bind", folder / "lab.elf", "/lab.elf",
           "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--chdir", "/tmp", "--setenv", "HOME", "/tmp",
           "--setenv", "LD_LIBRARY_PATH", "/qemu/usr/lib/x86_64-linux-gnu:/qemu/lib/x86_64-linux-gnu",
           "/qemu/usr/bin/qemu-system-arm", "-M", "mps2-an500", "-cpu", "cortex-m7", "-nodefaults",
           "-no-user-config", "-nic", "none", "-monitor", "none", "-serial", "none", "-display", "none",
           "-semihosting-config", "enable=on,target=native", "-kernel", "/lab.elf"]
    result = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    log = result.stderr + result.stdout
    fail = re.search("FAIL ([0-9a-f]{8})", log)
    if fail and int(fail[1], 16):
        index = int(fail[1], 16) - 1
        print("Failure", index, repr(Recorder.actions[index])[:500], file=sys.stderr)
    if (result.returncode or "BENCH 00000197" not in log or "DSP Q8 -118 OK" not in log or "HAL checks OK" not in log or "RAM loop 41100000\n41200000" not in log
            or f"PASS {len(Recorder.actions):08x}" not in log):
        raise RuntimeError("MPS2 replay failed: " + log)
    return dict(machine="mps2-an500", hal_checks=True, synthetic_bench_cases=407, dsp_q8=-118, mcu_transport="byte_stream", tapes=summaries, actions=len(Recorder.actions), cpuid=re.search("CPUID ([0-9a-f]{8})", log)[1],
                fixture_sha256=sha256(data).hexdigest(), elf_sha256=sha256((folder / "lab.elf").read_bytes()).hexdigest())


def main():
    with TemporaryDirectory(prefix="siant-m7-") as temp:
        folder = Path(temp)
        result = library(folder)
        if len(sys.argv) > 1:
            result["qemu"] = replay(folder, Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(),
                                    [Path(name) for name in sys.argv[3:]])
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
