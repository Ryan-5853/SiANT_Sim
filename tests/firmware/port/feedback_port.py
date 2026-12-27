"""Trusted Linux test entry for live greedy feedback. No replay tapes or physical I/O."""
import contextlib
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT/"tools/models")]
import siant_image as assets
import test_ospi as port
from test_boot import extract

CONTROLLER = ROOT/"tests/integration/firmware_feedback.py"
ENGINE = "siant-feedback-engine"
FIELDS = {"model", "precision", "schedule", "prompt_ids", "max_new_tokens", "eos_id", "image_sha256"}
PROMPTS = {"tiny-dense": ([2, 5, 7], None), "tiny-zero": ([2, 5, 0], 0),
           "smollm2": ([504, 3575, 282, 4649, 314], 0)}
require = assets.require


def _settings(config, manifest, rx):
    """Freeze the only permitted user inputs. No continuation or controller answers."""
    require(rx is None or type(rx) is int and rx in (0, 2), "expected direct, RX0 or RX2")
    require(type(config) is dict and config.keys() == FIELDS, "unexpected feedback fields")
    model, precision, schedule = (config[k] for k in ("model", "precision", "schedule"))
    require(type(model) is str and model in PROMPTS, "unsupported feedback model")
    require(type(precision) is str and precision in ("f32", "w8a8", "w4a8"), "unsupported precision")
    require(type(schedule) is str and schedule in ("pipeline", "paired"), "unsupported schedule")
    expected, eos = PROMPTS[model]
    ids = config["prompt_ids"]
    require(type(ids) is list and len(ids) == len(expected) and all(type(v) is int for v in ids)
            and ids == expected, "unexpected prompt")
    require(type(config["max_new_tokens"]) is int and config["max_new_tokens"] == 3, "expected three new tokens")
    require(type(config["eos_id"]) is type(eos) and config["eos_id"] == eos, "unexpected EOS")
    digest = config["image_sha256"]
    if model == "smollm2":
        require(isinstance(manifest, Path), "SmolLM2 requires a local manifest")
        require(type(digest) is str and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest),
                "invalid image SHA-256")
    else:
        require(manifest is None and digest is None, "Tiny cannot use an image")
    return dict(model=model, precision=precision, schedule=schedule, prompt_ids=list(expected),
                max_new_tokens=3, eos_id=eos, image_sha256=digest)


def _copy(stream, target, size):
    with target.open("xb") as dst:
        remaining = size
        while remaining:
            block = stream.read(min(remaining, 1 << 20))
            require(block, "input shrank during staging")
            dst.write(block)
            remaining -= len(block)
        require(not stream.read(1), "input grew during staging")


def _stage_engine(engine, out):
    # The caller supplies its trusted, freshly compiled engine. An ELF header
    # identifies the format and architecture; it is not an authenticity proof.
    require(isinstance(engine, Path) and engine.name == ENGINE, "expected siant-feedback-engine")
    staged = out/ENGINE
    with assets.checked_open(engine) as f:
        info = os.fstat(f.fileno())
        require(info.st_mode & 0o111 and not info.st_mode & (stat.S_ISUID | stat.S_ISGID),
                "expected an unprivileged executable")
        header = f.read(64)
        require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01", "expected ELF64 little-endian")
        kind, cpu, version, entry, table = struct.unpack_from("<HHIQQ", header, 16)
        block, count = struct.unpack_from("<HH", header, 54)
        require(kind in (2, 3) and cpu == 62 and version == 1 and entry and table >= 64 and
                block == 56 and count > 0 and table+count*block <= info.st_size, "expected Linux x86-64 engine")
        f.seek(0)
        _copy(f, staged, info.st_size)
    staged.chmod(0o500)


def _stage_image(manifest, config, out):
    data = assets.load_manifest(manifest, verify_image=True)
    spec = data["image"]
    require(data["precision"] == config["precision"] and data["model_id"] == assets.MODEL
            and spec["sha256"] == config["image_sha256"] and spec["file"] == "weights.bin",
            "manifest disagrees with feedback inputs")
    staged = out/"weights.bin"
    with assets.checked_open(manifest.parent/"weights.bin", size=spec["bytes"]) as f:
        _copy(f, staged, spec["bytes"])
    require(assets.file_digest(staged, spec["bytes"]) == config["image_sha256"], "staged image checksum mismatch")


