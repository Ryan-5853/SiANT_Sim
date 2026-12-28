#!/usr/bin/env python3
"""Linux-only offline model export. Let the exporter unwind its staging directory on SIGTERM."""
from argparse import ArgumentParser, REMAINDER
from pathlib import Path
import runpy
import signal
import sys

TOOLS = Path(__file__).resolve().parents[1]
EXPORTS = {
    "smollm2": ("models/smollm2.py", "convert"),
    "channel": ("models/channel_convert.py",),
    "row": ("models/row_convert.py",),
    "qwen": ("reference/qwen_attention.py", "export"),
    "qwen-quant": ("reference/qwen_quant.py",),
}


def terminate(signum, _frame):
    # A repeated TERM must not interrupt the exporter's own context-manager cleanup.
    signal.signal(signum, signal.SIG_IGN)
    raise SystemExit(128 + signum)


def main():
    if sys.platform != "linux":
        raise SystemExit("This offline entry point requires Linux")
    signal.signal(signal.SIGTERM, terminate)
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("exporter", choices=EXPORTS)
    parser.add_argument("arguments", nargs=REMAINDER, help="arguments of the selected export operation")
    args = parser.parse_args()
    relative, *operation = EXPORTS[args.exporter]
    script = TOOLS / relative
    # Match direct script imports even under python -I. Keep relative user paths relative to cwd.
    sys.path.insert(0, str(script.parent))
    sys.argv = [str(script), *operation, *args.arguments]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
