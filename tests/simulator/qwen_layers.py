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
        self.assertEqual(read(folder / "result.json")["status"], "CONFIG" if code == 2 else "OK")
        return folder

    def synthetic(self):
        # Sparse two-position full attention layer. All learned tensors are
        # zero. A constant residual survives both residual additions and
        # the learned RMS scale is centered around 1, not around zero.
        shapes = {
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

    def assets(self):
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
        previous = (out / "embedding.bin").read_bytes()
        fields = {"input": "input", "hidden_states": "hidden_states", "heads": "expected_heads",
                  "attention": "expected", "residual": "expected_residual",
                  "post_norm": "expected_post_norm", "product": "expected_product",
                  "output": "expected_output", "norm": "expected_norm", "logits": "expected_logits"}
        count = 0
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
            actual = report["comparisons"]
            if i < 24:
                self.assertEqual(chunk(file, actual["input"]), previous)
                previous = chunk(file, actual["output"])
            for key, entry in actual.items():
                ref = table[fields[key]]
                self.assertEqual(entry["shape"], ref["shape"])
                a, b = vector(chunk(file, entry)), vector(chunk(image, ref))
                count += len(a)
                error = max(abs(x-y) for x, y in zip(a, b, strict=True))
                self.assertEqual(error, entry["max_abs_error"])
                self.assertTrue(all(abs(x-y) <= 1e-4 + 1e-3 * abs(y)
                                    for x, y in zip(a, b, strict=True)))
        self.assertEqual(count, result["elements"])
        for index in (0, 3):
            source = ROOT / f"layer-{index}" / "manifest.json"
            reference = self.run_cli("--manifest", source)
            retry = self.run_cli("--manifest", source, "--inject", "2:commit")
            a, b = read(reference / "result.json"), read(retry / "result.json")
            self.assertEqual(a["actual_sha256"], b["actual_sha256"])
            self.assertTrue(b["rollback_verified"])
            self.assertGreater(b["projection_macs"], a["projection_macs"])


if __name__ == "__main__":
    unittest.main()
