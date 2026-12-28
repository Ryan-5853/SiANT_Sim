"""Cancel real ctest children inside a tiny local Git export, without touching a user's build."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

HERE = Path(__file__).resolve().parents[2]
CMAKE = """cmake_minimum_required(VERSION 3.22)
project(cancel NONE)
message(STATUS "revision ${SIANT_REVISION}")
enable_testing()
add_test(NAME p1.fill COMMAND "${Python3_EXECUTABLE}" "${CMAKE_SOURCE_DIR}/dummy.py")
"""
DUMMY = """import os, signal, sys, time, subprocess
from pathlib import Path
out = Path(os.environ['FIXTURE_HOME'])
if len(sys.argv) == 1:
    (out/'worker').write_text(str(os.getpid()))
    proc = subprocess.Popen([sys.executable, __file__, 'leaf'], start_new_session=True)
    sys.exit(proc.wait())
if os.environ.get('FIXTURE_HOLD'):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
(out/'leaf').write_text(str(os.getpid()))
end = time.monotonic() + 12
while not (out/'release').exists() and time.monotonic() < end:
    time.sleep(.02)
"""


def stage(home):
    src = home/"project"
    (src/"tools").mkdir(parents=True)
    shutil.copyfile(HERE/"tools/acceptance.py", src/"tools/acceptance.py")
    (src/"CMakeLists.txt").write_text(CMAKE)
    (src/"dummy.py").write_text(DUMMY)
    (src/"CMakePresets.json").write_text(json.dumps(dict(version=3,
        configurePresets=[dict(name="debug", generator="Ninja")])))
    def git(*argv):
        subprocess.run(["git", *argv], cwd=src, check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, timeout=5,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))
    git("init", "-q")
    git("add", "tools", "CMakeLists.txt", "CMakePresets.json", "dummy.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "test")
    return src


def exercise(home, stop, compact, hold):
    src = stage(home)
    out = home/"report"
    neighbor = home/"work-elsewhere"
    neighbor.mkdir()
    saved = neighbor/"keep"
    saved.write_bytes(b'unchanged')
    env = dict(os.environ, FIXTURE_HOME=str(home), FIXTURE_HOLD="1" if hold else "")
    command = [sys.executable, "-IBS", src/"tools/acceptance.py", "--output", out, "--jobs", "1"]
    if compact:
        command.append("--compact")
    pids = []
    status = {}
    def active():
        return sum(Path("/proc", str(pid)).exists() for pid in pids)
    with (home/"cli.log").open("xb") as log, subprocess.Popen(
            command, env=env, cwd=src, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True) as proc:
        try:
            end = time.monotonic()+10
            while time.monotonic() < end and proc.poll() is None:
                if (home/"leaf").exists() and (home/"leaf").read_text().strip():
                    break
                time.sleep(.025)
            else:
                raise RuntimeError((home/"cli.log").read_text()[-500:])
            pids = [int((home/k).read_text()) for k in ("worker", "leaf")]
            start = time.monotonic()
            if stop:
                proc.send_signal(stop)
            else:
                (home/"release").touch()
            status["code"] = proc.wait(timeout=7)
            status["active"] = active()
            status["wall"] = round(time.monotonic()-start, 3)
            status["scratch"] = len(list(out.glob("work-*")))
            status["summary"] = (out/"acceptance.json").exists()
            status["preserved"] = saved.read_bytes()==b"unchanged" and (out/"ctest.log").is_file()
            status["raw"] = (out/"build").is_dir() and (out/"source/dummy.py").is_file()
        finally:
            (home/"release").touch(exist_ok=True)
            if proc.poll() is None:
                proc.wait(timeout=15)
    if status.get("active"):
        # Let an unpatched, orphaned CTest finish writing before the private fixture goes away.
        end = time.monotonic()+2
        while not (out/"ctest.xml").exists() and time.monotonic() < end:
            time.sleep(.02)
    return status


class Cancellation(unittest.TestCase):
    def run_case(self, signum=0, compact=True, hold=False):
        with TemporaryDirectory() as tmp:
            state = exercise(Path(tmp), signum, compact, hold)
        self.assertEqual(state["code"], 128+signum if signum else 0, state)
        self.assertTrue(state["preserved"], state)
        self.assertEqual(state["active"], 0, state)
        self.assertEqual(state["scratch"], 0, state)
        self.assertEqual(state["summary"], not signum, state)
        self.assertEqual(state["raw"], not compact, state)

    def test_interrupt_mid_ctest(self):
        self.run_case(signal.SIGINT)

    def test_nested_process_ignoring_term(self):
        self.run_case(signal.SIGTERM, hold=True)

    def test_noncompact_retains_sources(self):
        self.run_case(signal.SIGTERM, compact=False)

    def test_hangup(self):
        self.run_case(signal.SIGHUP)

    def test_compact_success(self):
        self.run_case()


if __name__ == "__main__":
    unittest.main()
