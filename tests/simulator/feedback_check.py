"""Interactive Tiny replay parity and failure boundaries, without loading model assets."""
import itertools
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest

ENGINE = Path(sys.argv.pop(1)).resolve()
EXPORT = Path(sys.argv.pop(1)).resolve()
TINY = ["tiny-dense", "w8a8", "pipeline", "stream", "-"]


def request(phase, token):
    return f"{phase} {token}\n".encode("ascii")


class Feedback(unittest.TestCase):
    def compare(self, args, folder):
        fixed, live = folder / "fixed", folder / "live"
        fixed.mkdir()
        live.mkdir()
        # Tiny-zero always ties. Deliberately supply non-greedy IDs, including the
        # last valid ID, so an implementation choosing its own token will diverge.
        steps = [("prefill", 2), ("prefill", 5), ("decode", 63), ("decode", 0)]
        old = subprocess.run([EXPORT, *args, *(str(token) for _, token in steps)],
                             capture_output=True, check=True, cwd=fixed, timeout=30)
        meta = json.loads(old.stdout)
        tape = (fixed / "replay.jsonl").read_bytes().splitlines(keepends=True)
        logits = [json.loads(row) for row in tape if b'"label":"p=0 logits +0"' in row]
        self.assertEqual(len(logits), 1)
        op, offset, size = logits[0]["command"].split()
        self.assertEqual((op, size), ("R", "256"))
        counts = dict(commands=0, workload_batches=0, seed_bytes=0, checkpoint_bytes=0)

        with subprocess.Popen([ENGINE, *args], cwd=live, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            # Guard marker flushes even when this test runs outside CTest.
            timer = threading.Timer(30, proc.kill)
            timer.start()
            try:
                def send(line):
                    proc.stdin.write(line)
                    proc.stdin.flush()

                def receive():
                    line = proc.stdout.readline()
                    self.assertTrue(line.endswith(b"\n"), "feedback stream closed prematurely")
                    return line

                def block(stream, positions, **fields):
                    while True:
                        line = receive()
                        item = json.loads(line)
                        if "stream" in item:
                            self.assertEqual(item, dict(stream=stream, positions=positions,
                                                        **fields, **counts))
                            break
                        self.assertEqual(set(item), {"command", "expected", "label"})
                        self.assertEqual(line, tape[counts["commands"]])
                        counts["commands"] += 1
                        command = item["command"]
                        if positions:
                            self.assertTrue(item["label"].startswith(f"p={positions - 1} "))
                            if command.startswith("R "):
                                counts["checkpoint_bytes"] += int(command.split()[2])
                            else:
                                counts["workload_batches"] += 1
                        elif command.startswith("W "):
                            counts["seed_bytes"] += len(bytes.fromhex(command.split()[2]))
                        else:
                            self.assertIn(item["label"].split()[0], ("REPORT", "RESET"))
                    self.assertIsNone(proc.poll())

                self.assertEqual(json.loads(receive()),
                                 dict(stream="ready", model_id=meta["model_id"], precision=args[1],
                                      schedule=args[2], norm_policy="stream", locals=meta["locals"],
                                      vocab=64, logits_address=int(offset)))
                self.assertEqual((live / "layout.json").read_bytes(), (fixed / "layout.json").read_bytes())
                block("seeded", 0)
                for p, (phase, token) in enumerate(steps, 1):
                    send(request(phase, token))
                    block("position", p, input_id=token, phase=phase)
                send(b"stop\n")
                self.assertEqual(json.loads(receive()), dict(stream="done", positions=len(steps)))
                self.assertEqual(proc.wait(timeout=10), 0)
                self.assertEqual(proc.stdout.read(), b"")
                self.assertEqual(proc.stderr.read(), b"")
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual(counts["commands"], len(tape))
        self.assertEqual(counts, {key: meta[key] for key in counts})
        self.assertEqual(list(live.iterdir()), [live / "layout.json"])

    def test_interactive_export_parity(self):
        for model, precision, schedule in itertools.product(
                ("tiny-dense", "tiny-zero"), ("f32", "w8a8", "w4a8"), ("pipeline", "paired")):
            with self.subTest(model=model, precision=precision, schedule=schedule), \
                    TemporaryDirectory(prefix="feedback test ") as root:
                self.compare([model, precision, schedule, "stream", "-"], Path(root))

    def run_once(self, lines, *, success=False):
        with TemporaryDirectory() as root:
            proc = subprocess.run([ENGINE, *TINY], input=lines, capture_output=True, cwd=root, timeout=30)
            self.assertEqual(proc.returncode == 0, success, proc.stderr)
            self.assertEqual(not proc.stderr, success)
            self.assertEqual(list(Path(root).iterdir()), [Path(root) / "layout.json"])
            return proc.stdout

    def prefix(self, lines, positions):
        result = self.run_once(lines + b"stop\n", success=True)
        done = b'{"stream":"done","positions":%d}\n' % positions
        self.assertTrue(result.endswith(done))
        return result[:-len(done)]

    def test_rejected_request_never_advances(self):
        # Compare the entire valid prefix, including the last marker. No request
        # for an invalid or truncated position may appear in the output.
        seed = self.prefix(b"", 0)
        for bad in (b"", b"stop", b"\n", b"decode 1\n", b"prefill 64\n", b"prefill 00\n",
                    b"prefill -1\n", b"prefill +1\n", b"prefill 1.0\n", b"prefill 1",
                    b"prefill 1 2\n", b"prefill  1\n", b"prefill 1\x00\n",
                    b"prefill 12345678901234567890\n", b"stop 0\n", b"sample\n"):
            with self.subTest(bad=bad):
                self.assertEqual(self.run_once(bad), seed)
        steps = b"prefill 1\ndecode 2\n"
        committed = self.prefix(steps, 2)
        for bad in (b"", b"prefill 3\nstop\n", b"decode 64\n", b"decode 3", b"stop"):
            with self.subTest(bad=bad):
                self.assertEqual(self.run_once(steps + bad), committed)

    def test_full_context(self):
        lines = b"prefill 0\n" + b"decode 63\n" * 15
        self.assertEqual(self.prefix(lines, 16), self.run_once(lines + b"decode 0\nstop\n"))

    def test_startup_rejections(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cwd = folder / "empty"
            cwd.mkdir()
            short = folder / "invalid image"
            short.write_bytes(b"short")
            bad_args = [[], TINY + ["1"], ["smollm2", *TINY[1:]],
                        ["smollm2", *TINY[1:4], "weights.bin"], ["smollm2", *TINY[1:4], short],
                        ["smollm2", *TINY[1:4], folder]]
            for i, value in enumerate(("unknown", "i8", "serial", "resident", short)):
                bad_args.append([*TINY[:i], value, *TINY[i+1:]])
            for args in [*bad_args, TINY]:
                with self.subTest(args=args):
                    if args == TINY:
                        (cwd / "keep").write_bytes(b"preserve")
                    proc = subprocess.run([ENGINE, *args], cwd=cwd, capture_output=True,
                                          input=b"stop\n", timeout=10)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertTrue(proc.stderr)
                    self.assertEqual(proc.stdout, b"")
                    self.assertEqual(list(cwd.iterdir()), [cwd / "keep"] if args == TINY else [])
            self.assertEqual((cwd / "keep").read_bytes(), b"preserve")


if __name__ == "__main__":
    unittest.main()
