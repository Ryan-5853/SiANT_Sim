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


def fixture(out, name, fixtures, ram_selftest):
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
    require(identity["profile"] == ("h723ze-cubemx-ram-test-v1" if ram_selftest else "h723ze-cubemx-command-v1")
            and doc["driver"] == ("h723ze-cubemx-hal-ram-v1" if ram_selftest else "h723ze-cubemx-hal-v1")
            and doc.get("ram_boot_check", False) is ram_selftest, "wrong profile")
    meta = dict(symbols=symbols, selftest=ram_selftest, sha256=doc["build"]["sha256"][NAME+".bin"],
                sections=doc["build"]["runtime"]["fixed_segments"], resources=identity["resources"],
                build_id=doc["build_id"], vectors=json.loads((out/"vectors.json").read_text()))
    (fixtures/(name+".json")).write_text(json.dumps(meta), encoding="utf-8")
    shutil.copyfile(image.with_suffix(".bin"), fixtures/(name+".bin"))


def check(source, destination, st, wheel, *, ram_selftest=False):
    prefix = "hal-ram-" if ram_selftest else "hal-command-"
    with TemporaryDirectory(prefix="siant-hal-") as temp:
        work = Path(temp)
        fixtures = work/"fixtures"
        fixtures.mkdir()
        if destination:
            destination.mkdir(parents=True)
        for rx in (0, 2):
            name = "rx"+str(rx)
            out = (destination or work)/(prefix+name)
            result = bridge.build(st, source/("hal-tick-"+name), out, rx, ram_selftest=ram_selftest)
            require(result["command_runtime_linked"] and not result["deployable"] and
                    result["clean_rebuild_match"] == ["bin", "hex"] and result["rx_stream"] == rx and
                    result["ops"] == ["NOP", "HALT", "RESET", "REPORT", "COPY", "FILL"], "command evidence")
            print(name, result["build"]["flash_bytes"], result["build"]["runtime"], flush=True)
            if wheel:
                fixture(out, name, fixtures, ram_selftest)
        if wheel:
            entry = Path(__file__).with_name("hal_model.py")
            data = run_isolated(wheel, fixtures, entry, capture=True)
            records = [json.loads(line) for line in data.splitlines()]
            require(len(records) == (5 if ram_selftest else 3) and all(r["scope"] == "synthetic_mmio" and
                    r["hardware_verified"] is False for r in records), "wrong MMIO evidence")
            require(records[-1]["double_probe"] is True and all(
                    type(r["cpu_model"]) is int and r["cpu_model"] == records[-1]["cpu_model"] == 10
                    for r in records), "unverified processor model")
            images = records[:-1:2] if ram_selftest else records[:-1]
            if ram_selftest:
                for row, proof in zip(images, records[1:-1:2], strict=True):
                    require(row["name"] == proof["name"] and proof["boot_ram"] == dict(
                        error=0, received=36, transmitted=8, segments=8, commits=3, replayed=1,
                        result_bits=[0x41100000, 0x41200000], io_deferred=True), "missing pre-UART RAM result")
                    row.update(boot_ram=proof["boot_ram"])
            for name, row in zip(("rx0", "rx2"), images, strict=True):
                project = (destination or work)/(prefix+name)
                require(row["self_test"] == (3 if ram_selftest else 1), "self-test status")
                require(row["name"] == name and row["frames"] == 87 and row["turns"] == 2
                        and row["ticks"] == 20 and row["sha256"] == digest(project/"arm-build"/(NAME+".bin")),
                        "wrong command coverage")
                row["command_report_sha256"] = digest(project/"command-report.json")
            failures = records[-1]["failures_checked"]
            expected = {"partition", "boost", "dcache", "icache", "mpu", "supply", "vos_timeout", "hse_timeout"}
            for name in ("rx0", "rx2"):
                expected.update(name+"_"+s for s in ("overflow", "tx_timeout", "uart_overrun",
                                                     "rx_transfer_error", "tx_transfer_error"))
                if ram_selftest:
                    expected.add(name+"_ram_operand_corruption")
            require(set(failures) == expected and len(failures) == len(expected), "incomplete fault matrix")
            kind = "cubemx-ram-boot" if ram_selftest else "cubemx-command-boot"
            report = dict(schema_version=1, kind=kind, scope="synthetic_mmio",
                          cpu_model="Cortex-M7", cpu_model_verified=True, double_probe="vcvt.f64.f32",
                          hardware_verified=False, deployed=False, deployable=False, images=images,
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
    p.add_argument("--ram-selftest", action="store_true", help="test the separate RAM derivative")
    args = p.parse_args()
    check((args.boards or args.st_root/"boards").resolve(), args.output.resolve() if args.output else None,
          args.st_root.resolve(), args.wheel.resolve() if args.wheel else None, ram_selftest=args.ram_selftest)