def _firmware(work, st_root, rx, out):
    # build() verifies the pinned ST driver sources and the SDK. Keep its
    # existing one-line header, but never mount its build directory.
    with contextlib.redirect_stdout(StringIO()) as buf:
        fixture = port.build(work, st_root.resolve(strict=True), rx)
    header = assets.read_json(buf.getvalue().encode())
    require(header["uart_rx_stream"] == rx and header["hardware_verified"] is False and
            header["deployable"] is False and header["physical_protocol"] is None, "unexpected M7 capabilities")
    for name in ("port.json", "port.elf"):
        shutil.copyfile(fixture/name, out/name)
    require(sha256((out/"port.elf").read_bytes()).hexdigest() == header["elf_sha256"], "staged M7 mismatch")
    if rx is not None:
        shutil.copyfile(fixture/"native_uart.py", out/"native_uart.py")
    # Same C peer as test_ospi.add_cluster. Do not create its static captures.
    runtime = ROOT/"firmware/runtime"
    sources = [runtime/(n+".c") for n in ("command", "stream", "compute", "layout", "kernels", "port_hal")]
    port.run(work, "cc", "-std=c11", "-fPIC", "-shared", "-O2", "-Wall", "-Wextra", "-Werror",
             "-ffp-contract=off", "-fno-fast-math", "-I", runtime, *sources, HERE.parent/"replay.c",
             "-lm", "-o", out/"peer.so")
    for source, name in ((HERE.parent/"replay.py", "fw_replay.py"), (HERE/"arm_cluster.py", "arm_cluster.py"),
                         (HERE/"model.py", "model.py"), (CONTROLLER, "firmware_feedback.py")):
        require(source.is_file() and not source.is_symlink(), "missing trusted source " + name)
        shutil.copyfile(source, out/name)
    return header


def _isolate(out, package, cfg):
    # Fixed Linux x86-64 interpreter, stdlib and runtime libraries only. Each
    # invocation gets its own PID/network namespaces and an empty writable tmpfs.
    python = Path("/usr/bin/python3").resolve(strict=True)
    stdlib = Path("/usr/lib")/python.name
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
               "--ro-bind", python, "/usr/bin/python3", "--ro-bind", stdlib, stdlib,
               "--ro-bind", "/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu",
               "--ro-bind", "/lib64/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2",
               "--ro-bind", package, "/package", "--ro-bind", out, "/fixtures",
               "--ro-bind", HERE.parent/"m7/boot_model.py", "/boot_model.py",
               "--ro-bind", HERE/"feedback_entry.py", "/entry.py",
               "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--remount-ro", "/", "--chdir", "/tmp",
               "/usr/bin/python3", "-I", "-B", "-S", "/entry.py"]
    # The last generated token is returned without another decode. The wall
    # watchdog is independent of the existing per-call M7 instruction guards.
    positions = len(cfg["prompt_ids"]) + cfg["max_new_tokens"] - 1
    require(1 <= positions <= 7, "feedback position budget")
    # Tiny has always used one 600-second watchdog for the entire case.
    budget = 600*positions if cfg["model"] == "smollm2" else 600
    child = subprocess.run(command, check=True, close_fds=True, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, timeout=budget)
    return assets.read_json(child.stdout)


def run_arm(engine, manifest, config, st_root, wheel, rx):
    """Return the original test_ospi header and unmodified JSON result of execute()."""
    cfg = _settings(config, manifest, rx)
    with TemporaryDirectory(prefix="siant-feedback-") as temp:
        work = Path(temp)
        out = work/"ro"
        out.mkdir()
        _stage_engine(engine, out)
        if manifest is not None:
            _stage_image(manifest, cfg, out)
        extract(wheel, work/"package")
        (out/"config.json").write_text(assets.canonical(cfg), encoding="utf-8")
        header = _firmware(work, st_root, rx, out)
        return header, _isolate(out, work/"package", cfg)
