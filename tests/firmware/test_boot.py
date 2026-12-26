"""Run only freshly built, verified H723 images on a networkless Cortex-M7 CPU model."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CLI = ROOT / "tools/firmware/siant-fw"
sys.path.insert(0, str(CLI.parent))
from verify import inspect_image, unpack_elf

# https://pypi.org/project/unicorn/2.1.4/#files
WHEEL = "unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
DIGEST = "9d6e6dea140560de4ebd8446661f7ef84a357d428c14a3ef09dacd306ec8c239"


def extract(wheel, dest):
    if wheel.name != WHEEL or wheel.stat().st_size != 16436886:
        raise RuntimeError("Expected a Linux Unicorn 2.1.4 CPython x86-64 wheel")
    package = wheel.read_bytes()
    if sha256(package).hexdigest() != DIGEST:
        raise RuntimeError("Expected pinned Unicorn 2.1.4 CPython Linux x86-64 wheel")
    with ZipFile(BytesIO(package)) as files:
        for name in files.namelist():
            if not name.startswith("unicorn/") or not name.endswith((".py", "/libunicorn.so.2")):
                continue
            if ".." in Path(name).parts:
                raise RuntimeError("Invalid wheel path")
            out = dest / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(files.read(name))


def build(work, name, action, target):
    output = work / name
    subprocess.run([CLI, action, "--target", target, "--output", output], check=True,
                   stdout=subprocess.DEVNULL, timeout=60)
    project, artifacts = output / "project", output / "artifacts"
    checked = inspect_image(project, artifacts)
    image = "siant-selftest" if action == "build-selftest" else "siant-command"
    _, _, sections, symbols = unpack_elf((artifacts / (image + ".elf")).read_bytes())
    fixtures = work / "fixtures"
    shutil.copyfile(artifacts / (image + ".bin"), fixtures / (name + ".bin"))
    data = dict(symbols=symbols, sections=sections, selftest=image == "siant-selftest",
                build_id=checked["build_id"], sha256=checked["sha256"][image + ".bin"],
                resources=json.loads((project / "resources.json").read_text()),
                vectors=json.loads((project / "vectors.json").read_text()))
    (fixtures / (name + ".json")).write_text(json.dumps(data))


def run_isolated(wheel, fixtures, entry=None, *, capture=False, timeout=60, prefix_positions=1):
    """Run an in-tree test model in an isolated child. All MMIO is synthetic."""
    if type(timeout) is not int or timeout < 1 or timeout > 600:
        raise ValueError("Isolation timeout must be 1..600 seconds")
    model = HERE / "m7/boot_model.py"
    entry = Path(entry).resolve() if entry is not None else model
    if not entry.is_relative_to(ROOT) or entry.suffix != ".py":
        raise ValueError("Expected a repository test module")
    if type(prefix_positions) is not int or not 1 <= prefix_positions <= 7:
        raise ValueError("Expected 1..7 prefix positions")
    if prefix_positions > 1:
        if entry != HERE/"port/model.py":
            raise ValueError("Only isolated external ARM replay accepts a prefix")
        timeout *= prefix_positions
    with TemporaryDirectory(prefix="siant-unicorn-") as temp:
        package = Path(temp) / "package"
        extract(Path(wheel), package)
        args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
                "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib", "--ro-bind", "/lib64", "/lib64",
                "--ro-bind", package, "/package", "--ro-bind", Path(fixtures).resolve(), "/fixtures",
                "--ro-bind", model, "/boot_model.py", "--ro-bind", entry, "/entry.py",
                "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--chdir", "/tmp",
                "/usr/bin/python3", "-I", "-B", "-S", "/entry.py"]
        return subprocess.run(args, check=True, stdin=subprocess.DEVNULL, timeout=timeout,
                              stdout=subprocess.PIPE if capture else None).stdout


def main():
    with TemporaryDirectory(prefix="siant-boot-") as temp:
        work = Path(temp)
        fixtures = work / "fixtures"
        fixtures.mkdir()
        target = ROOT / "configs/targets/node0.json"
        build(work, "command", "build", target)
        build(work, "loop", "build-selftest", target)
        board = json.loads((ROOT / "configs/boards/h723-lab.json").read_text())
        profile = json.loads((ROOT / "configs/firmware/command.json").read_text())
        board["clock"]["uart_source"] = "PCLK1"
        board["memory"]["partition"] = "11"
        board["dma"]["rx"].update(stream=7, bytes=544, offset=1024)
        board["dma"]["tx"].update(stream=5, offset=0)
        board["command"]["tx"]["pin"] = "PB10"
        board["command"]["rx"]["pin"] = "PC11"
        profile.update(axi_pool_bytes=65536, optimization="-O2")
        target = json.loads(target.read_text())
        target.update(node_id=31, target_id="unit31", board="board.json", firmware="profile.json")
        for name, obj in (("board", board), ("profile", profile), ("target", target)):
            (work / (name + ".json")).write_text(json.dumps(obj))
        build(work, "remapped", "build-selftest", work / "target.json")
        run_isolated(sys.argv[1], fixtures)


if __name__ == "__main__":
    main()
