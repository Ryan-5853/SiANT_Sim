"""Additional startup and post-execution failures on native command images."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from test_boot import HERE, ROOT, build, run_isolated


def main(wheel):
    with TemporaryDirectory(prefix="siant-guards-") as temp:
        work = Path(temp)
        fixtures = work / "fixtures"
        fixtures.mkdir()
        target = ROOT / "configs/targets/node0.json"
        build(work, "command", "build", target)
        build(work, "loop", "build-selftest", target)
        run_isolated(wheel, fixtures, HERE / "m7/boot_guards.py")


if __name__ == "__main__":
    main(sys.argv[1])
