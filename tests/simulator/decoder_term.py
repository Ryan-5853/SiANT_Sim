"""POSIX-only signal fixture. All signals target this test process or its direct child."""
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, sys.argv[1])
from siant_decoder import decoder_processes, pending_outputs


def main(mode):
    folder = Path("output")
    observed = []
    signal.signal(signal.SIGTERM, signal.SIG_DFL)

    class TrackedProcess(subprocess.Popen):
        def __enter__(self):
            child = super().__enter__()
            if mode == "spawn":
                # The process exists, but the caller has not acquired its handle.
                signal.raise_signal(signal.SIGTERM)
            return child

        def __exit__(self, *args):
            if mode == "read":
                # A second request must not interrupt cleanup of the first.
                signal.raise_signal(signal.SIGTERM)
            super().__exit__(*args)
            with Path("child.status").open("x") as status:
                status.write(str(self.returncode))

    # Installed only in this short-lived, isolated Python test.
    subprocess.Popen = TrackedProcess
    if mode == "custom":
        signal.signal(signal.SIGTERM, lambda n, _: observed.append(n))
    elif mode == "ignore":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    original = signal.getsignal(signal.SIGTERM)
    worker = "import time; print('ready', flush=True)"
    if mode in ("read", "spawn"):
        worker += "; time.sleep(4)"
    with decoder_processes() as (launch, checkpoint), pending_outputs(folder) as stage:
        (stage / "validation.json").write_bytes(b'{"steps":[')
        if mode == "before":
            signal.raise_signal(signal.SIGTERM)
        with tempfile.TemporaryFile(dir=stage) as errors:
            with launch([sys.executable, "-B", "-c", worker], errors) as child:
                if child.stdout.readline().strip() != "ready":
                    raise RuntimeError("missing fixture marker")
                if mode in ("read", "custom", "ignore"):
                    signal.raise_signal(signal.SIGTERM)
                if child.wait() != 0:
                    raise RuntimeError("unexpected child failure")
        if mode == "after":
            signal.raise_signal(signal.SIGTERM)
        checkpoint()
        (stage / "validation.json").write_bytes(b'{"steps":[]}')
        (stage / "result.json").write_bytes(b'{"status":"OK"}')
    if signal.getsignal(signal.SIGTERM) != original:
        raise RuntimeError("termination disposition changed")
    if observed != ([signal.SIGTERM] if mode == "custom" else []):
        raise RuntimeError("custom handler was bypassed")


if __name__ == "__main__":
    main(sys.argv[2])
