"""Tests for the post-run checker. Only synthetic data unless --runs is set."""
import argparse
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_resume as check
import resume_accounting as acc
import resume_reference as ref


def reject_mutations(doc, verify, variants):
    verify(doc)
    for path, action in variants:
        other = deepcopy(doc)
        parent = other
        for name in path[:-1]:
            parent = parent[name]
        parent[path[-1]] = action(parent[path[-1]])
        try:
            verify(other)
        except ValueError:
            continue
        raise AssertionError(f"accepted a changed report at {path}")
    return len(variants)


class Budgets(unittest.TestCase):
    def test_exact_types_and_shapes(self):
        for wrong in (False, 0.0, [], None):
            with self.assertRaises(ValueError):
                acc.equal({"a": [0]}, {"a": [wrong]}, "a")
        self.assertEqual(acc.quotient(14, 7), 2)
        for n in (-7, 1):
            with self.assertRaises(ValueError):
                acc.quotient(n, 7)
        for text in (None, "", "x"*64, "00"*32, "Ab"*32):
            with self.assertRaises(ValueError):
                acc.check_sha(text)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"r.json"
            path.write_bytes(b'{"n":5}')
            self.assertEqual(acc.read_document(path, ref.digest(path.read_bytes())), {"n": 5})
            with self.assertRaisesRegex(ValueError, "archive"):
                acc.read_document(path, "1"*64)
            path.write_bytes(b'{"n":5,"n":6}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                acc.read_document(path)

    def test_history_blocks(self):
        start = acc.totals(acc.startup())
        self.assertEqual((start["frames"], start["mcu_frames"], start["request_bytes"]), (16, 8, 832))
        for pos, blocks, pages in [(0, 0, 0), (1, 1, 1), (16, 1, 1), (17, 1, 2), (128, 1, 8),
                                   (129, 2, 9), (256, 2, 16), (257, 3, 17), (384, 3, 24), (511, 4, 32)]:
            with self.subTest(past=pos):
                values = acc.totals(acc.restoration(pos))
                self.assertEqual(values["frames"], 900*blocks)
                self.assertEqual(values["mcu_frames"], 360*blocks)
                self.assertEqual(values["dma_segments"], 360*pages)
                self.assertEqual(values["request_bytes"], values["reply_bytes"])
                self.assertEqual(values["load_bytes"], values["store_bytes"])
                self.assertEqual(values["store_bytes"], 46080*pos)
                for endpoint in ("3", "131"):
                    self.assertEqual(values["by_endpoint"][endpoint], {})

    def test_one_query_per_head(self):
        for p in ("f32", "w4a8", "w8a8"):
            for schedule in ("pipeline", "paired"):
                base, start = acc.opcode_budget(p, schedule, 1, 0)
                ops, gens = acc.opcode_budget(p, schedule, 1, 3)
                self.assertEqual(ops["ATT_END"], 270)
                self.assertEqual(ops["ATT_STEP"], 1080)
                self.assertEqual(ops["LOAD"]-base["LOAD"], 540)
                self.assertEqual(ops["PREFETCH"], ops["LOAD"]+ops["LOAD_ASYNC"])
                self.assertEqual(ops["STORE"], ops["RESERVE"])
                self.assertEqual(ops["FLUSH"], ops["RESERVE"])
                self.assertEqual(sum(gens), ops["PREFETCH"]+ops["RESERVE"])
                self.assertEqual(sum(gens)-sum(start), 540)
                self.assertEqual(gens[3::4], start[3::4])
                self.assertEqual(gens[4]-start[4], 90 if schedule == "paired" else 0)
                self.assertEqual("2e" in ops, p == "w4a8")
                self.assertEqual("2b" in ops, p != "f32")
        with self.assertRaises(ValueError):
            acc.opcode_budget("bf16", "paired", 1, 0)

    def test_transport_match(self):
        a = dict(mode="c", header={}, observations={"load_bytes": 4}, frames=2, rx=None)
        b = dict(a, mode="hal", rx=2, header={"source": "x"}, observations={"load_bytes": 4, "uart_replies": 2})
        self.assertEqual(reject_mutations(b, lambda d: check.compare(a, d), [
            (("mode",), lambda _: "c"), (("frames",), float), (("observations", "load_bytes"), lambda n: n-1)
        ]), 3)


def regress(build, driver, manifest, greedy, runs):
    # Import the isolated launcher after the independent verifier.
    sys.path.insert(0, str(HERE.parent/"firmware/port"))
    import resume_hal19 as launcher

    name = "canonical-w4a8"
    schedule = "paired"
    ctx = acc.limits(runs, name, schedule)
    full = ctx[0]
    planner = build/"bin/siant-fw-resume-plan"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        stream = work/"reference.bin"
        ref.materialize(greedy/name/"full/validation.json", full, stream)
        with ref.reference(stream, full) as raw, launcher.prepared(
                planner=planner, manifest=manifest, schedule=schedule, mode="c", driver=driver) as run:
            seed = work/"start"
            pin = ref.export(seed, ref.packet(raw, name, full, 127))

            def exercise(at, n, prefix, sha, out):
                run(prefix, sha, n, out)
                doc = check.check(raw, name, schedule, "c", at, n, prefix, out, ctx)
                acc.equal(doc["planner_sha256"], ref.digest(planner.read_bytes()), "planner")
                acc.equal(doc["header"]["peer_sha256"], ref.digest(driver.read_bytes()), "driver")
                return doc

            both = exercise(127, 2, seed, pin, work/"both")
            left = exercise(127, 1, seed, pin, work/"first")
            right = exercise(128, 1, work/"first/next", left["next_metadata_sha256"], work/"second")
            acc.equal(left["steps"]+right["steps"], both["steps"], "restart step split")
            acc.equal(right["initial_kv_sha256"], left["final_kv_sha256"], "restart history")
            acc.equal(right["final_kv_sha256"], both["final_kv_sha256"], "restart result")
            acc.equal(right["next_metadata_sha256"], both["next_metadata_sha256"], "next packet")
            details = ref.check_files(raw, name, full, 127, 2, seed, work/"both")

            def accept(obj):
                check.verify(obj, name, schedule, "c", 127, 2, None, ctx, details,
                             both["initial_kv_sha256"], both["final_kv_sha256"])

            def bump(value):
                return value+1

            def bad_digest(value):
                return ("c" if value[0] != "c" else "d")+value[1:]

            broken = [(("input_ids", 1), bump), (("generated_ids", 1), bump),
                      (("hardware_verified",), int), (("deployable",), lambda _: True),
                      (("steps", 1, "top2"), bump), (("steps", 1, "batches"), bump),
                      (("steps", 1, "logits_sha256"), bad_digest),
                      (("initial_kv_sha256", "keys.bin"), bad_digest),
                      (("final_kv_sha256", "values.bin"), bad_digest),
                      (("next_metadata_sha256",), bad_digest), (("layout_sha256",), bad_digest),
                      (("prefix_offset",), bump), (("ddr_bytes",), bump),
                      (("observations", "prefetch_bytes"), bump), (("observations", "dma_segments"), bump),
                      (("traffic", "startup", "replies_sha256"), bad_digest),
                      (("traffic", "restore", "generations_after", 3), bump),
                      (("traffic", "restore", "by_endpoint", "129", "frames"), bump),
                      (("traffic", "restore", "operations", "FLUSH"), bump),
                      (("traffic", "decode", "by_endpoint", "3", "request_bytes"), bump),
                      (("traffic", "decode", "operations", "ATT_STEP"), bump),
                      (("traffic", "decode", "operations", "ATT_END"), bump),
                      (("traffic", "decode", "generations_after", 0), bump)]
            print("Verified 127+2 and 127+1 -> 128+1, rejected", reject_mutations(both, accept, broken),
                  "invalid continuations")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        unittest.main()
    else:
        parser = argparse.ArgumentParser(allow_abbrev=False)
        for key in ("build", "driver", "manifest", "greedy", "runs"):
            parser.add_argument("--"+key, required=True, type=Path)
        regress(**vars(parser.parse_args()))
