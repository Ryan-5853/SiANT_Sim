"""Small Qwen ledger checks. --runs additionally audits two archived default-EOS runs."""
import argparse
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qwen_resources as resources

EOS = 248044


class Formulas(unittest.TestCase):
    def test_anchors(self):
        # 8-position d4273f8 and 512-position 89802a2 frozen group runs.
        for name, n, frames, reads, writes in (
                ("w8a8", 8, 535877, 6245419040, 193628160),
                ("w4a8", 8, 445349, 4254959648, 193628160),
                ("w8a8", 512, 40919045, 412390393856, 12392202240),
                ("w4a8", 512, 35125253, 285000992768, 12392202240)):
            with self.subTest(precision=name, n=n):
                tables, matrices = resources.catalog(name, n, n)
                self.assertEqual((len(tables["ddr"]), len(tables["axi"]), len(tables["dtcm"])), (607, 6, 6))
                self.assertEqual(sum(v[2] for v in tables["ddr"].values()), reads)
                self.assertEqual(sum(v[3] for v in tables["ddr"].values()), writes)
                self.assertEqual(resources.count_commands(n, matrices)["requests"], frames)

    def test_kv_window_and_bank_switches(self):
        for n in (1, 2, 9, 63, 64, 65, 128, 129, 448, 449, 511, 512):
            with self.subTest(n=n):
                tables, matrices = resources.catalog("w4a8", 512, n)
                ddr = tables["ddr"]
                self.assertEqual(ddr["layer.3.keys"], (1 << 20, True, 8192*sum(range(1, n+1)), 2048*n))
                for bank in (0, 1):
                    live = sum(i % 2 == bank for i in range(n))
                    self.assertEqual(ddr[f"layer.0.bank.{bank}.state"][2:], (live << 20, (n-live) << 20))

                def stats(k):
                    return {(r["op"], r["fmt"]): r["count"]
                            for r in resources.count_commands(k, matrices)["instructions"]}

                before, after = stats(n-1), stats(n)
                # One key GEMV per 64-position block. Value GEMVs include
                # every causal position, even for incomplete final blocks.
                slope = after[33, 1]-before.get((33, 1), 0)
                self.assertEqual(slope, 48*(n+len(range(0, n, 64))))
                self.assertEqual(after[17, 0]-before.get((17, 0), 0), 2725)

    def test_short_tail_and_last_selection(self):
        params = dict(prompt_ids=[EOS, 7], max_new_tokens=511, eos_id=EOS)
        row = dict(**params, input_ids=[EOS, 7, 9], top1=[EOS, 9, EOS],
                   generated_ids=[9, EOS], stop_reason="eos")
        self.assertEqual(resources.feedback(params, row, 512, 3), (2, "eos"))
        for invalid in (dict(top1=[EOS, EOS, 9]), dict(input_ids=[EOS, 7, 9, EOS]),
                        dict(generated_ids=[9]), dict(stop_reason="max_new_tokens")):
            with self.subTest(change=invalid), self.assertRaises(ValueError):
                resources.feedback(params, dict(row, **invalid), 512, 3)
        only = dict(params, max_new_tokens=0)
        prefill = dict(**only, input_ids=[EOS, 7], top1=[EOS, EOS], generated_ids=[], stop_reason="prefill_only")
        self.assertEqual(resources.feedback(only, prefill, 2, 2), (0, "prefill_only"))
        fixed = dict(params, max_new_tokens=2, eos_id=None)
        runs = dict(row, **fixed, stop_reason="max_new_tokens")
        self.assertEqual(resources.feedback(fixed, runs, 3, 3), (2, "max_new_tokens"))


def small(path):
    with resources.checked_open(path, limit=2 << 20) as f:
        return resources.read_json(f.read())


def archived(case, root):
    for precision, frames in (("w8a8", 40919045), ("w4a8", 35125253)):
        path = root/precision
        with case.subTest(precision=precision):
            row = resources.audit(path)
            reference = small(path/"reference.json")
            case.assertEqual(row["run_sha256"], reference["run_sha256"])
            case.assertEqual(reference["eos_id"], EOS)
            case.assertEqual(row["precision"], precision)
            case.assertEqual((row["requests"], row["positions"], row["selections"], row["fed_back_tokens"]),
                             (frames, 512, 508, 507))
            case.assertEqual((row["kv_read_bytes"], row["kv_write_bytes"], row["host_logits_read_bytes"]),
                             (12910067712, 12582912, 508559360))
            case.assertEqual(row["stop_reason"], "max_new_tokens")
            manifest, result, layout = (small(path/(name+".json"))
                                        for name in ("manifest", "result", "layout"))
            case.assertEqual(manifest["eos_id"], EOS)
            for key in ("precision", "positions", "stop_reason", "selections", "fed_back_tokens"):
                case.assertEqual(row[key], reference[key])
            for key in ("input_ids", "generated_ids", "logits_sha256"):
                case.assertEqual(result[key], reference[key])
            case.assertIs(reference["last_selection_fed_back"], False)
            # Keep aggregate DDR traffic and total requests unchanged.
            objects = copy.deepcopy(layout)
            by_name = {item["name"]: item for item in objects["ddr"]}
            by_name["layer.3.keys"]["read_bytes"] -= 1024
            by_name["layer.3.values"]["read_bytes"] += 1024
            with case.assertRaisesRegex(ValueError, r"layer\.3\.keys: read_bytes"):
                resources.verify(manifest, result, objects)
            objects = copy.deepcopy(layout)
            by_name = {item["name"]: item for item in objects["ddr"]}
            by_name["layer.0.bank.0.history"]["write_bytes"] -= 32
            by_name["layer.0.bank.1.history"]["write_bytes"] += 32
            with case.assertRaisesRegex(ValueError, "history: write_bytes"):
                resources.verify(manifest, result, objects)
            shifted = copy.deepcopy(result)
            instructions = shifted["device"]["instructions"]
            gemvs = [r for r in instructions if r["op"] == 33]
            gemvs[0]["count"] -= 1
            gemvs[1]["count"] += 1
            with case.assertRaisesRegex(ValueError, "instructions"):
                resources.verify(manifest, shifted, layout)
            with case.assertRaisesRegex(ValueError, "input_ids"):
                resources.verify(manifest, dict(result, input_ids=result["input_ids"]+[0]), layout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--runs", type=Path, help="directory containing w8a8/ and w4a8/ compact archives")
    args = parser.parse_args()
    if args.runs:
        class Archives(unittest.TestCase):
            def test_completed_runs(self):
                archived(self, args.runs)
    unittest.main(argv=[sys.argv[0]])
