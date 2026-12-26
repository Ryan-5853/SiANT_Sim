"""Black-box Qwen attention tests. Only assets() needs external snapshots."""
import copy
import hashlib
import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(sys.argv[1]).resolve()
ASSETS = Path(sys.argv[2]).resolve()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Snapshot:
    """Two timesteps and one active grouped value, in shuffled file order."""

    def __init__(self, folder):
        self.manifest = folder / "input file.json"
        self.binary = folder / "attention.bin"
        self.spec = {
            "schema_version": "0.1", "model_id": "Qwen/Qwen3.5-0.8B",
            "revision": "2fc06364715b967f1860aea9cf38778875588b17",
            "layer_index": 3, "layer_type": "full_attention", "positions": 2,
            "byte_order": "little", "tensors": [], "oracle": {"source": "synthetic"},
        }
        cursor = 0
        self.offsets = {}
        for name, shape in [
            ("expected", [2, 1024]), ("self_attn.v_proj.weight", [512, 1024]),
            ("hidden_states", [2, 1024]), ("self_attn.k_norm.weight", [256]),
            ("self_attn.o_proj.weight", [1024, 2048]), ("self_attn.q_proj.weight", [4096, 1024]),
            ("expected_heads", [2, 2048]), ("self_attn.k_proj.weight", [512, 1024]),
            ("self_attn.q_norm.weight", [256]),
        ]:
            size = math.prod(shape) * 4
            self.offsets[name] = cursor
            self.spec["tensors"].insert(0, dict(name=name, shape=shape, offset=cursor,
                                                dtype="f32", bytes=size))
            cursor += size
        self.spec["image"] = dict(file="attention.bin", bytes=cursor)
        with self.binary.open("xb") as data:
            data.truncate(cursor)
        # q = k = gate = 0. Only KV head 1 component 4 is nonzero.
        # Causal probabilities are uniform, the sigmoid gate halves the mean.
        self.put("self_attn.v_proj.weight", 260 * 1024, 2)
        self.put("self_attn.o_proj.weight", 7 * 2048 + 1028, 2)
        for p in range(2):
            self.put("hidden_states", p * 1024, p + 1)
            for head in range(4, 8):
                self.put("expected_heads", 2048 * p + 256 * head + 4, 1 + 0.5 * p)
            self.put("expected", 1024 * p + 7, p + 2)
        self.save()

    def put(self, name, index, value):
        with self.binary.open("r+b") as data:
            data.seek(self.offsets[name] + index * 4)
            data.write(struct.pack("<f", value))

    def save(self):
        self.spec["image"]["sha256"] = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        self.manifest.write_text(json.dumps(self.spec), encoding="utf-8")


