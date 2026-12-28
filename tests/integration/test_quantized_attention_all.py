#!/usr/bin/env python3
"""Independent unit cases for all-query coverage and prefix-bound summaries."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from hashlib import sha256
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_quantized_attention_all as audit


def vector(values):
    return audit.old.packed("f", values).hex()


def uniform(pos):
    """Uniform scores, three distinguishable GQA groups, one exceptional final value."""
    base = (-1., 3., 9.)

    def row(offset):
        v = [x+offset for x in base for _ in range(64)]
        return audit.old.Row([0.]*576, [0.]*192, [0.]*192, v, [1., 0.]*32)

    history = [row(0.)]*pos+[row(pos+1), row(999.)]
    query = "00000000"*576
    blocks = []
    first_batches = ((117, 123, 129), (117, 126, 135), (117, 129, 141), (117, 132, 147))[pos//128]
    for i, start in enumerate(range(0, pos+1, 128)):
        stop = min(start+128, pos+1)
        last = stop == pos+1
        coords, state = [], []
        for head in range(9):
            group = head//3
            coords.append(dict(head=head, kv_head=group, node=group, batch=first_batches[group]+3*i,
                               instruction=2+head%3, end_instruction=5+head%3 if last else None))
            state.extend([0., stop]+[stop*base[group]+(pos+1 if last else 0)]*64)
        blocks.append(dict(first=start, count=stop-start, fresh=i == 0,
                           coordinates=coords, states_f32le=vector(state)))
    # Last value lifts every prefix mean by exactly 1. The future 999 must be excluded.
    heads = vector([x+1 for x in base for _ in range(192)])
    return history, dict(position=pos, q_f32le=query, q_rope_f32le=query, heads_f32le=heads, blocks=blocks)


class AllQueries(unittest.TestCase):
    def test_whole_and_partial_blocks_outside_old_sample(self):
        for pos in (0, 2, 255, 256, 383, 384, 510):
            with self.subTest(pos=pos):
                rows, selected = uniform(pos)
                audit.verify_query(pos, selected, rows)

    def test_fourth_block_and_instructions(self):
        rows, valid = uniform(384)
        for path, bad in (
            (("first",), 383), (("count",), 128), (("fresh",), True),
            (("coordinates", 0, "batch"), 125), (("coordinates", 1, "instruction"), 2),
            (("coordinates", 6, "node"), 1), (("coordinates", 3, "kv_head"), 0),
            (("coordinates", 7, "end_instruction"), None),
        ):
            sample = deepcopy(valid)
            item = sample["blocks"][3]
            for p in path[:-1]:
                item = item[p]
            item[path[-1]] = bad
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, path[-1]):
                audit.verify_query(384, sample, rows)
        valid["blocks"].pop()
        with self.assertRaisesRegex(ValueError, "block count"):
            audit.verify_query(384, valid, rows)

    def test_nonselected_state_and_signed_zero(self):
        rows, valid = uniform(2)
        for field in ("q_f32le", "q_rope_f32le", "states_f32le", "heads_f32le"):
            sample = deepcopy(valid)
            item = sample["blocks"][0] if field == "states_f32le" else sample
            # The first component in each of these arrays is +0.
            item[field] = "00000080" + item[field][8:]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                audit.verify_query(2, sample, rows)
        with self.assertRaisesRegex(ValueError, "position"):
            audit.verify_query(3, valid, rows)

    def test_original_projection_is_exact_and_nonmutating(self):
        old = dict(schema="siant-attention-all-probe-1", selections=list(range(512)))
        sample = audit.original_view(old)
        self.assertEqual(sample["selections"], [1, 127, 128, 511])
        self.assertEqual(sample["schema"], "siant-attention-probe-1")
        self.assertEqual(len(old["selections"]), 512)
        for bad in (sample, dict(old, selections=list(range(511))), dict(old, selections=list(range(513)))):
            with self.assertRaises(ValueError):
                audit.original_view(bad)

    def test_aggregate_binds_visible_rows_only(self):
        tokens = [504, 3575, 282]
        rows = [dict(batches=132, key=i) for i in range(3)]
        queries = [dict(blocks=[i]) for i in range(3)]

        def sums(precision="w8a8"):
            records, total = audit.aggregate(precision, tokens, rows, queries)
            digests = [item["sha256"] for item in records]
            self.assertEqual(total, sha256(bytes.fromhex("".join(digests))).hexdigest())
            return digests

        baseline = sums()
        self.assertNotEqual(baseline[0], sums("w4a8")[0])
        tokens[2] += 1
        self.assertEqual(baseline[:2], sums()[:2])
        self.assertNotEqual(baseline[2], sums()[2])
        tokens[2] -= 1
        rows[1]["key"] += 7
        self.assertEqual([x == y for x, y in zip(baseline, sums())], [True, False, False])
        rows[1]["key"] -= 7
        queries[1]["blocks"][0] += 9
        self.assertEqual([x == y for x, y in zip(baseline, sums())], [True, False, True])

    def test_failed_second_precision_never_publishes(self):
        out = StringIO()
        args = ["check", "--models", ".", "--timing", ".", "--probe", __file__]
        with patch.object(sys, "argv", args), patch.object(audit.old.stream_timing, "read", return_value={}), \
                patch.object(audit, "check", side_effect=[{}, ValueError("forced failure")]), \
                redirect_stdout(out), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as code:
            audit.main()
        self.assertEqual(code.exception.code, 1)
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
