"""Independent byte layout and reference checks for the optional 24-layer snapshot."""
import array
import hashlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(sys.argv.pop(1)).resolve()
ROOT = Path(sys.argv.pop(1)).resolve()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def vector(raw):
    values = array.array("f")
    values.frombytes(raw)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def chunk(path, entry):
    with path.open("rb") as src:
        src.seek(entry["offset"])
        return src.read(math.prod(entry["shape"]) * 4)


class Decoder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Qwen layer ", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.index = 0

    def run_cli(self, *args, code=0):
        self.index += 1
        folder = self.temp / f"case {self.index}"
        p = subprocess.run([CLI, *args, "--output", folder], cwd=self.temp, text=True,
                           capture_output=True, timeout=2400)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(read(folder / "result.json")["status"],
                         {0: "OK", 2: "CONFIG", 3: "NUMERIC", 4: "MISMATCH"}[code])
        return folder

    @staticmethod
    def full_shapes():
        # Sparse two-position full attention layer. All learned tensors are
        # zero. A constant residual survives both residual additions and
        # the learned RMS scale is centered around 1, not around zero.
        return {
            "self_attn.q_proj.weight": [4096, 1024], "self_attn.k_proj.weight": [512, 1024],
            "self_attn.v_proj.weight": [512, 1024], "self_attn.q_norm.weight": [256],
            "self_attn.k_norm.weight": [256], "self_attn.o_proj.weight": [1024, 2048],
            "input_layernorm.weight": [1024], "post_attention_layernorm.weight": [1024],
            "mlp.gate_proj.weight": [3584, 1024], "mlp.up_proj.weight": [3584, 1024],
            "mlp.down_proj.weight": [1024, 3584], "input": [2, 1024],
            "hidden_states": [2, 1024], "expected_heads": [2, 2048], "expected": [2, 1024],
            "expected_residual": [2, 1024], "expected_post_norm": [2, 1024],
            "expected_product": [2, 3584], "expected_output": [2, 1024],
        }

    def synthetic(self):
        shapes = self.full_shapes()
        binary = self.temp / "layer.bin"
        table, offset = [], 0
        with binary.open("xb") as out:
            for name, shape in sorted(shapes.items()):
                size = 4 * math.prod(shape)
                table.append(dict(name=name, shape=shape, dtype="f32", offset=offset, bytes=size))
                if name in ("input", "expected_output", "expected_residual", "hidden_states",
                            "expected_post_norm"):
                    out.seek(offset)
                    out.write(b"\0\0\x80?" * (size // 4))
                offset += size
            out.truncate(offset)
        source = self.temp / "manifest.json"
        spec = dict(schema_version="0.1", model_id="Qwen/Qwen3.5-0.8B",
                    revision="2fc06364715b967f1860aea9cf38778875588b17",
                    positions=2, layer_type="full_attention", layer_index=3, byte_order="little",
                    tensors=list(reversed(table)), image=dict(file="layer.bin", bytes=offset,
                    sha256=hashlib.sha256(binary.read_bytes()).hexdigest()))
        source.write_text(json.dumps(spec), encoding="utf-8")
        out = self.run_cli("--manifest", source, "--inject", "1:commit")
        result = read(out / "result.json")
        self.assertTrue(result["rollback_verified"])
        self.assertEqual((result["commits"], result["aborted"]), (2, 1))
        self.assertEqual(result["elements"], 2 * 10752)
        self.assertLess(result["max_abs_error"], 1e-6)
        self.assertEqual(chunk(out / "actual.bin", result["comparisons"]["output"]),
                         b"\0\0\x80?" * 2048)
        self.run_cli("--manifest", source, "--inject", "2:commit", code=2)
        self.run_cli("--manifest", source, "--tile-cols", "2", code=2)
        spec["image"]["sha256"] = "f" * 64
        source.write_text(json.dumps(spec), encoding="utf-8")
        self.run_cli("--manifest", source, code=2)
        self.run_cli("--stack", self.temp, code=2)

    def coded(self):
        # Synthetic, constant residual and zero matrix codes. Deliberately
        # corrupt late rows after recomputing the file hash so the kernels
        # must reject invalid codes and scales themselves.
        for bits in (8, 4):
            directory = self.temp / f"width-{bits}"
            directory.mkdir()
            binary, source = directory / "layer.bin", directory / "manifest.json"
            rows, offset = [], 0
            with binary.open("xb") as dst:
                def add(name, shape, dtype, ones):
                    nonlocal offset
                    size = math.prod(shape) * int(dtype[1:]) // 8
                    rows.append(dict(name=name, shape=shape, dtype=dtype, offset=offset, bytes=size))
                    if ones:
                        dst.seek(offset)
                        dst.write(b"\0\0\x80?" * (size // 4))
                    offset += size

                for name, shape in self.full_shapes().items():
                    matrix = len(shape) == 2 and name.endswith(".weight")
                    ones = name in ("input", "expected_output", "expected_residual",
                                    "hidden_states", "expected_post_norm")
                    add(name, shape, f"i{bits}" if matrix else "f32", ones)
                    if matrix:
                        add(name + ".scale", [shape[0]], "f32", True)
                dst.truncate(offset)
            spec = dict(schema_version="0.1", model_id="Qwen/Qwen3.5-0.8B",
                        revision="2fc06364715b967f1860aea9cf38778875588b17", positions=2,
                        layer_type="full_attention", layer_index=3, byte_order="little",
                        precision=f"w{bits}a8", tensors=list(reversed(rows)),
                        image=dict(file="layer.bin", bytes=offset))
            table = {entry["name"]: entry for entry in rows}

            def save():
                spec["image"]["sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
                source.write_text(json.dumps(spec), encoding="utf-8")

            save()
            out = self.run_cli("--manifest", source, "--inject", "1:commit")
            result = read(out / "result.json")
            self.assertEqual(result["precision"], f"w{bits}a8")
            self.assertTrue(result["rollback_verified"])
            self.assertEqual(result["activation_scales"]["mlp.down_proj.weight"], [1, 1])
            self.assertEqual(result["projection_scale_bytes"],
                             3 * sum(row["bytes"] for row in rows if row["name"].endswith(".scale")))
            self.assertEqual(result["projection_weight_bytes"],
                             3 * sum(row["bytes"] for row in rows if row["dtype"] != "f32"))
            spec["precision"] = "f32"
            save()
            self.run_cli("--manifest", source, code=2)
            spec["precision"] = f"w{bits}a8"
            key = "mlp.down_proj.weight"
            factor = table[key + ".scale"]
            factor["offset"] -= 4
            save()
            self.run_cli("--manifest", source, code=2)
            factor["offset"] += 4
            bad_code = table[key]["offset"] + table[key]["bytes"] - 1
            for index, content in ((bad_code, b"\x80"), (factor["offset"], bytes(4))):
                with binary.open("r+b") as dst:
                    dst.seek(bad_code)
                    dst.write(b"\0")
                    dst.seek(index)
                    dst.write(content)
                save()
                self.run_cli("--manifest", source, code=3)

    def position(self):
        for point in ("8:0:history", "3:0:tile-65", "3:3:history", "3:head:tile-1",
                      "3:25:commit", "3:head:commit:more"):
            self.run_cli("--stack", ROOT, "--execution", "position", "--interrupt", point, code=2)
        self.run_cli("--stack", ROOT, "--interrupt", "3:head:commit", code=2)
        # Compare against another loop ordering with no transaction faults.
        clean = self.run_cli("--stack", ROOT)
        out = self.run_cli("--stack", ROOT, "--execution", "position",
                           "--interrupt", "3:head:commit", "--tile-cols", "17")
        result = read(out / "result.json")
        self.assertEqual(result["execution"], "position_major")
        precision = read(ROOT / "head" / "manifest.json").get("precision", "f32")
        self.assertEqual(result["precision"], precision)
        self.assertEqual((result["attempts"], result["commits"], result["aborted"]), (9, 8, 1))
        self.assertTrue(result["rollback_verified"])
        self.assertEqual(result["max_projection_tile_bytes"], 65536)
        self.assertEqual(result["state_tile_bytes"], 17 * 128 * 4)
        self.assertEqual(result["tile_transfers"], 9 * 18 * 16 * 8)
        self.assertEqual(result["recurrent_and_history_capacity_bytes"],
                         2 * 18 * (16 * 128**2 + 3 * 6144) * 4)
        self.assertEqual(result["kv_capacity_bytes"], 8 * 6 * 2 * 512 * 4)
        self.assertEqual(result["elements"], 4_255_744)
        self.assertEqual((clean / "embedding.bin").read_bytes(), (out / "embedding.bin").read_bytes())
        weights = matrices = factors = peak = scale_count = macs = 0
        for name in [*(f"layer-{i}" for i in range(24)), "head"]:
            # Only parameter tensors and one gathered embedding row are
            # read per step. The comparison snapshots are not parameters.
            spec = read(ROOT / name / "manifest.json")
            for entry in spec["tensors"]:
                if "." in entry["name"]:
                    weights += entry["bytes"]
                if entry["name"].endswith(".scale"):
                    factors += entry["bytes"]
                if entry["name"].endswith(".weight") and len(entry["shape"]) == 2:
                    matrices += entry["bytes"]
                    rows, cols = entry["shape"]
                    macs += rows * cols
                    stride = entry["bytes"] // rows
                    height = min(rows, 65536 // stride)
                    coded = entry["dtype"] != "f32"
                    operands = (cols + 4 + height * 4) if coded else cols * 4
                    peak = max(peak, height * (stride + 4) + operands)
            report = read(out / name / "result.json")
            self.assertEqual(report["aborted"], 1)
            self.assertTrue(report["rollback_verified"])
            if precision != "f32":
                self.assertEqual(report["max_abs_error"], 0)
                self.assertEqual(report["activation_scales"], spec["oracle"]["activation_scales"])
                scale_count += sum(len(v) for v in report["activation_scales"].values())
            self.assertEqual((clean / name / "actual.bin").read_bytes(),
                             (out / name / "actual.bin").read_bytes())
        self.assertEqual(result["projection_operand_peak_bytes"], peak)
        self.assertEqual(result["projection_weight_bytes"], 9 * matrices)
        self.assertEqual(result["projection_scale_bytes"], 9 * factors)
        self.assertEqual(result["projection_macs"], 9 * macs)
        self.assertEqual(scale_count, 0 if precision == "f32" else 1496)
        embedding = 4 * 1024 if precision == "f32" else 1024 + 4
        weights += embedding
        self.assertEqual(result["embedding_read_bytes"], 9 * embedding)
        recurrence = 18 * 16 * 128**2 * 4
        history = 18 * 3 * 6144 * 4
        kv_row = 6 * 2 * 512 * 4
        # Eight queries re-read the two groups per earlier position.
        kv_history = 6 * 8 * 2 * 256 * 4
        terms = dict(weight_read_bytes=9 * weights, state_read_bytes=9 * recurrence,
                     state_write_bytes=9 * recurrence, history_read_bytes=9 * history,
                     history_write_bytes=9 * history, kv_write_bytes=9 * kv_row,
                     kv_read_bytes=kv_history * (sum(range(8)) + 3), kv_clear_bytes=kv_row)
        for key, value in terms.items():
            self.assertEqual(result[key], value, key)
        self.assertEqual(result["external_tensor_bytes"], sum(terms.values()))
        self.assertEqual(result["aborted_tensor_bytes"],
                         weights + 2 * (recurrence + history + kv_row) + 3 * kv_history)


    def bounded(self):
        from qwen_bounded import audit
        precision = read(ROOT / "head" / "manifest.json")["precision"]
        w4 = precision == "w4a8"
        cmd = ("--stack", ROOT, "--execution", "bounded")
        params = (507674112, 561925760, 250368) if w4 else (756481536, 810733184, 184832)
        weights, capacity, axi = params
        for args in (("--context", "7"), ("--tile-cols", "17"),
                     ("--window-bytes", "16384", "--tile-cols", "64"),
                     ("--ddr-bytes", str(capacity - 1)),
                     ("--axi-bytes", str(axi - 1)), ("--dtcm-bytes", "13471")):
            self.run_cli(*cmd, *args, code=2)
        self.run_cli("--stack", ROOT, "--wire-log", code=2)
        self.run_cli("--stack", ROOT, "--projection", "group", code=2)
        self.run_cli(*cmd, "--projection", "group", "--axi-bytes", str(axi - 1), code=2)
        out = self.run_cli(*cmd, "--interrupt", "3:head:commit", "--ddr-bytes", str(capacity),
                           "--axi-bytes", str(axi), "--dtcm-bytes", "13472",
                           *(["--wire-log"] if w4 else []))
        checks = audit(out)
        result = checks.result
        device = result["device"]
        attempts = 9
        self.assertEqual((result["attempts"], result["commits"], result["aborted"]), (9, 8, 1))
        self.assertTrue(result["rollback_verified"])
        self.assertEqual(result["elements"], 4_255_744)
        self.assertEqual(result["weight_bytes"], weights)
        self.assertEqual(result["ddr_allocated_bytes"], capacity)
        self.assertEqual(result["axi_reserved_bytes"], axi)
        self.assertEqual(result["dtcm_reserved_bytes"], 13472)
        self.assertEqual(result["max_abs_error"], 0)
        self.assertEqual(result["top1"], result["expected_top1"])
        self.assertEqual(device["operations_file"], "operations.jsonl" if w4 else None)
        self.assertEqual(checks.frames, device["requests"] if w4 else 0)
        self.assertEqual(result["weight_read_bytes"], attempts * (weights + 1028))
        self.assertEqual(result["kv_write_bytes"], attempts * 6 * 2 * 512 * 4)
        self.assertEqual(result["kv_read_bytes"], 6 * 8 * 2 * 256 * 4 * (sum(range(1, 9)) + 4))
        self.assertEqual(result["kv_clear_bytes"], 0)
        for access in ("read", "write"):
            self.assertEqual(result[f"history_{access}_bytes"], attempts * 18 * 3 * 6144 * 4)
            self.assertEqual(result[f"state_{access}_bytes"], attempts * 18 * 16 * 128 * 128 * 4)
        self.assertEqual(device["extensions"], dict(
            unit_offset=attempts * 61, causal_conv4_silu=attempts * 18 * 24,
            delta_coefficients=attempts * 18, delta_unit=attempts * 18 * 16,
            delta_tile=attempts * 18 * 16 * 128 // result["tile_cols"],
            sigmoid_gate=attempts * 6 * 8))
        ops = {(item["op"], item["fmt"]): item["count"] for item in device["instructions"]}
        self.assertEqual(ops[42, 2], attempts * 187)
        self.assertEqual(ops[43, 2], attempts)
        self.assertEqual(ops[33, 2], result["projection_tiles"])
        self.assertEqual(ops[43, 3], result["projection_tiles"])
        self.assertEqual((46, 4) in ops, w4)
        self.assertEqual(ops[16, 0] + ops[17, 0], device["dma_locks_checked"])
        self.assertEqual(ops[130, 0], device["flush_visibility_checked"])
        self.check_outputs(out, result, exact=True)
        if w4:
            self.corruption(out, result)

    def corruption(self, out, result):
        from qwen_bounded import Frames
        import struct
        import zlib

        checker = Frames(result, read(out / "layout.json"))
        with (out / "operations.jsonl").open("rb") as log:
            probe = json.loads(next(log))
            bad = bytearray.fromhex(probe["response_hex"])
            bad[40] ^= 1
            with self.assertRaisesRegex(ValueError, "frame CRC"):
                checker.frame(dict(probe, response_hex=bad.hex()))
            bad[-4:] = struct.pack("<I", zlib.crc32(bad[:-4]))
            with self.assertRaisesRegex(ValueError, "unexpected completion"):
                checker.frame(dict(probe, response_hex=bad.hex()))
            checker.frame(probe)
            for _ in range(3):
                checker.frame(json.loads(next(log)))
            begin = json.loads(next(log))
            checker.boundary(begin)
            with self.assertRaisesRegex(ValueError, "duplicate ticket"):
                checker.boundary(begin)
            first_read = json.loads(next(log))
            checker.frame(first_read)
            with self.assertRaisesRegex(ValueError, "unmatched DMA"):
                checker.transfer(16, [0x01000000, 0, 2, 1024])
            checker.frame(json.loads(next(log)))
            with self.assertRaisesRegex(ValueError, "unpublished operand"):
                checker.local(0x01000000 + 1024, 4)
            for row in checker.ddr.table:
                if row["name"] == "layer.0.bank.0.state":
                    with self.assertRaisesRegex(ValueError, "modified the live bank"):
                        checker.ddr.access(row["address"], 32, True, 0)
                    break
            else:
                self.fail("missing active state")
            with self.assertRaisesRegex(ValueError, "incomplete write"):
                checker.boundary(dict(begin, transaction="commit"))

    def assets(self):
        self.run_cli("--stack", ROOT, "--execution", "bounded", code=2)
        out = self.run_cli("--stack", ROOT)
        result = read(out / "result.json")
        self.assertEqual(result["elements"], 4_255_744)
        self.assertEqual(len(result["layers"]), 25)
        self.assertIsNone(result["sim_time_ns"])
        self.assertIsNone(result["isa_version"])
        self.assertEqual(result["max_projection_tile_bytes"], 65536)
        self.assertEqual(result["top1"], [220, 11, 440, 506, 1788, 14034, 13, 561])
        self.assertEqual(result["expected_top1"], result["top1"])
        self.assertLessEqual(result["max_error_over_limit"], 1)
        self.assertEqual(result["mismatches"], 0)
        self.check_outputs(out, result, exact=False)
        for index in (0, 3):
            source = ROOT / f"layer-{index}" / "manifest.json"
            reference = self.run_cli("--manifest", source)
            retry = self.run_cli("--manifest", source, "--inject", "2:commit")
            a, b = read(reference / "result.json"), read(retry / "result.json")
            self.assertEqual(a["actual_sha256"], b["actual_sha256"])
            self.assertTrue(b["rollback_verified"])
            self.assertGreater(b["projection_macs"], a["projection_macs"])

    def check_outputs(self, out, result, exact):
        previous = (out / "embedding.bin").read_bytes()
        fields = {"input": "input", "hidden_states": "hidden_states", "heads": "expected_heads",
                  "attention": "expected", "residual": "expected_residual",
                  "post_norm": "expected_post_norm", "product": "expected_product",
                  "output": "expected_output", "norm": "expected_norm", "logits": "expected_logits"}
        count = scales = 0
        for i in range(25):
            directory = "head" if i == 24 else f"layer-{i}"
            layer = out / directory
            file = layer / "actual.bin"
            report = read(layer / "result.json")
            src = read(ROOT / directory / "manifest.json")
            table = {row["name"]: row for row in src["tensors"]}
            image = ROOT / directory / src["image"]["file"]
            self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(), report["actual_sha256"])
            self.assertEqual(report["layer_index"], i)
            self.assertEqual(report["commits"], 8)
            if exact:
                self.assertEqual(report["activation_scales"], src["oracle"]["activation_scales"])
                scales += sum(len(v) for v in report["activation_scales"].values())
            actual = report["comparisons"]
            if i < 24:
                self.assertEqual(chunk(file, actual["input"]), previous)
                previous = chunk(file, actual["output"])
            for key, entry in actual.items():
                ref = table[fields[key]]
                self.assertEqual(entry["shape"], ref["shape"])
                if exact:
                    value, expected = chunk(file, entry), chunk(image, ref)
                    self.assertTrue(value == expected, f"layer {i} {key} binary32")
                    count += len(value) // 4
                    continue
                a, b = vector(chunk(file, entry)), vector(chunk(image, ref))
                count += len(a)
                error = max(abs(x-y) for x, y in zip(a, b, strict=True))
                self.assertEqual(error, entry["max_abs_error"])
                self.assertTrue(all(abs(x-y) <= 1e-4 + 1e-3 * abs(y)
                                    for x, y in zip(a, b, strict=True)))
        self.assertEqual(count, result["elements"])
        self.assertEqual(scales, 1496 if exact else 0)


if __name__ == "__main__":
    unittest.main()
