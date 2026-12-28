#!/usr/bin/python3
"""Explicit Linux worker regression. All stages run in disposable fake projects."""
import ctypes
import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "apps/manager/rebuild_cube.py"

# Match the board CLIs' private TemporaryDirectory inside an output that must
# survive shutdown. The extra writer ignores SIGINT even when its parent exits.
STAGE = """
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

out = Path(sys.argv[sys.argv.index("--output") + 1])
out.mkdir()
(out / "compile.log").write_text("keep diagnostic")
(out / "siant-rebuild-other").mkdir()
print("stage started", flush=True)
if mode == "done":
    sys.exit(0)
with tempfile.TemporaryDirectory(prefix="siant-rebuild-", dir=out) as stage:
    (Path(stage) / "copy").write_bytes(b"x" * 4096)
    if mode == "ignore":
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    if mode != "cleanup" and os.fork() == 0:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        with (out / "writer.log").open("xb", buffering=0) as log:
            log.write(b"started")
            (out / "writer").write_text(str(os.getpid()))
            for _ in range(200):
                log.write(b".")
                time.sleep(0.05)
        os._exit(1)
    try:
        (out / "ready").touch()
        time.sleep(10)
    except KeyboardInterrupt:
        print("interrupted", flush=True)
        # Even a CLI that handles the interrupt as success must not advance.
        sys.exit(0)
"""


class WorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Reap only our fixture's orphaned writer, without relying on PID 1.
        PR_SET_CHILD_SUBREAPER = 36
        if ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0):
            raise OSError("cannot collect test descendants")

    def interrupt(self, mode, linking=False):
        with tempfile.TemporaryDirectory(prefix="webui-stop-") as directory:
            root = Path(directory).resolve()
            worker = root / WORKER.relative_to(ROOT)
            worker.parent.mkdir(parents=True)
            shutil.copyfile(WORKER, worker)
            scripts = root / "tools/boards"
            scripts.mkdir(parents=True)
            for name, value in [("lab", "done" if linking else mode), ("command", mode)]:
                (scripts / f"cubemx_{name}.py").write_text(f"mode = {value!r}\n" + STAGE)
            token = str(uuid.uuid4())
            job = root / "build" / ("webui-cube-" + token)
            out = job / ("command" if linking else "generated")
            cmd = ["/usr/bin/python3", "-I", "-B", worker, root, "2", token, str(os.getpid())]
            with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
                deadline = time.monotonic() + 5
                while not (out / "ready").exists() or (mode != "cleanup" and not (out / "writer").exists()):
                    if proc.poll() is not None or time.monotonic() >= deadline:
                        proc.terminate()
                        self.fail("fake stage never started")
                    time.sleep(0.02)
                start = time.monotonic()
                proc.terminate()
                stages, _ = proc.communicate(timeout=4)
                elapsed = time.monotonic() - start
            self.assertEqual(proc.returncode, 130)
            self.assertEqual(stages, b"generating\nlinking\n" if linking else b"generating\n")
            if mode != "cleanup":
                pid = int((out / "writer").read_text())
                self.assertEqual(os.waitpid(pid, 0), (pid, signal.SIGKILL))
                self.assertTrue((out / "writer.log").read_bytes().startswith(b"started"))
            log = (job / ("linking.log" if linking else "generating.log")).read_text()
            self.assertIn("stage started", log)
            self.assertEqual((out / "compile.log").read_text(), "keep diagnostic")
            self.assertTrue((out / "siant-rebuild-other").is_dir())
            copies = list(out.glob("siant-rebuild-*/copy"))
            if mode == "ignore":
                self.assertGreaterEqual(elapsed, 0.9)
                self.assertEqual(len(copies), 1)  # Never guess which files to delete.
            else:
                self.assertIn("interrupted", log)
                self.assertEqual(copies, [])
            if not linking:
                self.assertFalse((job / "command").exists())
            lock = os.open(root / "build", os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(lock)

    def test_temporary_copy_is_removed(self):
        self.interrupt("cleanup")

    def test_linker_exits_but_writer_ignores_interrupt(self):
        self.interrupt("partial", linking=True)

    def test_whole_group_ignores_interrupt(self):
        self.interrupt("ignore")


if __name__ == "__main__":
    unittest.main()
