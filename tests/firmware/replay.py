"""Replay simulation export directories through the host build of the C firmware."""
import argparse
import ctypes as ct
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import time

U64 = (1 << 64) - 1
CHUNK = 65536
LINE = 2 * CHUNK + 4096
LIMITS = {"nodes": 32, "axi_bytes": 262144, "dtcm_bytes": 98304, "windows": 64,
          "window_bytes": CHUNK, "ddr_bytes": U64}


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def number(x, limit=U64, least=0):
    require(type(x) is int and least <= x <= limit, "integer out of bounds")
    return x


def unique(items):
    result = dict(items)
    require(len(result) == len(items), "duplicate JSON key")
    return result


def reject(_):
    raise ValueError("invalid JSON number")


def decode(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject, parse_float=reject)
    require(type(value) is dict, "expected a JSON object")
    return value


def read_config(path):
    with path.open("rb") as f:
        data = f.read((8 << 20) + 1)
    require(len(data) <= 8 << 20, "configuration exceeds 8 MiB")
    return decode(data), hashlib.sha256(data).hexdigest()


class Span(ct.Structure):
    _fields_ = [("address", ct.c_uint64), ("size", ct.c_uint64), ("writable", ct.c_uint32)]


def extents(items, local=False):
    require(type(items) is list and 0 < len(items) <= (4096 if local else 65536), "bad extent count")
    spans = []
    for obj in items:
        require(type(obj) is dict, "bad extent")
        size = number(obj.get("bytes"), least=1)
        if local:
            at = number(obj.get("address"), (1 << 32) - 1)
            alloc = number(obj.get("allocated_bytes"), 262144, size)
            require(at % 32 == 0 and alloc % 32 == 0, "unaligned local allocation")
            spans.append((at, size, False, alloc))
        else:
            require(set(obj) == {"offset", "bytes", "writable"} and type(obj["writable"]) is bool,
                    "bad DDR object")
            spans.append((number(obj["offset"]), size, obj["writable"], size))
    table = (Span * len(items))()
    last = 0
    for j, (at, size, writable, alloc) in enumerate(sorted(spans)):
        require(at >= last, "overlapping allocations")
        last = at + alloc
        table[j] = Span(at, size, writable)
    return table


def load_driver(path):
    lib = ct.CDLL(str(Path(path).resolve()))
    ptr, buf, u, wide, length, span = ct.c_void_p, ct.c_void_p, ct.c_uint32, ct.c_uint64, ct.c_size_t, ct.POINTER(Span)
    lib.replay_create.argtypes = [u, u, u, u, u, wide, span, length, span, length]
    lib.replay_create.restype = ptr
    lib.replay_destroy.argtypes = [ptr]
    lib.replay_destroy.restype = None
    lib.replay_validate.argtypes = [ptr, buf, length]
    lib.replay_ticket.argtypes = [ptr] + [u] * 9
    lib.replay_segment.argtypes = [ptr, u, u, u, u, buf, u]
    lib.replay_frame.argtypes = [ptr, buf, length, buf]
    lib.replay_seed.argtypes = lib.replay_observe.argtypes = [ptr, wide, buf, u]
    lib.replay_idle.argtypes = [ptr]
    lib.replay_stats.argtypes = [ptr, ct.POINTER(wide)]
    lib.replay_stats.restype = None
    return lib


class Cluster:
    def __init__(self, driver, layout, locals_):
        self.lib = driver
        require(layout.keys() == set(LIMITS) | {"objects"}, "unexpected layout keys")
        limits = [number(layout[k], n, 1) for k, n in LIMITS.items()]
        objects = extents(layout["objects"])
        local = extents(locals_, local=True)
        for item in locals_:
            pool = {1: layout["axi_bytes"], 2: layout["dtcm_bytes"]}.get(item["address"] >> 24, 0)
            require((item["address"] & 0xffffff) + item["allocated_bytes"] <= pool, "local outside pool")
        self.result = ct.create_string_buffer(CHUNK)
        self.handle = driver.replay_create(*limits, objects, len(objects), local, len(local))
        require(self.handle, "cluster initialization rejected")

    def close(self):
        self.lib.replay_destroy(self.handle)
        self.handle = None

    def seed(self, address, data):
        require(0 < len(data) <= CHUNK and
                self.lib.replay_seed(self.handle, number(address), data, len(data)), "seed rejected")

    def observe(self, address, size):
        number(size, CHUNK, 1)
        require(self.lib.replay_observe(self.handle, number(address), self.result, size), "checkpoint rejected")
        return self.result[:size]

    def frame(self, data):
        n = self.lib.replay_frame(self.handle, data, len(data), self.result)
        if n <= -100:
            raise ValueError(f"local allocation exceeded at instruction {-n - 100}")
        require(n != -2, "missing image bytes or epoch mismatch")
        require(n == 52, "invalid frame, drop or unknown endpoint")
        return self.result[:n]

    def stats(self):
        fields = ["prefetch_bytes", "flush_bytes", "load_bytes", "store_bytes", "dma_commits", "dma_segments"]
        values = (ct.c_uint64 * len(fields))()
        self.lib.replay_stats(self.handle, values)
        return dict(zip(fields, values))

    def idle(self):
        return bool(self.lib.replay_idle(self.handle))