class Qwen(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="qwen test ", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.count = 0

    def run_cli(self, manifest, *flags, code=0):
        self.count += 1
        self.out = self.root / f"case {self.count}"
        proc = subprocess.run([CLI, "--manifest", manifest, "--output", self.out, *flags],
                              cwd=self.root, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        result = read(self.out / "result.json")
        self.assertEqual(result["status"], {0: "OK", 2: "CONFIG", 3: "NUMERIC", 4: "MISMATCH"}[code])
        self.assertIs(result["numeric_checked"], code in (0, 4))
        if code in (2, 3):
            self.assertFalse((self.out / "validation.json").exists())
            return
        self.assertIs(result["numeric_valid"], code == 0)
        self.assertIs(result["measured_hardware"], False)
        self.assertIsNone(result["isa_version"])
        self.assertIsNone(result["sim_time_ns"])
        self.assertEqual(result["atol"], 1e-4)
        self.assertEqual(result["rtol"], 1e-3)
        self.assertEqual(result["elements"], result["positions"] * 3072)
        self.assertEqual(result["commits"], result["positions"])
        self.assertEqual(result["aborted"], int("--inject" in flags))
        self.assertIs(result["rollback_verified"], True if "--inject" in flags else None)
        self.assertEqual(result["image_sha256"], read(manifest)["image"]["sha256"])
        self.assertEqual(read(self.out / "manifest.json")["fixture"], read(manifest))
        full = read(self.out / "validation.json")
        vectors = []
        for p, step in enumerate(full["steps"]):
            self.assertEqual(step["position"], p)
            heads, output = step.pop("heads"), step.pop("output")
            self.assertEqual((len(heads), len(output)), (2048, 1024))
            vectors.append((heads, output))
        self.assertEqual(len(vectors), result["positions"])
        self.assertEqual(full, result)
        self.assertEqual(result["mismatches"], sum(x["mismatches"] for x in result["steps"]))
        self.assertEqual(result["max_abs_error"], max(x["max_abs_error"] for x in result["steps"]))
        self.assertEqual(result["max_error_at"]["absolute_error"], result["max_abs_error"])
        if code == 0:
            self.assertEqual(result["mismatches"], 0)
            self.assertIsNone(result["first_mismatch"])
            self.assertLessEqual(result["max_error_over_limit"], 1)
        return result, vectors

    def synthetic(self):
        src = Snapshot(self.root)
        report, baseline = self.run_cli(src.manifest, "--inject", "0:commit")
        self.assertEqual(report["max_abs_error"], 0)
        self.assertEqual(report["kv_capacity_bytes"], 8192)
        self.assertEqual([row[1][7] for row in baseline], [2, 3])
        # A nonempty output cannot be overwritten, even with a valid fixture.
        proc = subprocess.run([CLI, "--manifest", src.manifest, "--output", self.out],
                              cwd=self.root, capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(report, read(self.out / "result.json"))
        # Corrupt the oracle, update the checksum and ensure the actual output
        # stays independent. The first error and the largest error differ.
        src.put("expected_heads", 2048 + 260, 1)
        src.put("expected", 1024 + 7, 42)
        src.save()
        bad, actual = self.run_cli(src.manifest, code=4)
        self.assertEqual(actual, baseline)
        self.assertEqual(bad["mismatches"], 2)
        first, worst = bad["first_mismatch"], bad["max_error_at"]
        self.assertEqual([first[k] for k in ("field", "position", "index", "head", "component",
                                             "actual", "expected")], ["heads", 1, 260, 1, 4, 0, 1])
        self.assertEqual([worst[k] for k in ("field", "position", "index", "head", "absolute_error")],
                         ["output", 1, 7, None, 39])
        self.assertEqual(bad["comparisons"]["heads"]["first_mismatch"], first)
        self.assertEqual(bad["comparisons"]["output"]["first_mismatch"], worst)
        src.put("hidden_states", 0, math.nan)
        src.save()
        self.run_cli(src.manifest, code=2)
        src.put("hidden_states", 0, 3e38)
        src.save()
        self.run_cli(src.manifest, code=3)

    def invalid(self):
        src = Snapshot(self.root)
        for flags in [("--inject", ""), ("--inject", "1:history"), ("--inject", "2:commit"),
                      ("--inject", "1:tile-1"), ("--tile-cols", "128")]:
            self.run_cli(src.manifest, *flags, code=2)
        for path, replacement in [
            (("positions",), True), (("positions",), 513), (("layer_index",), 24),
            (("layer_type",), "linear_attention"), (("byte_order",), "big"),
            (("revision",), "latest"), (("image", "file"), "../attention.bin"),
            (("image", "sha256"), "a" * 64), (("image", "bytes"), True),
            (("tensors", 0, "shape"), [256.0]), (("tensors", 0, "offset"), 0),
            (("tensors", 1, "offset"), False), (("tensors", 0, "dtype"), "f16"),
            (("tensors", 1, "name"), "self_attn.q_norm.weight"),
        ]:
            obj = copy.deepcopy(src.spec)
            parent = obj
            for key in path[:-1]:
                parent = parent[key]
            parent[path[-1]] = replacement
            src.manifest.write_text(json.dumps(obj), encoding="utf-8")
            self.run_cli(src.manifest, code=2)
        for malformed in ['{"positions":2,' + json.dumps(src.spec)[1:], "[1]", "{}", "{"]:
            src.manifest.write_text(malformed, encoding="utf-8")
            self.run_cli(src.manifest, code=2)
        src.save()
        with src.binary.open("r+b") as data:
            data.truncate(src.spec["image"]["bytes"] - 1)
        self.run_cli(src.manifest, code=2)

    def assets(self):
        linear = ASSETS / "layer-0" / "manifest.json"
        full = ASSETS / "layer-3" / "manifest.json"
        for path in (linear, full):
            tags = read(path)["oracle"]
            self.assertEqual(tags["transformers"], "5.4.0")
            self.assertEqual(tags["mode"], "cpu-eager-f32-prefix")
            self.assertEqual(tags["token_ids"], [32, 2526, 14034, 10263, 279, 7875, 12899, 13])
        reference, baseline = self.run_cli(linear)
        self.assertEqual(reference["elements"], 24576)
        self.assertEqual(reference["versions"], 2)
        self.assertEqual(reference["state_bank_bytes"], 1048576)
        self.assertEqual(reference["history_bank_bytes"], 73728)
        self.assertEqual(reference["tile_transfers"], 512)
        self.assertTrue(all(any(heads) and any(out) for heads, out in baseline))
        for cols, fault, extra_tiles, extra_bytes in [
            (128, None, 0, 0),
            (17, "1:tile-9", 9, 65536 + 17 * 128 * 4),
            (17, "4:history", 0, 0),
            (1, "6:commit", 2048, 1048576),
        ]:
            flags = ["--tile-cols", str(cols)]
            if fault:
                flags.extend(("--inject", fault))
            result, actual = self.run_cli(linear, *flags)
            self.assertEqual(actual, baseline)
            self.assertEqual(result["steps"], reference["steps"])
            self.assertEqual(result["tile_transfers"], 8 * 16 * math.ceil(128 / cols) + extra_tiles)
            self.assertEqual(result["state_tile_bytes"], cols * 128 * 4)
            for op in ("read", "write"):
                self.assertEqual(result[f"state_{op}_bytes"], 8 * 1048576 + extra_bytes)
                self.assertEqual(result[f"history_{op}_bytes"], (8 + bool(fault)) * 73728)
        reference, baseline = self.run_cli(full)
        self.assertEqual(reference["elements"], 24576)
        self.assertEqual(reference["kv_capacity_bytes"], 32768)
        self.assertEqual(reference["tile_transfers"], 0)
        self.assertTrue(all(any(heads) and any(out) for heads, out in baseline))
        retry, actual = self.run_cli(full, "--inject", "3:commit")
        self.assertEqual(retry["steps"], reference["steps"])
        self.assertEqual(actual, baseline)
        for flags in [("--tile-cols", "0"), ("--tile-cols", "129"),
                      ("--inject", "1:tile-0"), ("--inject", "7:tile-65")]:
            self.run_cli(linear, *flags, code=2)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[3:]])
