"""Deterministic signal injection in one isolated direct generator invocation."""
from pathlib import Path
import runpy
import signal
import subprocess
import sys
from unittest.mock import patch


def test_cli(cli, case):
    sys.path.insert(0, str(cli.parent))
    command = runpy.run_path(str(cli))["main"]
    output = Path("report")
    output.mkdir()
    term = signal.SIGINT if case == "waiting" else signal.SIGTERM
    signal.signal(term, signal.SIG_DFL)
    active = case in ("spawn", "waiting")

    class Tracked(subprocess.Popen):
        def __enter__(self):
            child = super().__enter__()
            if case == "spawn":
                signal.raise_signal(term)
            return child

        def communicate(self, *args, **kwargs):
            if case == "waiting":
                signal.raise_signal(term)
            return super().communicate(*args, **kwargs)

        def __exit__(self, *args):
            if active:
                signal.raise_signal(term)  # A second request must not interrupt cleanup.
            super().__exit__(*args)
            Path("reaped").write_text(str(self.returncode))

    def short_run(args, stage, run):
        (output/"unrelated").write_bytes(b"keep")
        (stage/"manifest.json").write_bytes(b"{}")
        (stage/"logits.partial").write_bytes(b"one row")
        (stage/"operations.jsonl").write_bytes(b"wire log")
        if case == "before":
            signal.raise_signal(term)
        script = "import time; time.sleep(4)" if active else "pass"
        with patch.object(subprocess, "Popen", Tracked):
            run([sys.executable, "-B", "-c", script], cwd=stage, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, pass_fds=[])
        (stage/"logits.partial").rename(stage/"logits.bin")
        (stage/"layout.json").write_bytes(b"{}")
        (stage/"result.json").write_bytes(b"{}")
        if case == "after":
            signal.raise_signal(term)
        if case == "conflict":
            (output/"logits.bin").write_bytes(b"other")
        return dict(precision="test", positions=1, stop_reason="eos", generated_ids=[7])

    original = command.__globals__["publish"]

    def publish(*args):
        original(*args)
        if case == "published":
            signal.raise_signal(term)

    sys.argv = [str(cli), "--stack", "unused", "--prompt-ids", "7", "--output", str(output),
                "--wire-log", "--save-logits"]
    with patch.dict(command.__globals__, generate=short_run, publish=publish):
        try:
            return command()
        except FileExistsError:
            if case != "conflict":
                raise
            return 5


if __name__ == "__main__":
    raise SystemExit(test_cli(Path(sys.argv[1]), sys.argv[2]))