def binary(text, size):
    require(0 < len(text) <= 2 * size and len(text) % 2 == 0, "invalid hex length")
    data = bytes.fromhex(text)
    require(data.hex() == text, "expected unbroken lowercase hexadecimal")
    return data


def compare(expected, actual, where):
    if expected == actual:
        return
    index = next((j for j, (a, b) in enumerate(zip(expected, actual)) if a != b), min(len(expected), len(actual)))
    where.update(byte=index, expected=expected[index:index + 1].hex(), actual=actual[index:index + 1].hex())
    if "address" in where:
        where["first_address"] = where["address"] + index
    else:
        status, slot, done, detail = struct.unpack_from("<HHII", actual, 16)
        where.update(code=status, instruction=slot, completed=done, detail=detail)
    raise ValueError("byte mismatch")


class Tape:
    def __init__(self, meta, layout, result, driver, cluster=Cluster):
        self.meta = meta
        self.result = result
        self.where = {}
        self.cluster = cluster(driver, layout, meta.get("locals"))
        self.routes = [ep for i in range(layout["nodes"]) for ep in (i, 128 + i)]
        self.startup = len(self.routes) * 2
        self.sequences = {ep: 0 for ep in self.routes}
        self.last_kind = ""
        self.checkpoints = hashlib.sha256()
        self.replies = hashlib.sha256()

    def record(self, data):
        r, item = self.result, decode(data)
        require(set(item) == {"command", "expected", "label"} and all(type(v) is str for v in item.values()),
                "bad replay item")
        cmd, expected = item["command"], item["expected"]
        require(0 < len(item["label"]) <= 512, "bad record label")
        self.where.update(label=item["label"])
        if cmd.startswith(("W ", "R ")):
            require(r["frames"] >= self.startup, "data before all probes and resets")
            op, address, payload = cmd.split(" ")
            require(re.fullmatch(r"(0|[1-9][0-9]{0,19})", address), "invalid address")
            at = number(int(address))
            self.where.update(address=at)
            if op == "W":
                require(expected == "ok" and r["frames"] == self.startup, "late seed or bad seed response")
                raw = binary(payload, CHUNK)
                self.cluster.seed(at, raw)
                r["seed_bytes"] += len(raw)
            else:
                require(re.fullmatch(r"[1-9][0-9]{0,4}", payload), "invalid checkpoint length")
                raw = binary(expected, CHUNK)
                require(len(raw) == int(payload) and r["workload_batches"], "invalid checkpoint")
                actual = self.cluster.observe(at, len(raw))
                compare(raw, actual, self.where)
                self.checkpoints.update(actual)
                r["checkpoint_bytes"] += len(raw)
                r["checkpoints"] += 1
                r["positions"] += self.last_kind != "R"
            self.last_kind = op
            return
        raw = binary(cmd, 532)
        require(len(raw) >= 52, "short frame")
        endpoint, count, epoch, seq = struct.unpack_from("<BHII", raw, 5)
        self.where.update(endpoint=endpoint, epoch=epoch, seq=seq)
        require(endpoint in self.sequences and 1 <= count <= 16, "invalid route or instruction count")
        if r["frames"] < self.startup:
            phase, index = divmod(r["frames"], len(self.routes))
            require((endpoint, epoch, seq, count, raw[16]) == (self.routes[index], phase, 0, 1, 3 - phase),
                    "expected all REPORTs followed by all RESETs")
        else:
            self.sequences[endpoint] += 1
            require(epoch == 1 and seq == self.sequences[endpoint] and raw[16] not in (2, 3),
                    "non-contiguous workload")
        actual = self.cluster.frame(raw)
        compare(binary(expected, 52), actual, self.where)
        require(actual[4] == 0x81 and struct.unpack_from("<HHI", actual, 16) == (0, 65535, count),
                "unsuccessful command in a capture")
        self.replies.update(actual)
        r["frames"] += 1
        r["workload_batches"] += r["frames"] > self.startup
        self.last_kind = "frame"

    def run(self, path, interval):
        r, digest = self.result, hashlib.sha256()
        next_report = time.monotonic() + interval
        with path.open("rb") as src:
            while data := src.readline(LINE + 1):
                self.where = {"line": r["commands"] + 1}
                require(len(data) <= LINE and data.endswith(b"\n"), "oversized or partial record")
                require(r["commands"] < self.meta["commands"], "extra record")
                digest.update(data)
                self.record(data)
                r["commands"] += 1
                if interval and time.monotonic() >= next_report:
                    print(json.dumps({"stage": "replay", "of": self.meta["commands"],
                                      "commands": r["commands"], "frames": r["frames"],
                                      "seed_bytes": r["seed_bytes"], "checkpoint_bytes": r["checkpoint_bytes"]}),
                          file=sys.stderr, flush=True)
                    next_report = time.monotonic() + interval
        self.where = {"line": r["commands"] + 1}
        r.update(replay_sha256=digest.hexdigest(), replies_sha256=self.replies.hexdigest(),
                 checkpoints_sha256=self.checkpoints.hexdigest(), workload_by_endpoint=self.sequences)
        for key in ("commands", "workload_batches", "seed_bytes", "checkpoint_bytes", "positions", "replay_sha256"):
            require(r[key] == self.meta[key], key + " mismatch")
        require(self.last_kind == "R" and self.cluster.idle(), "unfinished replay")
        r["ok"] = True


