"""Compare a C interpreter tape with the regular simulation's independent archive."""
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path


BINDIR = Path(sys.argv.pop(1)).resolve()
CONFIGS = Path(sys.argv.pop(1)).resolve()
ASSETS = Path(sys.argv.pop(1)).resolve()
EXPORT = BINDIR / "siant-export-replay"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def little(values):
    return struct.pack(f"<{len(values)}f", *values)


def checkpoints(plan, validation):
    """Reconstruct addresses independently from the normal CLI's layout."""
    model = plan["model"]
    objects = {t["id"]: t["address"] for t in plan["allocations"] if t["space"] == "DDR"}
    for p, step in enumerate(validation["steps"]):
        for layer in step["layers"]:
            index = layer["layer"]
            base = f"model.layers.{index}."
            for name in ("q", "q_rope", "heads", "h", "x"):
                yield p, objects[base + name], little(layer[name])
            d = model["head_dim"]
            for h in range(model["kv_heads"]):
                row = (index * model["kv_heads"] + h) * model["context"] + p
                for name in ("k", "v"):
                    start = objects[name.upper() + "cache"] + 4 * d * row
                    yield p, start, little(layer[name][h*d:(h+1)*d])
        raw = little(step["logits"])
        for i in range(0, len(raw), 65536):
            yield p, objects["logits"] + i, raw[i:i+65536]


class Export(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="export 端点 ", dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "replay out"
        self.sim = self.root / "sim out"

    def invoke(self, *args, code=0):
        rc = subprocess.run([EXPORT, "--output", self.out, *args], cwd=self.root,
                            capture_output=True, text=True, timeout=800)
        self.assertEqual(rc.returncode, code, rc.stderr)
        self.assertNotIn("Traceback", rc.stderr)

    def verify(self, external):
        tag = "p6-smollm2-pipeline" if external else "tiny-dense"
        ex = read(CONFIGS / (tag + ".json"))
        ids = [504] if external else [2, 5, 7, 1, 9]
        ex.update(hardware=str((CONFIGS / ex["hardware"]).resolve()), trace=False, precision="w8a8",
                  prompt_ids=ids, forced_ids=[], max_new_tokens=0, schedule="pipeline", windows_per_node=2)
        args = ["--model", "smollm2" if external else tag, "--precision", ex["precision"],
                "--schedule", ex["schedule"], "--ids", ",".join(map(str, ids))]
        if external:
            ex["model"] = str(ASSETS / "w8a8" / "manifest.json")
            args.extend(("--manifest", ex["model"]))
        self.invoke(*args)
        self.invoke(*args, code=2)  # refusing a second write must leave the first export intact
        (self.root / "experiment.json").write_text(json.dumps(ex), encoding="utf-8")
        proc = subprocess.run([BINDIR / "siant-sim", "--experiment", "experiment.json",
                               "--output", self.sim], cwd=self.root, text=True,
                              capture_output=True, timeout=800)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = read(self.sim / "result.json")
        plan = read(self.sim / "plan.json")
        validation = read(self.sim / "validation.json")
        layout = read(self.out / "layout.json")
        meta = read(self.out / "metadata.json")
        tape = self.out / "replay.jsonl"
        self.assertEqual(meta["layout_sha256"], digest(self.out / "layout.json"))
        self.assertEqual(meta["replay_sha256"], digest(tape))
        self.assertEqual(meta["input_ids"], result["input_ids"])
        self.assertEqual(meta["positions"], len(ids))
        self.assertIs(meta["timed"], False)
        self.assertEqual(layout["nodes"], 4)
        expected_reads = {(p, addr): data for p, addr, data in checkpoints(plan, validation)}
        initial = {}
        objects = []
        for t in plan["allocations"]:
            if t["space"] == "DDR":
                objects.append(dict(offset=t["address"], bytes=t["valid_bytes"], writable=t["access"] == "rw"))
                if t["access"] == "r":
                    for i in range(0, t["valid_bytes"], 65536):
                        initial[t["address"] + i] = min(t["valid_bytes"] - i, 65536)
        self.assertEqual(layout["objects"], objects)
        for node in range(4):
            self.assertEqual(meta["locals"], [
                dict(id=t["id"], address=t["address"], bytes=t["valid_bytes"],
                     allocated_bytes=t["allocated_bytes"]) for t in plan["allocations"]
                if t["space"] != "DDR" and t["node"] == node])
        if external:
            ledger = (self.sim / "batches.jsonl").open(encoding="utf-8")
            self.addCleanup(ledger.close)
            frames = (json.loads(line)["tx"] for line in ledger)
            weights = (ASSETS / "w8a8" / "weights.bin").open("rb")
            self.addCleanup(weights.close)
            size = read(ASSETS / "w8a8" / "manifest.json")["image"]["bytes"]
        else:
            frames = iter(result["batches"])
        init = ((op, ep) for op in (3, 2) for ep in (0, 128, 1, 129, 2, 130, 3, 131))
        batches = w_bytes = r_bytes = 0
        with tape.open(encoding="utf-8") as lines:
            for lineno, raw in enumerate(lines, 1):
                line = json.loads(raw)
                command, expected = line["command"], line["expected"]
                if command.startswith("W "):
                    _, offset, hexdata = command.split()
                    addr, data = int(offset), bytes.fromhex(hexdata)
                    self.assertEqual(batches, 0)
                    self.assertEqual(initial.pop(addr), len(data))
                    self.assertEqual(expected, "ok")
                    if external and addr < size:
                        weights.seek(addr)
                        self.assertEqual(data, weights.read(len(data)))
                    w_bytes += len(data)
                elif command.startswith("R "):
                    _, offset, length = command.split()
                    p = int(line["label"].split()[0].split("=")[1])
                    data = bytes.fromhex(expected)
                    self.assertEqual(len(data), int(length))
                    self.assertEqual(expected_reads.pop((p, int(offset))), data)
                    r_bytes += len(data)
                elif lineno <= 16:
                    op, ep = next(init)
                    req, res = bytes.fromhex(command), bytes.fromhex(expected)
                    for frame in (req, res):
                        self.assertEqual(frame[5], ep)
                        self.assertEqual(zlib.crc32(frame[:-4]), int.from_bytes(frame[-4:], "little"))
                    self.assertEqual(req[16], op)
                    self.assertEqual(res[4], 0x81)
                else:
                    tx = next(frames)
                    self.assertEqual((command, expected), (tx["request_hex"], tx["response_hex"]))
                    batches += 1
        self.assertIsNone(next(init, None))
        self.assertIsNone(next(frames, None))
        self.assertFalse(initial)
        self.assertFalse(expected_reads)
        self.assertEqual((batches, lineno, w_bytes, r_bytes),
                         tuple(meta[k] for k in ("workload_batches", "commands",
                                                "seed_bytes", "checkpoint_bytes")))

    def tiny(self):
        self.verify(False)

    def assets(self):
        self.verify(True)

    def invalid(self):
        for ids in ("", "1,", "+1", "1,2,64", ",".join(["1"] * 17)):
            self.invoke("--model", "tiny-dense", "--precision", "w4a8", "--ids", ids, code=2)
        self.invoke("--model", "smollm2", "--precision", "w8a8", "--ids", "504", code=2)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
