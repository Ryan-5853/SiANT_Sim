#!/usr/bin/env python3
"""Build bounded KV inputs and independently check full decoder readback.

Offline verifier for the six reviewed SmolLM2 greedy Full records. The worker
never receives this module, the index, the complete dump, or future selections.
Only a directory containing two truncated KV matrices and one JSON file crosses
into the worker. The index fixes both the source identity and every output bit.
"""
import argparse
import array
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import mmap
import os
from pathlib import Path
import struct
import sys
import tempfile

INDEX = "f210894145bbb3a6a5982886ea17a7b5a86b699f6481fd24512e2539ff8ff590"
NAMES = ("canonical-f32", "canonical-w8a8", "canonical-w4a8",
         "balanced-w8a8", "balanced-w4a8", "fitted-w4a8")
PROMPT = [504, 3575, 282, 4649, 314]
LIMIT, LAYERS, H, HV, D, VOCAB = 512, 30, 9, 3, 64, 49152
LANE = 4 * D
WIDE = H * LANE
BLOCK = 5 * WIDE + 2 * HV * LANE
LOGITS = 4 * VOCAB
ROW = LAYERS * BLOCK + LOGITS
MATRICES = ("keys.bin", "values.bin")
HEADER = b'{"steps":['


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return sha256(data).hexdigest()


def encode(doc):
    return (json.dumps(doc, allow_nan=False, indent=2, sort_keys=True) + "\n").encode("ascii")


def unique(items):
    result = {}
    for k, v in items:
        need(k not in result, f"duplicate key {k!r}")
        result[k] = v
    return result


def decode(raw):
    # JSON '-0' is legal and was actually written seven times by this exporter.
    return json.loads(raw, object_pairs_hook=unique,
                      parse_int=lambda t: -0.0 if t == "-0" else int(t))


def exact_file(path, n):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size == n,
         f"expected {n} regular bytes at {path}")
    with path.open("rb") as src:
        data = src.read(n + 1)
    need(len(data) == n, f"short or growing file {path}")
    return data


def index(path, name):
    need(path.is_file() and not path.is_symlink(), "bad index path")
    with path.open("rb") as f:
        raw = f.read(2 << 20)
    need(digest(raw) == INDEX, "not the reviewed full512.json")
    info = decode(raw)
    need(name in NAMES and set(info["cases"]) == set(NAMES)
         and info["schema"] == "siant-greedy-full512-v1"
         and info["hardware_verified"] is False and info["prompt_ids"] == PROMPT,
         "wrong reference scope")
    case = info["cases"][name]
    full = case["full"]
    need(full["positions"] == len(full["steps"]) == len(full["input_ids"]) == LIMIT
         and full["image_sha256"] == case["image_sha256"]
         and full["executed_numeric"] is True and full["reference_differing_binary32"] == 0
         and full["input_ids"] == PROMPT + full["generated_ids"][:-1]
         and full["generated_ids"] == [s["top1"] for s in full["steps"][4:]]
         and 0 not in full["generated_ids"], "invalid Full sequence")
    return full


def require_step(row, expected, i):
    need(type(row["position"]) is int and row["position"] == i == expected["position"]
         and type(row["input_id"]) is int and row["input_id"] == expected["input_id"]
         and row["past_after"] == i+1 and row["failed_batch"] is None
         and row["phase"] == expected["phase"] and len(row["layers"]) == LAYERS,
         f"invalid decoder step {i}")


def binary_row(row):
    """Use array conversions and alternating 64-element cache lanes in checkpoint order."""
    output = array.array("f")
    need(output.itemsize == 4, "host must support binary32")
    for i, layer in enumerate(row["layers"]):
        need(layer["layer"] == i, "wrong layer order")
        for key in ("q", "q_rope", "heads", "h", "x"):
            need(len(layer[key]) == H*D, f"{key} width")
        need(len(layer["k"]) == len(layer["v"]) == HV*D, "KV width")
        output.extend(layer["q"])
        output.extend(layer["q_rope"])
        for start in range(0, HV*D, D):
            for key in ("k", "v"):
                output.extend(layer[key][start:start+D])
        for key in ("heads", "h", "x"):
            output.extend(layer[key])
    need(len(row["logits"]) == VOCAB, "vocabulary width")
    output.extend(row["logits"])
    need(len(output)*4 == ROW, "checkpoint width")
    if sys.byteorder != "little":
        output.byteswap()
    return output.tobytes()