def replay(directory, driver, progress=1, *, cluster=Cluster):
    r = dict(ok=False, commands=0, frames=0, workload_batches=0, seed_bytes=0,
             checkpoints=0, checkpoint_bytes=0, positions=0, hardware_verified=False)
    tape = None
    try:
        meta, r["metadata_sha256"] = read_config(directory / "metadata.json")
        layout, r["layout_sha256"] = read_config(directory / "layout.json")
        require(r["layout_sha256"] == meta.get("layout_sha256"), "layout hash mismatch")
        require(meta.get("schema_version") == meta.get("isa_version") == "0.1" and
                meta.get("numeric") is True and meta.get("timed") is False, "unsupported export")
        for k in ("commands", "workload_batches", "seed_bytes", "checkpoint_bytes", "positions"):
            number(meta.get(k), 1 << 40, 1)
        require(type(meta.get("input_ids")) is list and len(meta["input_ids"]) == meta["positions"],
                "input count mismatch")
        require(type(meta.get("model_id")) is str and 0 < len(meta["model_id"]) <= 128 and
                meta.get("precision") in ("f32", "w8a8", "w4a8"), "unknown model or precision")
        for k, limit in LIMITS.items():
            number(layout.get(k), limit, 1)
        require(layout["ddr_bytes"] <= number(meta.get("ddr_capacity_bytes")) and
                layout["nodes"] * number(meta.get("windows_per_node"), 64, 1) <= layout["windows"],
                "invalid backing capacity")
        r.update(model_id=meta["model_id"], precision=meta["precision"], nodes=layout["nodes"],
                 ddr_bytes=layout["ddr_bytes"], windows=layout["windows"], objects=len(layout["objects"]))
        tape = Tape(meta, layout, r, driver, cluster)
        tape.run(directory / "replay.jsonl", progress)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        r.update(error=str(error)[:256], first=tape.where if tape else {})
    finally:
        if tape:
            r.update(tape.cluster.stats())
            tape.cluster.close()
    return r


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path, help="Trusted local build of libsiant-fw-replay.so")
    parser.add_argument("directory", type=Path, help="simulation export directory")
    parser.add_argument("--progress", type=int, default=1, help="seconds between progress reports, 0 disables")
    args = parser.parse_args()
    if args.progress < 0:
        parser.error("--progress must be non-negative")
    try:
        result = replay(args.directory, load_driver(args.driver), args.progress)
    except (OSError, AttributeError) as exc:
        result = dict(ok=False, error=str(exc))
    print(json.dumps(result, sort_keys=True))
    sys.exit(not result["ok"])
