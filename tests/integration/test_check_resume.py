"""Tests for the post-run checker. Only synthetic data unless --runs is set."""
import argparse
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_resume as check
import check_steady as steady
import generation_wire as wire
import resume_accounting as acc
import resume_reference as ref
import runtime_inventory as runtime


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

    def test_frozen_inputs(self):
        stamp = lambda n: ref.digest(bytes([n]))
        host = dict(peer_sha256=stamp(4))
        header = dict(hal19=host, elf_sha256=stamp(5))
        for rx in (None, 0, 2):
            for mode in ("hooks", "pages", "audit"):
                with self.subTest(rx=rx, mode=mode):
                    if rx is None and mode != "hooks":
                        with self.assertRaises(ValueError):
                            runtime.expected(host, stamp(1), stamp(2), rx, mode)
                        continue
                    role = header if rx is not None else host
                    files = runtime.expected(role, stamp(1), stamp(2), rx, mode)
                    self.assertEqual(len(files), 9 if rx is None else (42 if mode == "hooks" else 45))
                    self.assertEqual(files["fixtures/weights.bin"], stamp(1))
                    self.assertEqual(files["fixtures/peer.so"], stamp(4))
                    doc = dict(runtime_sha256=ref.digest(ref.encode(files)), header=role, planner_sha256=stamp(2))
                    def verify(data):
                        runtime.verify_span(data, stamp(1), rx, mode)

                    changes = [(("runtime_sha256",), lambda v: stamp(3)),
                               (("planner_sha256",), lambda v: stamp(3))]
                    if mode != "hooks":
                        with self.assertRaisesRegex(ValueError, "missing peripheral"):
                            verify(doc)
                        nodes = [dict(counts=dict(r4=10, w4=3), accesses=13, page_state_sha256=stamp(i),
                                      guest_trace_sha256=stamp(4+i)) for i in range(4)]
                        doc["mmio"] = dict(mode=mode, runtime_files=files, nodes=nodes)
                        changes.extend([
                            (("mmio", "nodes", 0, "counts"), lambda v: []),
                            (("mmio", "nodes", 1, "accesses"), float),
                            (("mmio", "nodes", 2, "page_state_sha256"), lambda v: "x"*64),
                            (("mmio", "mode"), lambda v: "hooks"),
                            (("mmio", "runtime_files"), lambda v: dict(v, debug=stamp(9))),
                        ])
                        # A self-consistent replacement list still has to match
                        # the independently known controller, wheel and UART.
                        for target in ("fixtures/port.json", "fixtures/mmio.txt", "fixtures/firmware_feedback.py",
                                       "package/unicorn/lib/libunicorn.so.2"):
                            new = deepcopy(doc)
                            new["mmio"]["runtime_files"][target] = stamp(8)
                            new["runtime_sha256"] = ref.digest(ref.encode(new["mmio"]["runtime_files"]))
                            with self.assertRaisesRegex(ValueError, "fixture"):
                                verify(new)
                    else:
                        with self.assertRaisesRegex(ValueError, "unexpected peripheral"):
                            verify(dict(doc, mmio=None))
                    reject_mutations(doc, verify, changes)
                    live = runtime.expected(role, stamp(1), stamp(2), rx, mode, dict(mmio=mode))
                    self.assertNotIn("fixtures/mmio.txt", live)
                    self.assertNotEqual(live["fixtures/firmware_feedback.py"], files["fixtures/firmware_feedback.py"])
                    self.assertEqual(live["fixtures/siant-fw-steady-plan"], stamp(2))
                    for matrix in ref.MATRICES:
                        self.assertEqual(live["fixtures/"+matrix], ref.digest(b""))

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

    def test_snapshot_scope(self):
        cfg = dict(positions=17, interval=8)
        self.assertEqual(steady.limits(cfg, None), (17, True))
        for k in (8, 16, 17):
            self.assertEqual(steady.limits(cfg, k), (k, False))
        for k in (0, -8, 1, True, 8.0, 15, 18, 24):
            with self.assertRaises(ValueError):
                steady.limits(cfg, k)

    def test_peripheral_evidence(self):
        info = [dict(counts={"r4": 10, "w4": 3}, accesses=13,
                     guest_trace_sha256=ref.digest(bytes([k])), page_state_sha256=ref.digest(bytes([k, k])))
                for k in range(4)]
        self.assertEqual(steady.mmio_counts(info, None), info)
        newer = [dict(t, counts={"r4": 11, "w4": 3}, accesses=14, guest_trace_sha256=ref.digest(bytes([k+8])))
                 for k, t in enumerate(info)]
        def check_new(data):
            return steady.mmio_counts(data, info)

        self.assertEqual(reject_mutations(newer, check_new, [
            ((0, "accesses"), float), ((1, "counts", "w4"), lambda _: -1),
            ((2, "counts"), lambda _: {"r8": 11, "w4": 3}),
            ((2, "counts"), lambda _: {"r4": 13, "w4": 1}),
            ((3, "guest_trace_sha256"), lambda _: info[3]["guest_trace_sha256"]),
        ]), 5)
        with self.assertRaises(ValueError):
            steady.mmio_counts(newer[1:], info)


