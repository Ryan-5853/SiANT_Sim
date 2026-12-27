"""Fast guard and command tests for the independent, non-resumable controller."""
from io import BytesIO
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zlib import crc32

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import steady_hal19 as host

PLANNER = Path(sys.argv[1]).resolve()


def config(count, interval=16, mode="c", rx=None, mmio="hooks"):
    spec = host.assets.manifest("w4a8", host.assets.DIGESTS["w4a8"])
    return host.settings(spec, "paired", mode, rx, count, interval, False, mmio)


class Steady(unittest.TestCase):
    def test_fixed_configuration(self):
        self.assertEqual(config(512)["past"], 0)
        self.assertEqual(config(1, 8, "hal", 0, "audit")["positions"], 1)
        self.assertEqual(config(512, 16, "hal", 2, "pages")["interval"], 16)
        for args in ((0,), (513,), (True,), (4, 4), (1, 8, "hal", 1), (1, 16, "c", None, "pages")):
            with self.assertRaises(ValueError):
                config(*args)

    def run_planner(self, count, commands):
        with TemporaryDirectory() as work:
            return subprocess.run([PLANNER, "w4a8", "paired", count], cwd=work, input=commands,
                                  capture_output=True, timeout=10)

    def test_no_resume_or_guess(self):
        for count, request in (("513", b""), ("0", b""), ("02", b""), ("512", b"restore\n"),
                               ("1", b"step 0\n"), ("1", b"step 503\n"), ("1", b"step 504 3575\n"),
                               ("1", b"step 504\nstop\ntrailing\n"), ("1", b"step 504\nstop")):
            result = self.run_planner(count, request)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(b'{"stream":"done"', result.stdout)

    def test_same_epoch_and_sequences(self):
        result = self.run_planner("2", b"step 504\nstep 3575\nstop\n")
        self.assertEqual(result.returncode, 0)
        sequences = dict.fromkeys(host.ROUTES, 0)
        generation = [0]*8
        lines = result.stdout.splitlines()
        self.assertEqual(host.assets.read_json(lines[0])["stream"], "ready")
        n = positions = 0
        for line in lines[1:-1]:
            if line.startswith(b"{"):
                self.assertEqual(host.assets.read_json(line), dict(stream="step", frames=n, position=positions,
                                                                   input_id=[504, 3575][positions]))
                self.assertEqual(n, 9586)
                positions += 1
                n = 0
                continue
            data = bytes.fromhex(line.decode("ascii"))
            ep, count, epoch, seq = struct.unpack_from("<BHII", data, 5)
            self.assertTrue(1 <= count <= 16 and len(data) == 20+32*count)
            self.assertEqual(crc32(data[:-4]), int.from_bytes(data[-4:], "little"))
            sequences[ep] += 1
            self.assertEqual((epoch, seq), (1, sequences[ep]))
            self.assertNotIn(data[16], (2, 3))
            if ep >= 128:
                window, gen = struct.unpack_from("<II", data, 20)
                if data[16] in (128, 129):
                    generation[window] += 1
                self.assertEqual(gen, generation[window])
            n += 1
        self.assertEqual(positions, 2)
        self.assertGreater(min(sequences.values()), 0)
        self.assertGreater(min(generation), 0)
        self.assertEqual(host.assets.read_json(lines[-1]), dict(stream="done", positions=2, frames=2*9586))

    def test_short_or_reset_snapshot(self):
        class Short:
            stdout = BytesIO(b'{"stream":"snapshot","past":0,"count":1,"input_id":504,"traffic":{"restore":{}}}\n')

        for line in (b"", b"{}", b'{"dup":1,"dup":1}\n', b" "*(2**21)+b"\n"):
            with self.assertRaises(ValueError):
                host.record(BytesIO(line), 0)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "startup or recovery"):
                host.collect(Short(), config(1), dict(runtime_sha256=""), root, lambda *_: None)
            self.assertEqual(list(root.iterdir()), [])
            host.write_new(root/"proof", b"prior")
            with self.assertRaises(FileExistsError):
                host.write_new(root/"proof", b"replaced")
            self.assertEqual((root/"proof").read_bytes(), b"prior")


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1], verbosity=2)
