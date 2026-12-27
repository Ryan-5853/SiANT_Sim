"""Check field geometry and ranks, then optionally replay a restored Full trajectory."""
from argparse import ArgumentParser
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import native_capture as capture
import resume_reference as ref


class Observations(unittest.TestCase):
    def test_interleaved_kv(self):
        row = np.arange(147072, dtype="<f4")
        names = capture.layers(row)
        first = names["k"][0, 0]
        self.assertEqual(first[:, 0].tolist(), [1152, 1280, 1408])
        self.assertEqual(names["v"][0, 0, :, 63].tolist(), [1279, 1407, 1535])
        self.assertEqual(names["h"][0, 28, 199]*4, 374812)
        self.assertEqual(names["x"][0, 29, 575], 97919)
        row[0] = -0.
        data = capture.field_stream(row)
        self.assertEqual(data[:4], bytes.fromhex("00000080"))
        ordered = np.frombuffer(data, dtype="<f4")
        self.assertEqual(ordered[1152:1536:64].tolist(), [1152, 1280, 1408, 1216, 1344, 1472])
        self.assertEqual(data[-49152*4:], row[-49152:].tobytes())
        self.assertEqual(capture.field_stream(row[:97920]), data[:97920*4])

    def test_original_code_and_tied_ranks(self):
        row = np.array([-9., -0., 0., -1.], dtype="<f4")
        rank = dict(top1=1, top1_f32le="00000080", top2=2, top2_f32le="00000000")
        original = row.tobytes()
        capture.check_rank(row, rank)
        self.assertEqual(row.tobytes(), original)
        for change in (dict(top1=2), dict(top2=1), dict(top1_f32le="00000000"), dict(top2_f32le="00000080")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                capture.check_rank(row, dict(rank, **change))


def main():
    parser = ArgumentParser(allow_abbrev=False)
    for name in ("source", "runs", "greedy"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if not unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(Observations)).wasSuccessful():
        raise RuntimeError("layout tests failed")
    case = "canonical-f32"
    full = ref.index(args.runs/"dc076eb/long/full512.json", case)
    report = args.runs/"d5-native-512/comparison.json"
    with TemporaryDirectory(prefix="siant-f32-") as tmp:
        path = Path(tmp)/"reference.bin"
        ref.materialize(args.greedy/case/"full/validation.json", full, path)
        subprocess.run([sys.executable, "-I", "-B", HERE/"native_capture.py", "--source", args.source,
                        "--report", report, "--report-sha256", args.sha256, "--reference", path], check=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        unittest.main()
    else:
        main()
