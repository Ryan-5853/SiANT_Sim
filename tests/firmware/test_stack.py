"""Trace bounded stacks in freshly built H723 CPU fixtures, without a board."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from test_boot import build, run_isolated, HERE, ROOT

ENTRY = HERE / "m7/stack_model.py"


def measure(wheel, folder):
    return json.loads(run_isolated(wheel, folder, ENTRY, timeout=120, capture=True))


def exercise(base, wheel, vendor=None, driver=None):
    fixtures = base / "fixtures"
    fixtures.mkdir()
    target = ROOT / "configs/targets/node0.json"
    build(base, "command", "build", target)
    build(base, "loop", "build-selftest", target)
    shutil.copyfile(HERE / "port/uart_load.py", fixtures / "uart_load.py")
    report = measure(wheel, fixtures)
    if vendor is not None:
        sys.path.insert(0, str(HERE / "bench"))
        sys.path.insert(0, str(HERE / "port"))
        import test_dwt
        import test_ospi

        work = base / "bench"
        work.mkdir()
        benches = test_dwt.build(work, vendor, driver)
        shutil.copyfile(HERE / "bench/dwt_model.py", benches / "dwt_model.py")
        report["bench"] = measure(wheel, benches)
        work = base / "port"
        work.mkdir()
        log = StringIO()
        with redirect_stdout(log):
            port = test_ospi.build(work, vendor, uart=0)
        test_ospi.add_cluster(port, None)
        shutil.copyfile(HERE / "port/model.py", port / "device.py")
        report["port"] = measure(wheel, port)
        if report["port"]["sha256"] != json.loads(log.getvalue())["elf_sha256"]:
            raise ValueError("unexpected port image")
    return report


if __name__ == "__main__":
    if len(sys.argv) not in (2, 4):
        raise SystemExit("Usage: test_stack.py UNICORN_WHEEL [ST_ROOT BENCH_DRIVER]")
    with TemporaryDirectory(prefix="siant-stack-") as folder:
        result = exercise(Path(folder), *(Path(p).resolve() for p in sys.argv[1:]))
        print(json.dumps(result, sort_keys=True))
