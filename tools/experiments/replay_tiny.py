#!/usr/bin/env python3
"""Replay real single-node Tiny batches on the C and C++ host drivers, never a device."""
import argparse
import binascii
import hashlib
from dataclasses import dataclass, field
import itertools
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools"/"reference"))
from tiny import Decoder, compare, weights


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pack(op, *args, fmt=0, flags=0):
    return struct.pack("<BBBB7I", op, fmt, flags, 0, *args, *([0]*(7-len(args))))


def frame(endpoint, seq, records, epoch=1, kind=1):
    payload = struct.pack("<4sBBHII", b"SA\0\1", kind, endpoint, len(records), epoch, seq)
    payload += b"".join(records)
    return (payload+struct.pack("<I", binascii.crc32(payload))).hex()


def success(endpoint, seq, count, epoch=1):
    body = struct.pack("<HHI24x", 0, 65535, count)
    return frame(endpoint, seq, [body], epoch, 0x81)


def floats(values):
    return struct.pack(f"<{len(values)}f", *values)


@dataclass
class Tape:
    commands: list = field(default_factory=list)
    expected: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    batches: int = 0
    duplicates: int = 0
    observed: int = 0

    def add(self, line, expected, name):
        self.commands.append(line)
        self.expected.append(expected)
        self.labels.append(name)

    def reset(self, epoch=1):
        for e in (0, 128):
            self.add(frame(e, 0, [pack(2)], epoch), success(e, 0, 1, epoch), f"reset {e}")

    def observe(self, name, addr, values):
        raw = floats(values)
        self.add(f"R {addr} {len(raw)}", raw.hex(), name)
        self.observed += len(values)

    def check(self, driver):
        text = "\n".join(self.commands)+"\n"
        result = subprocess.run([Path(driver).resolve()], input=text, text=True, capture_output=True,
                                timeout=90, check=True)
        lines = result.stdout.splitlines()
        require(len(lines) == len(self.commands), f"wrong number of replies from {driver}")
        for no, (got, want) in enumerate(zip(lines, self.expected)):
            if got.lower() != want:
                # JSON round trips can turn -0 into 0. Only for the comparison
                # against JSON, permit opposite signs on zero-valued floats.
                if self.commands[no].startswith("R ") and len(got) == len(want):
                    fmt = f"<{len(want)//8}f"
                    if struct.unpack(fmt, bytes.fromhex(got)) == struct.unpack(fmt, bytes.fromhex(want)):
                        continue
                raise ValueError(f"{Path(driver).name} failed at {no} {self.labels[no]}\n"
                                 f"command {self.commands[no][:160]}\n"
                                 f"expected {want[:192]}\nreceived {got[:192]}")
        # Compare actual driver outputs byte-for-byte, including all zero signs.
        return hashlib.sha256(result.stdout.encode("ascii")).hexdigest()


def init(tape, tensors, dense):
    for key, obj in tensors.items():
        role = obj["role"]
        if role == "norm":
            payload = floats([1.0]*32)
        elif role == "rope":
            payload = floats([f(p*10000**(-j/4)) for p in range(16)
                              for j in range(4) for f in (math.cos, math.sin)])
        elif role in ("matrix", "scale"):
            mat = tensors[key.removesuffix(".scale")]
            limit = {"f32": 0, "i8": 127, "i4": 7}[mat["dtype"]]
            data = weights(dense, mat["ordinal"], *mat["shape"], limit)
            if role == "scale":
                payload = floats([s for _, s in data])
            elif not limit:
                payload = floats(list(itertools.chain.from_iterable(data)))
            elif limit == 127:
                payload = bytes(code & 255 for row, _ in data for code in row)
            else:
                payload = bytes((a & 15) | ((b & 15) << 4) for row, _ in data
                                for a, b in zip(row[::2], row[1::2], strict=True))
        else:
            require(obj["initial"] == "invalid", f"unknown DDR initializer {key}")
            continue
        require(len(payload) == obj["valid_bytes"], f"size mismatch for {key}")
        tape.add(f"W {obj['address']} {payload.hex()}", "ok", key)


def compare_writes(tape, tensors, step):
    pos = step["position"]
    tape.observe(f"{pos}/logits", tensors["logits"]["address"], step["logits"])
    for i, layer in enumerate(step["layers"]):
        for field in ("q", "q_rope", "heads", "h", "x"):
            name = f"model.layers.{i}.{field}"
            tape.observe(f"{pos}/{name}", tensors[name]["address"], layer[field])
        for cache, key in (("Kcache", "k"), ("Vcache", "v")):
            for head in (0, 1):
                offset = ((i*2+head)*16+pos)*8*4
                tape.observe(f"{pos}/{i}/{cache}/{head}", tensors[cache]["address"]+offset,
                             layer[key][head*8:(head+1)*8])


