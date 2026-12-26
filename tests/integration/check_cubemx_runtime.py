"""Build both pinned CubeMX command projects and check their actual images in CPU isolation."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/boards"))
sys.path.insert(0, str(ROOT/"tests/firmware"))
import cubemx_command as bridge
from cubemx_lab import NAME, digest, require
from test_boot import run_isolated


def fixture(out, name, fixtures):
    doc = json.loads((out/"command-report.json").read_text())
    identity = json.loads((out/"identity.json").read_text())
    for f, field in (("identity", "identity"), ("vectors", "vectors"), ("cubemx-evidence", "cubemx_evidence")):
        require(digest(out/(f+".json")) == doc[field+"_sha256"], f"broken link to {f}")
    image = out/"arm-build"/NAME
    for ext in (".elf", ".bin", ".hex"):
        require(doc["build"]["sha256"][NAME+ext] == digest(image.with_suffix(ext)), f"different {ext}")
    nm = subprocess.check_output(["arm-none-eabi-nm", "-n", image.with_suffix(".elf")], text=True)
    symbols = {k: int(a, 16) for a, k in re.findall(r"^([a-f0-9]+) \w (\w+)$", nm, re.M)}
    require("milliseconds" not in symbols, "tick counter conflict")
    symbols["milliseconds"] = symbols["uwTick"]  # same binding as the command entry
    meta = dict(symbols=symbols, selftest=False, sha256=doc["build"]["sha256"][NAME+".bin"],
                sections=doc["build"]["runtime"]["fixed_segments"], resources=identity["resources"],
                build_id=doc["build_id"], vectors=json.loads((out/"vectors.json").read_text()))
    (fixtures/(name+".json")).write_text(json.dumps(meta), encoding="utf-8")
    shutil.copyfile(image.with_suffix(".bin"), fixtures/(name+".bin"))


def check(source, destination, st, wheel):
    with TemporaryDirectory(prefix="siant-hal-") as temp:
        work = Path(temp)
        fixtures = work/"fixtures"
        fixtures.mkdir()
        if destination:
            destination.mkdir(parents=True)
        for rx in (0, 2):
            name = "rx"+str(rx)
            out = (destination or work)/("hal-command-"+name)
            result = bridge.build(st, source/("hal-tick-"+name), out, rx)
            require(result["command_runtime_linked"] and not result["deployable"] and
                    result["clean_rebuild_match"] == ["bin", "hex"] and result["rx_stream"] == rx and
                    result["ops"] == ["NOP", "HALT", "RESET", "REPORT", "COPY", "FILL"], "command evidence")
            print(name, result["build"]["flash_bytes"], result["build"]["runtime"], flush=True)
            if wheel:
                fixture(out, name, fixtures)
        if wheel:
            entry = Path(__file__).with_name("hal_model.py")
            data = run_isolated(wheel, fixtures, entry, capture=True)
            records = [json.loads(line) for line in data.splitlines()]
            require(len(records) == 3 and all(r["scope"] == "synthetic_mmio" and
                    r["hardware_verified"] is False for r in records), "wrong MMIO evidence")
            require(records[2]["double_probe"] is True and all(
                    type(r["cpu_model"]) is int and r["cpu_model"] == records[2]["cpu_model"]
                    for r in records), "unverified processor model")
            for name, row in zip(("rx0", "rx2"), records[:2], strict=True):
                project = (destination or work)/("hal-command-"+name)
                require(row["name"] == name and row["frames"] == 87 and row["turns"] == 2
                        and row["ticks"] == 20 and row["sha256"] == digest(project/"arm-build"/(NAME+".bin")),
                        "wrong command coverage")
                row["command_report_sha256"] = digest(project/"command-report.json")
            failures = records[2]["failures_checked"]
            require(len(set(failures)) == len(failures) == 18, "incomplete fault matrix")
            report = dict(schema_version=1, kind="cubemx-command-boot", scope="synthetic_mmio",
                          cpu_model="Cortex-M7", cpu_model_verified=True, double_probe="vcvt.f64.f32",
                          hardware_verified=False, deployed=False, deployable=False, images=records[:2],
                          failures_checked=failures, wheel_sha256=digest(wheel), fixture_sha256=digest(entry),
                          base_fixture_sha256=digest(ROOT/"tests/firmware/m7/boot_model.py"))
            print(json.dumps(report))
            if destination:
                (destination/"runtime_boot.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--st-root", type=Path, required=True)
    p.add_argument("--boards", type=Path, help="parent of hal-tick-rx0 and hal-tick-rx2")
    p.add_argument("--wheel", type=Path, help="enable isolated synthetic MMIO")
    p.add_argument("--output", type=Path, help="retain both projects under a new directory")
    args = p.parse_args()
    check((args.boards or args.st_root/"boards").resolve(), args.output.resolve() if args.output else None,
          args.st_root.resolve(), args.wheel.resolve() if args.wheel else None)