def materialize(src, full, target):
    """Validate all rows before publishing the file. Refuse to replace a prior result."""
    need(src.is_file() and not src.is_symlink() and not os.path.lexists(target), "input or output path")
    source_hash, reads, logits = sha256(), sha256(), sha256()
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)/"reference.bin"
        with src.open("rb") as inp, stage.open("xb") as dst:
            for i, known in enumerate(full["steps"]):
                line = inp.readline(3 << 20)
                source_hash.update(line)
                need(line.endswith(b"\n"), f"line length at {i}")
                if i == 0:
                    need(line.startswith(HEADER), "bad header")
                    line = line[len(HEADER):]
                if i < LIMIT-1:
                    need(line.endswith(b"},\n"), f"missing separator at {i}")
                    row = decode(line[:-2])
                else:
                    tail = decode(HEADER + line)
                    need(len(tail["steps"]) == 1 and tail["executed_numeric"] is True, "bad trailer")
                    row = tail["steps"][0]
                require_step(row, known, i)
                data = binary_row(row)
                need(digest(data) == known["sha256"] and digest(data[-LOGITS:]) == known["logits_sha256"],
                     f"source binary32 differs at position {i}")
                reads.update(data)
                logits.update(data[-LOGITS:])
                dst.write(data)
            need(not inp.read(1), "data after trailer")
        need(source_hash.hexdigest() == full["validation_sha256"], "source document hash")
        need(reads.hexdigest() == full["checkpoints_sha256"]
             and logits.hexdigest() == full["logits_sha256"]
             and stage.stat().st_size == ROW*LIMIT, "bad reference stream")
        os.link(stage, target)
    return reads.hexdigest()


@contextmanager
def reference(path, full):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size == ROW*LIMIT,
         "invalid reference size")
    with path.open("rb") as src, mmap.mmap(src.fileno(), 0, access=mmap.ACCESS_READ) as data:
        need(digest(data) == full["checkpoints_sha256"], "corrupt reference")
        yield data


def interval(past, steps=1):
    need(type(past) is int and type(steps) is int and past >= 0 and 1 <= steps <= 16
         and past+steps <= LIMIT, "bad decoder interval")


def kv_rows(raw, past, which):
    """Gather [layer, kv_head, history_position, channel] from DDR readbacks."""
    # A terminal digest is valid at row 512, but it cannot start another packet.
    need(type(past) is int and 0 <= past <= LIMIT, "bad history length")
    need(type(which) is int and which in (0, 1), "K or V expected")
    need(len(raw) >= past*ROW, "short history")
    data = bytearray()
    for layer in range(LAYERS):
        for head in range(HV):
            offset = layer*BLOCK + 2*WIDE + (2*head+which)*LANE
            for pos in range(past):
                s = pos*ROW + offset
                data.extend(raw[s:s+LANE])
    return bytes(data)


def packet(raw, name, full, past):
    interval(past)
    files = {n: kv_rows(raw, past, which) for which, n in enumerate(MATRICES)}
    hashes = {n: digest(v) for n, v in files.items()}
    files["metadata.json"] = encode(dict(schema="siant-kv-prefix-v1", name=name, past=past,
                                         input_id=full["input_ids"][past], image_sha256=full["image_sha256"],
                                         sha256=hashes))
    return files


def export(folder, files):
    folder.mkdir(mode=0o700)
    for n, data in files.items():
        with (folder/n).open("xb") as dst:
            dst.write(data)
    return check_packet(folder, files)


def check_packet(folder, expected):
    need(folder.is_dir() and not folder.is_symlink() and {x.name for x in folder.iterdir()} == set(expected),
         "prefix must contain only metadata, K and V")
    for n, data in expected.items():
        need(exact_file(folder/n, len(data)) == data, f"prefix mismatch in {n}")
    return digest(expected["metadata.json"])


def score(data):
    values = struct.unpack_from(f"<{VOCAB}f", data, len(data)-LOGITS)
    need(all(map(math.isfinite, values)), "non-finite logits")
    best = max(range(VOCAB), key=values.__getitem__)
    second = max((j for j in range(VOCAB) if j != best), key=values.__getitem__)
    return best, second


