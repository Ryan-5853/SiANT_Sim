"""Small in-memory oracles and rejection tests. No Qwen assets or inference engine."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import qwen_greedy_512 as driver
import check_qwen_greedy_512 as archive
from qwen_feedback_cpu import F, q

cpu = driver.cpu
FMT = "w4a8"


class Arithmetic(unittest.TestCase):
    def test_source_formats(self):
        raw = np.array([0x8000, 0x3f80, 0x0001, 0xc000], "<u2")
        self.assertEqual(cpu.floats(raw).view("<u4").tolist(), [v << 16 for v in raw.tolist()])
        values = np.array([1.0000001, -0., -9.5], "<f4")
        self.assertEqual(cpu.floats(values).tobytes(), values.tobytes())
        with self.assertRaises(ValueError):
            cpu.floats(raw.astype("i2"))

    def test_dot_width_and_activation_rounding(self):
        for width in (1024, 2048, 3584):
            v = np.full(width, -128, np.int8)
            w = np.stack([v, np.full(width, 127, np.int8), np.arange(width).astype("i1")])
            y = cpu.dot(w, v)
            self.assertEqual(y.dtype, np.int32)
            self.assertEqual(y.tolist(), [sum(int(a)*int(b) for a, b in zip(row, v)) for row in w])
        with self.assertRaises(ValueError):
            cpu.dot(w.astype(np.float32), v)
        with self.assertRaises(ValueError):
            cpu.dot(np.zeros((1, 131072), "i1"), np.zeros(131072, "i1"))
        w = {"test": np.eye(5, dtype="i1"), "test.scale": np.ones(5, F)}
        x = np.array([127, 2.5, 3.5, -2.5, -3.5], F)
        self.assertEqual(cpu.project(w, "test", x).tolist(), [127, 2, 4, -2, -4])

    def test_incremental_state_against_full_prefix(self):
        # Dense, different inputs per position and head. Check both history
        # mechanisms against the original whole-prefix recurrence.
        rng = np.random.default_rng(302)
        n = 7

        def values(*shape):
            return rng.uniform(-.5, .5, shape).astype(F)

        x = np.arange(n, dtype=F)[:, None]
        names = dict(qkv=6144, z=2048, a=16, b=16)
        tables = {"linear_attn.in_proj_"+k+".weight": values(n, size) for k, size in names.items()}
        for k, size in zip("qkv", (4096, 512, 512)):
            tables["self_attn."+k+"_proj.weight"] = values(n, size)
        w = {"linear_attn.A_log": values(16), "linear_attn.dt_bias": values(16),
             "linear_attn.conv1d.weight": values(6144, 1, 4), "linear_attn.norm.weight": values(128),
             "self_attn.q_norm.weight": values(256), "self_attn.k_norm.weight": values(256)}

        def batch(name, arg):
            if name in ("self_attn.o_proj.weight", "linear_attn.out_proj.weight"):
                return arg.copy()
            return tables[name][arg[:, 0].astype(int)]

        def single(weights, name, arg):
            return batch(name, arg[None])[0]

        linear, full = cpu.Linear(), cpu.Full(n)
        c, s = cpu.rotary_table(n)
        with patch.object(cpu, "project", single):
            out1 = np.stack([linear.step(row, w) for row in x])
            out2 = np.stack([full.step(row, w, c[i], s[i]) for i, row in enumerate(x)])
            with self.assertRaisesRegex(ValueError, "KV capacity"):
                full.step(x[0], w, c[0], s[0])
        self.assertEqual(out1.tobytes(), q.linear_attention(x, w, batch)[0].tobytes())
        self.assertEqual(out2.tobytes(), q.full_attention(x, w, batch)[0].tobytes())


class Toy:
    def __init__(self):
        self.past = 0
        self.seen = []

    def step(self, token):
        self.seen.append(token)
        self.past += 1
        y = np.zeros(11, F)
        y[(self.past+token) % 11] = 1
        return y

    def state_hashes(self):
        return [dict(layer=i, **{k: "c"*64 for k in (("conv", "recurrent") if i % 4 < 3 else ("k", "v"))})
                for i in range(24)]


def trace(length=512, eos=driver.EOS):
    dec = Toy()
    with patch.object(driver, "VOCAB", 11):
        row = driver.generate(dec, length, eos, lambda p, data: None, lambda: None)
    row.update(eos_id=eos, elements=row["positions"]*archive.VOCAB, max_new_tokens=length-4)
    return row, dec.seen


class Feedback(unittest.TestCase):
    def test_ties_nonfinite_and_one_bit(self):
        with patch.object(driver, "VOCAB", 4):
            self.assertEqual(driver.select(np.array([0., 7., 1., 7.], F)), (1, 3))
            with self.assertRaises(ValueError):
                driver.select(np.array([0., np.nan, 1., 2.], F))
        raw = np.array([0., 1.], "<f4").tobytes()
        driver.compare_row(1, raw, raw)
        for bit in (0, 4):
            damaged = bytearray(raw)
            if bit == 0:
                damaged[3] ^= 128  # signed zero
            else:
                damaged[4] ^= 1
            with self.assertRaisesRegex(ValueError, f"position 127, ID {bit//4}"):
                driver.compare_row(127, damaged, raw)
        with self.assertRaisesRegex(ValueError, "truncated"):
            driver.compare_row(511, raw[:-1], raw)

    def test_final_token_never_consumed(self):
        row, seen = trace()
        archive.validate_trace(row, 512, driver.EOS)
        self.assertEqual(seen, driver.PROMPT+row["generated_ids"][:-1])
        self.assertEqual((len(seen), row["selections"], row["fed_back_tokens"]), (512, 508, 507))
        self.assertEqual(row["last_generated_id"], row["steps"][511]["top1"])
        self.assertFalse(row["last_selection_fed_back"])

    def test_prompt_winners_and_eos(self):
        row, _ = trace(16)
        eos = row["generated_ids"][0]
        early, seen = trace(16, eos)
        self.assertEqual(seen, driver.PROMPT)
        self.assertEqual(early["generated_ids"], [eos])
        self.assertEqual(early["stop_reason"], "eos")
        self.assertEqual(trace(16, None)[0]["generated_ids"], row["generated_ids"])
        prefix_eos = row["steps"][0]["top1"]
        self.assertEqual(trace(16, prefix_eos)[0]["generated_ids"][0], eos)
        self.assertNotEqual(prefix_eos, eos)

    def test_skip_reorder_wrong_feedback_and_eos_contract(self):
        row, _ = trace()
        for key, value in (("fed_back_tokens", 508), ("last_selection_fed_back", True),
                           ("eos_id", None), ("stop_reason", "eos"), ("steps", row["steps"][:-1]),
                           ("input_ids", row["input_ids"]+[row["last_generated_id"]]),
                           ("cpu_only_state", row["cpu_only_state"][::-1])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                archive.validate_trace(dict(row, **{key: value}), 512, driver.EOS)
        for key, value in (("position", 127), ("top1", 192), ("top2_values_f32le", "0000807f0000803f"),
                           ("logits_sha256", "invalid")):
            bad = deepcopy(row)
            bad["steps"][128][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                archive.validate_trace(bad, 512, driver.EOS)


def fixture():
    row, _ = trace(8)
    spec = archive.contract(FMT, 8, driver.EOS)
    limits = archive.limits(8, FMT)
    plan = q.budget.plan(8)["variants"][FMT]
    sent = archive.ROW_BYTES*8
    end = plan["modeled_bytes"]-archive.ROW_BYTES
    layout = dict(schema_version="0.1", alignment=32,
                  ddr=[dict(address=0, bytes=end, read_bytes=100, write_bytes=0),
                       dict(name="scratch.logits", address=end, bytes=archive.ROW_BYTES,
                            writable=True, read_bytes=0, write_bytes=sent)],
                  axi=[dict(address=1 << 24, bytes=128)], dtcm=[dict(address=2 << 24, bytes=64)])
    manifest = dict(**spec, build={"revision": "fixture"}, save_logits=True, wire_log=False,
                    node_count=1, window_count=2, limits=limits, images=[])
    dev = dict(ddr_bytes=limits["ddr_bytes"], node_count=1, window_count=2, v01_loadable=False,
               frame_replayable=False, requests=27, replies=27, load_bytes=100, store_bytes=sent)
    result = dict(**spec, status="OK", input_ids=row["input_ids"], generated_ids=row["generated_ids"],
                  top1=[s["top1"] for s in row["steps"]], positions=8, commits=8, attempts=8, aborted=0,
                  stop_reason=row["stop_reason"], logits_file="logits.bin", logits_sha256=row["logits_sha256"],
                  host_logits_read_bytes=sent, layout_file="layout.json", context=8, device=dev,
                  weight_bytes=plan["weight_bytes"], ddr_allocated_bytes=plan["modeled_bytes"],
                  kv_capacity_bytes=8*24576, recurrent_and_history_capacity_bytes=40402944,
                  axi_reserved_bytes=128, dtcm_reserved_bytes=64, ddr_read_bytes=100, ddr_write_bytes=sent)
    return row, {"manifest.json": manifest, "result.json": result, "layout.json": layout}


class Audit(unittest.TestCase):
    def test_bound_metadata_and_scope(self):
        row, docs = fixture()
        with patch.dict(archive.IMAGES, {FMT: archive.sha(b"[]")}), \
                patch.dict(archive.SHORT, {FMT: row["first_eight_logits_sha256"]}):
            def validate(changed):
                def raw(obj):
                    return archive.canonical(obj).encode()
                changed["result.json"]["layout_sha256"] = archive.sha(raw(changed["layout.json"]))
                data = {k: raw(v) for k, v in changed.items()}
                record = dict(**archive.identity(FMT), **row, requests=27, limits=archive.limits(8, FMT),
                              run_sha256={k: archive.sha(v) for k, v in data.items()}, build={"revision": "fixture"})
                archive.validate(record, data, changed, FMT, 8, driver.EOS)
                return data, record

            data, record = validate(docs)
            for name, key, v in (("manifest", "images", [1]), ("manifest", "projection", "tile"),
                                 ("result", "generated_ids", [1]), ("result", "logits_sha256", "0"*64),
                                 ("result", "numeric_valid", True), ("result", "host_logits_read_bytes", 2),
                                 ("result", "commits", 7), ("layout", "alignment", 16)):
                changed = deepcopy(docs)
                changed[name+".json"][key] = v
                with self.subTest(field=key), self.assertRaises(ValueError):
                    validate(changed)
            for flag in ("native_comparison", "state_comparison", "measured_hardware", "v01_loadable"):
                with self.subTest(flag=flag), self.assertRaises(ValueError):
                    archive.validate(dict(record, **{flag: True}), data, docs, FMT, 8, driver.EOS)
            with self.assertRaises(ValueError):
                archive.validate(record, data, docs, FMT, 512, driver.EOS)
            with self.assertRaises(ValueError):
                archive.validate(record, data, docs, FMT, 8, None)

    def test_child_failure_no_output_or_temporary_file(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            fake = folder/"fake"
            fake.write_text("#!/bin/sh\nwhile [ \"$1\" != --output ]; do shift; done\n"
                            "mkdir \"$2\"\nprintf partial > \"$2/logits.partial\"\nexit 2\n")
            fake.chmod(0o700)
            out = folder/"new"
            cmd = [sys.executable, "-IBO", HERE/"qwen_greedy_512.py", "--source", folder, "--precision", FMT,
                   "--generator", fake, "--stack", folder, "--output", out]
            bad = subprocess.run(cmd, capture_output=True, timeout=20)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn(b"exit status 2", bad.stderr)
            self.assertEqual(list(folder.iterdir()), [fake])
            out.mkdir()
            existing = subprocess.run(cmd, capture_output=True, timeout=20)
            self.assertIn(b"output already exists", existing.stderr)
            self.assertEqual(list(out.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