def from_run(folder):
    plan, result, validation = [json.loads((folder/(base+".json")).read_text(encoding="utf-8"))
                                for base in ("plan", "result", "validation")]
    name, precision = plan["model"]["id"], plan["model"]["precision"]
    require(result["mode"] == "full" and result["node_count"] == 1 and result["status"] == "OK",
            "need a successful single-node Full experiment")
    dense = name == "tiny-dense"
    ids = [2, 5, 7, 1, 9] if dense else [2, 5, 7, 7]
    steps = validation["steps"]
    independent = compare(steps, Decoder(name, precision).run(ids))
    require(independent["numeric_valid"], f"invalid simulator result {independent}")
    tape = Tape()
    tape.reset()
    tensors = {t["id"]: t for t in plan["allocations"] if t["space"] == "DDR"}
    init(tape, tensors, dense)
    last = {0: 0, 128: 0}
    recorded = {r["batch"]: r for r in result["batches"]}
    require(len(recorded) == len(result["batches"]) == len(plan["batches"]), "batch count")
    position = 0
    done = set()
    for batch in plan["batches"]:
        if position != batch["position"]:
            compare_writes(tape, tensors, steps[position])
            position += 1
        require(position == batch["position"] and set(batch["predecessors"]) <= done, "plan order")
        ident = batch["batch"]
        require(ident not in done, "duplicate batch ID")
        done.add(ident)
        rec = recorded[ident]
        ep, seq = rec["endpoint"], rec["seq"]
        require(ep == batch["endpoint"] and seq == last[ep]+1 and rec["epoch"] == 1, "sequence")
        last[ep] = seq
        body = [pack(r["op"], *r["args"], fmt=r["fmt"], flags=r["flags"]) for r in batch["records"]]
        request, answer = frame(ep, seq, body), success(ep, seq, len(body))
        require(request == rec["request_hex"] and answer == rec["response_hex"], f"wire {ident}")
        label = f"batch {ident} position {position} {batch['stage']}"
        tape.add(request, answer, label)
        tape.batches += 1
        if ident % 37 == 1:
            tape.add(request, answer, label+" retry")
            tape.duplicates += 1
    require(position+1 == len(steps), "missing positions")
    compare_writes(tape, tensors, steps[position])
    require(tape.observed == independent["elements"], "missing checkpoints")
    return tape


def run_fixture(simulator, root, kind, precision):
    cfg = json.loads((ROOT/"configs/experiments"/(kind+".json")).read_text())
    cfg.update(precision=precision, trace=False, hardware="portable.json")
    test = root/f"{kind}-{precision}.json"
    test.write_text(json.dumps(cfg), encoding="utf-8")
    hardware = json.loads((ROOT/"configs/hardware/lab-1.json").read_text())
    (root/"portable.json").write_text(json.dumps(hardware), encoding="utf-8")
    out = root/test.stem
    run = subprocess.run([simulator, "--experiment", test, "--output", out], timeout=120,
                         capture_output=True, text=True)
    require(run.returncode == 0, f"{kind}/{precision} failed: {run.stderr}")
    return from_run(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path, required=True)
    parser.add_argument("--driver", type=Path, action="append", required=True)
    parser.add_argument("--save", type=Path, help="new directory for run bundles and portable test cases")
    args = parser.parse_args()
    if args.save:
        args.save.mkdir()
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        root = args.save or Path(tmp)
        for model in ("tiny-zero", "tiny-dense"):
            for precision in ("f32", "w8a8", "w4a8"):
                t = run_fixture(args.simulator.resolve(), root, model, precision)
                signatures = {t.check(driver) for driver in args.driver}
                require(len(signatures) == 1, f"binary replay differs: {model}/{precision}")
                row = dict(model=model, precision=precision, logical_batches=t.batches,
                           observed_values=t.observed, retries=t.duplicates,
                           transcript_sha256=signatures.pop(),
                           backends=[x.name for x in args.driver], hardware=False)
                results.append(row)
                print(json.dumps(row), flush=True)
                if args.save:
                    # Only local protocol fixtures; no port, serial device or deployment data.
                    sample = args.save/f"{model}-{precision}.jsonl"
                    with sample.open("x", encoding="utf-8") as stream:
                        for c, e, label in zip(t.commands, t.expected, t.labels, strict=True):
                            stream.write(json.dumps(dict(command=c, expected=e, label=label))+"\n")
        if args.save:
            (args.save/"replay.json").write_text(json.dumps(results, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
