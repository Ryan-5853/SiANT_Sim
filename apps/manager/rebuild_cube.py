#!/usr/bin/python3
"""Bounded Linux worker for exactly one of the two pinned CubeMX command boards."""
import ctypes
import fcntl
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
PYTHON = "/usr/bin/python3"
PR_SET_PDEATHSIG = 1


class Stopped(Exception):
    pass


stopping = False


def stop(*_):
    # Defer termination until Popen has returned a process group to reap.
    global stopping
    stopping = True


def monitor(parent):
    # A killed manager must not leave unattended compiler trees running.
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0) or os.getppid() != parent:
        raise Stopped


def stage_exited(child):
    # Unlike poll(), this leaves the process group ID pinned if the CLI exits
    # just as shutdown starts, before a compiler that ignored the interrupt.
    return os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def terminate_stage(child):
    # Let the Python CLI unwind its own TemporaryDirectory contexts.
    deadline = time.monotonic() + 1
    try:
        os.killpg(child.pid, signal.SIGINT)
        while not stage_exited(child):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.02, remaining))
    except ProcessLookupError:
        pass
    finally:
        # bwrap also uses --die-with-parent for its separate session.
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=5)


def invoke(stage, job, script, args):
    env = {"HOME": str(job), "TMPDIR": str(job), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
    if stopping:
        raise Stopped
    print(stage, flush=True)
    with (job/(stage + ".log")).open("xb") as log:
        # Keep stdout/stderr in the private run directory. Neither the
        # command line, paths nor free-form diagnostics are sent over HTTP.
        cmd = [PYTHON, "-B", "-s", ROOT/"tools/boards"/script, *args]
        child = subprocess.Popen(cmd, env=env, cwd=ROOT, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 450
            while not stage_exited(child):
                if stopping:
                    raise Stopped
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(cmd, 450)
                time.sleep(0.15)
            if stopping:
                raise Stopped
            if child.wait():
                raise ValueError("CLI failed")
        finally:
            if child.returncode is None:
                terminate_stage(child)


def main():
    if sys.platform != "linux" or len(sys.argv) != 5:
        return 64
    _, st, rx, token, parent = sys.argv
    monitor(int(parent))
    if rx not in ("0", "2") or not re.fullmatch(r"[0-9a-f-]{36}", token):
        return 64
    root = Path(st)
    if root.resolve(strict=True) != root or not re.fullmatch(r"[/A-Za-z0-9_.+-]+", st):
        return 64
    os.umask(0o077)
    builds = ROOT/"build"
    builds.mkdir(exist_ok=True)
    if builds.resolve(strict=True) != builds or not builds.is_dir():
        return 64
    # This lock is scoped to our worktree and released by the kernel even on
    # abnormal exit. No stale lock-file recovery or shared output is needed.
    lock = os.open(builds, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 75
        free = os.fstatvfs(lock)
        if free.f_bavail * free.f_frsize < 1 << 30:
            return 73
        job = builds/("webui-cube-" + token)
        job.mkdir(mode=0o700)
        board = job/"generated"
        invoke("generating", job, "cubemx_lab.py",
               ["--st-root", root, "generate", "--output", board, "--rx-stream", rx])
        invoke("linking", job, "cubemx_command.py",
               ["--st-root", root, "--input", board, "--output", job/"command", "--rx-stream", rx])
    finally:
        os.close(lock)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stopped:
        sys.exit(130)
    except subprocess.TimeoutExpired:
        sys.exit(124)
    except (OSError, ValueError):
        sys.exit(70)