def exercise_steady(build, manifest, driver, work, raw, name, ctx):
    """Independent process. Keep readers outside the worker's mount namespace."""
    folder = work/"steady"
    cmd = [sys.executable, "-BIS", HERE.parent/"firmware/port/steady_hal19.py",
           "--planner", build/"bin/siant-fw-steady-plan", "--manifest", manifest, "--mode", "c",
           "--driver", driver, "--schedule", "paired", "--positions", "9", "--interval", "8", "--output", folder]
    subprocess.run(cmd, check=True, timeout=300)
    pin = ref.digest((folder/"origin.json").read_bytes())

    def audit(n=None):
        return steady.audit(raw, name, "c", ctx, folder, pin, stop=n)

    first = audit(8)
    acc.equal(first["session_complete"], False, "prefix cannot certify session")
    acc.equal(first["generated"], 4, "prefix token count")
    final = audit()
    ref.need(final["session_complete"] and not final["full_context"] and final["restores"] == 0
             and final["positions"] == 9 and final["generated"] == 5, "nine-step audit")
    acc.equal(final["planner_sha256"], ref.digest((build/"bin/siant-fw-steady-plan").read_bytes()), "planner")
    replay = wire.Replay(build)
    pages = replay.pages(ctx[1], name, 0, 9, 8)
    for page, snapshot in zip(pages, final["snapshots"], strict=True):
        wire.compare(page, acc.read_document(folder/snapshot["folder"]/"report.json", snapshot["report_sha256"]))
    targets = [
        ("origin.json", ("config", "past")),
        ("through-007/report.json", ("restores",)),
        ("through-008/report.json", ("traffic", "decode", "generations_after", 6)),
        ("through-008/report.json", ("cumulative", "sequences", "0")),
        ("through-008/report.json", ("cumulative", "batches")),
        ("through-008/report.json", ("input_id",)),
        ("report.json", ("snapshots", 1, "past")),
        ("report.json", ("generated_ids", 3)),
        ("report.json", ("cumulative", "observations", "dma_segments"))]
    for filename, path in targets:
        doc = acc.read_document(folder/filename)
        original = (folder/filename).read_bytes()

        def rerun(changed):
            (folder/filename).write_bytes(ref.encode(changed))
            audit()

        try:
            reject_mutations(doc, rerun, [(path, lambda v: v+1)])
        finally:
            (folder/filename).write_bytes(original)
    (folder/"report.json").rename(folder/"interrupted.json")
    ref.need(not audit(9)["session_complete"], "last snapshot alone cannot certify session")
    try:
        audit()
    except ValueError:
        pass
    else:
        raise AssertionError("session with missing final proof")
    print("Continuous C checked all 9 positions and rejected", len(targets)+1, "invalid session records")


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
        with ref.reference(stream, full) as raw:
            exercise_steady(build, manifest, driver, work, raw, name, ctx)
        with ref.reference(stream, full) as raw, launcher.prepared(
                planner=planner, manifest=manifest, schedule=schedule, mode="c", driver=driver) as run:
            seed = work/"start"
            pin = ref.export(seed, ref.packet(raw, name, full, 127))

            replay = wire.Replay(build)

            def exercise(at, n, prefix, sha, out):
                run(prefix, sha, n, out)
                doc = check.check(raw, name, schedule, "c", at, n, prefix, out, ctx)
                acc.equal(doc["planner_sha256"], ref.digest(planner.read_bytes()), "planner")
                acc.equal(doc["header"]["peer_sha256"], ref.digest(driver.read_bytes()), "driver")
                expected, = replay.pages(ctx[1], name, at, n)
                wire.compare(expected, doc)
                return doc

            both = exercise(127, 2, seed, pin, work/"both")
            left = exercise(127, 1, seed, pin, work/"first")
            right = exercise(128, 1, work/"first/next", left["next_metadata_sha256"], work/"second")
            acc.equal(left["steps"]+right["steps"], both["steps"], "restart step split")
            acc.equal(right["initial_kv_sha256"], left["final_kv_sha256"], "restart history")
            acc.equal(right["final_kv_sha256"], both["final_kv_sha256"], "restart result")
            acc.equal(right["next_metadata_sha256"], both["next_metadata_sha256"], "next packet")
            details = ref.check_files(raw, name, full, 127, 2, seed, work/"both")
            expected, = replay.pages(ctx[1], name, 127, 2)
            wrong = ref.digest(b"wrong wire")
            for field in ("requests_sha256", "replies_sha256"):
                fake = dict(both, **{field: wrong})
                try:
                    wire.compare(expected, fake)
                except ValueError:
                    continue
                raise AssertionError(f"accepted fictitious {field}")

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
