"""Small standard-library tests, with an optional fresh model replay."""
from argparse import ArgumentParser
from copy import deepcopy
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_quality_audit as audit


def example():
    scores = {}
    for key in audit.TEACHERS + audit.STUDENTS:
        data = dict(logits_sha256="f"*64, nll_sum=0.5,
                    steps=[dict(label=t, top1=5, nll=0.25, logits_sha256="e"*64) for t in (2, 3)])
        if key in audit.STUDENTS:
            for teacher in (audit.TEACHERS if key in audit.ROW_PAIR else ("teacher2",)):
                data[teacher] = dict(abs_sum=0., max_abs_error=0., cosine_sum=2., cosine=[1., 1.])
        scores[key] = data
    return dict(scores=scores, teacher_unequal=0, teacher_max_abs=0.)


class QualityAudit(unittest.TestCase):
    def test_short_sum_grouping(self):
        self.assertEqual(audit.array_sum([1., 2.]), 3.)
        self.assertEqual(audit.array_sum([2.**53]+[1.]*7), 2.**53+6.)
        self.assertEqual(audit.array_sum([1.]*127), 127.)
        for n in (0, 128):
            with self.assertRaises(ValueError):
                audit.array_sum([1.]*n)

    def test_score_identity_and_labels(self):
        row = example()
        audit.check_sentence(row, [1, 2, 3])
        with self.assertRaises(ValueError):
            audit.check_sentence(row, [1, 3, 2])
        for patch in (dict(top1=6), dict(top1=True), dict(label=3), dict(nll=float("nan")),
                      dict(nll=-0.1), dict(logits_sha256="0"*63)):
            broken = deepcopy(row)
            broken["scores"]["w8"]["steps"][0].update(patch)
            with self.assertRaises(ValueError):
                audit.check_sentence(broken, [1, 2, 3])

    def test_thread_compatibility_is_separate(self):
        row = example()
        del row["scores"]["row4"]["teacher4"]
        with self.assertRaises(ValueError):
            audit.check_sentence(row, [1, 2, 3])
        row = example()
        row["teacher_unequal"] = 1
        with self.assertRaises(ValueError):
            audit.check_sentence(row, [1, 2, 3])

    def test_token_weighted_perplexity(self):
        def sample(n, loss):
            labels = [dict(top1=0)]*n
            return dict(scores=dict(
                t=dict(steps=labels, nll_sum=0.),
                c=dict(steps=labels, nll_sum=loss, t=dict(cosine_sum=float(n), max_abs_error=1.,
                                                        abs_sum=float(n*audit.VOCAB)))))
        # One 16-way uncertainty and three perfect predictions give PPL=2.
        result = audit.aggregate([sample(1, math.log(16.)), sample(3, 0.)], "c", "t")
        self.assertEqual(result["perplexity"], 2.)
        self.assertEqual(result["top1_equal"], 4)
        self.assertEqual(result["mean_cosine"], 1.)
        self.assertEqual(result["mean_abs_error"], 1.)
        with self.assertRaises(ValueError):
            audit.compare_stats(result, dict(result, perplexity=8.5), "macro")

    def test_overlapping_evaluation_data(self):
        groups = {}
        serial = 100
        for name, (n, count) in audit.PARTITIONS.items():
            group = [audit.PROMPT + [7042, 30]] if name == "samples" else []
            for _ in range(n-len(group)):
                group.append([serial, 0])
                serial += 1
            left = count-sum(len(row)-1 for row in group)
            for i in range(left):
                group[-1-i%(n-1)].append(10)
            groups[name] = group
        audit.check_ids(groups)
        groups["holdout"][0] = list(groups["calibration"][0])
        with self.assertRaisesRegex(ValueError, "reused sentence"):
            audit.check_ids(groups)

    def test_preserve_mixed_w4_evidence(self):
        data = {}
        def metric(ppl, hit):
            return dict(perplexity=ppl, top1_equal=hit)
        for name in audit.SPLITS:
            data[name] = dict(w8=metric(5, 3), w4=metric(7, 2), row4=metric(6, 4),
                              channel8=metric(4, 5), channel4=metric(6, 1) if name == "samples" else metric(8, 3))
        self.assertEqual(audit.selection(data)["channel4"]["samples"]["equal_change"], -1)
        for alternative in (dict(channel4=metric(6, 4)), dict(channel8=metric(5, 4))):
            patched = deepcopy(data)
            patched["samples"].update(alternative)
            with self.assertRaises(ValueError):
                audit.selection(patched)

    def test_disabled_or_truncated_channel_group(self):
        widths = dict(qkv=576, ffn=576, out=192, down=1536)
        table = dict(alphas=dict(qkv=0.8, ffn=0.6, out=None, down=None),
                     powers={f"{i}.{k}": [0]*n for i in range(30) for k, n in widths.items()})
        audit.channel_shape(table)
        for k, v in (("29.out", 1), ("0.down", -1), ("1.ffn", 13), ("2.qkv", True)):
            table["powers"][k][-1] = v
            with self.assertRaises(ValueError):
                audit.channel_shape(table)
            table["powers"][k][-1] = 0
        table["powers"]["29.ffn"].pop()
        with self.assertRaises(ValueError):
            audit.channel_shape(table)

    def test_original_report_lock(self):
        with TemporaryDirectory(dir=Path.cwd()) as temp:
            path = Path(temp)/"record"
            path.write_bytes(b"abc")
            expected = audit.sha256(b"abc").hexdigest()
            self.assertEqual(audit.lock.locked(path, expected), b"abc")
            path.write_bytes(b"acb")
            with self.assertRaises(ValueError):
                audit.lock.locked(path, expected)


def replay():
    parser = ArgumentParser(allow_abbrev=False)
    parser.add_argument("--replay", action="store_true", required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    with TemporaryDirectory(dir=Path.cwd(), prefix="siant-quality-") as temp:
        output = Path(temp)/"quality.json"
        subprocess.run([sys.executable, "-IB", HERE/"smollm2_quality_audit.py", "--models", args.models,
                        "--output", output], check=True)
        subprocess.run([sys.executable, "-IBS", HERE/"check_quality_audit.py", "--models", args.models,
                        "--check", output, "--sha256", args.sha256], check=True)


if __name__ == "__main__":
    if "--replay" in sys.argv:
        replay()
    else:
        unittest.main()