def coordinate(offset):
    """Map one bad checkpoint byte to the corresponding read operation."""
    layer, pos = divmod(offset, BLOCK)
    if layer >= LAYERS:
        return f"logits[{(offset-LAYERS*BLOCK)//4}]"
    slots = [("q", WIDE), ("q_rope", WIDE)]
    slots.extend((f"{name}{h}", LANE) for h in range(HV) for name in ("k", "v"))
    slots.extend((field, WIDE) for field in ("heads", "h", "x"))
    for key, size in slots:
        if pos < size:
            return f"layer {layer} {key}[{pos//4}]"
        pos -= size
    raise ValueError("coordinate outside checkpoint")


def check_rows(raw, full, past, steps, payload):
    interval(past, steps)
    need(len(payload) == steps*ROW, "truncated or trailing readback")
    result = []
    for j in range(steps):
        pos = past+j
        known = full["steps"][pos]
        current = payload[j*ROW:(j+1)*ROW]
        sample = raw[pos*ROW:(pos+1)*ROW]
        if current != sample:
            off = next(i for i, (a, b) in enumerate(zip(current, sample, strict=True)) if a != b)
            k = off-off%4
            raise ValueError(f"position {pos} {coordinate(k)} got {current[k:k+4].hex()}, "
                             f"expected {sample[k:k+4].hex()}")
        first, second = score(current)
        start = ROW-LOGITS
        row = dict(position=pos, phase="prefill" if pos < len(PROMPT) else "decode",
                   input_id=full["input_ids"][pos], top1=first, top2=second, bytes=ROW,
                   top1_f32le=current[start+4*first:start+4*first+4].hex(),
                   top2_f32le=current[start+4*second:start+4*second+4].hex(),
                   sha256=digest(current), logits_sha256=digest(current[-LOGITS:]))
        need(row == known, f"invalid step metadata {pos}")
        if pos >= len(PROMPT)-1 and pos < LIMIT-1:
            need(first != 0 and full["input_ids"][pos+1] == first, f"incorrect feedback {pos}")
        result.append(row)
    return result


def check_files(raw, name, full, past, count, seed, out):
    interval(past, count)
    seed_sha = check_packet(seed, packet(raw, name, full, past))
    data = exact_file(out/"checkpoints.bin", count*ROW)
    rows = check_rows(raw, full, past, count, data)
    end = past+count
    next_sha = None
    if end < LIMIT:
        next_sha = check_packet(out/"next", packet(raw, name, full, end))
    else:
        need(not os.path.lexists(out/"next"), "past the context limit")
    return dict(schema="siant-kv-readback-v1", name=name, past=past, count=count, index_sha256=INDEX,
                input_sha256=seed_sha, next_sha256=next_sha, checkpoints_sha256=digest(data), steps=rows,
                hardware_verified=False, deployable=False)


def main():
    arg = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    arg.add_argument("--index", type=Path, required=True, help="frozen full512.json")
    arg.add_argument("--case", choices=NAMES, required=True)
    arg.add_argument("--reference", required=True, type=Path, help="separate, private reference.bin")
    sub = arg.add_subparsers(dest="command", required=True)
    build = sub.add_parser("materialize")
    build.add_argument("--validation", required=True, type=Path)
    make = sub.add_parser("export")
    audit = sub.add_parser("check")
    for parser in (make, audit):
        parser.add_argument("--past", required=True, type=int)
        parser.add_argument("--input", type=Path, required=True)
    audit.add_argument("--steps", type=int, required=True)
    audit.add_argument("--output", type=Path, required=True, help="existing worker output")
    opts = arg.parse_args()
    full = index(opts.index, opts.case)
    if opts.command == "materialize":
        print(materialize(opts.validation, full, opts.reference))
        return
    interval(opts.past, getattr(opts, "steps", 1))
    with reference(opts.reference, full) as raw:
        if opts.command == "export":
            print(export(opts.input, packet(raw, opts.case, full, opts.past)))
        else:
            report = check_files(raw, opts.case, full, opts.past, opts.steps, opts.input, opts.output)
            print(encode(report).decode("ascii"), end="")


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, OverflowError, ValueError, TypeError, IndexError, struct.error) as exc:
        sys.exit(f"resume reference error: {exc}")
