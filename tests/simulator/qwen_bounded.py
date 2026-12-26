"""Independent v0.1 frame, DDR range and local lifetime audit for a bounded Qwen run."""
import bisect
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class Objects:
    def __init__(self, table, base, allocated):
        self.table = table
        self.starts = []
        self.valid = {}
        self.reads, self.writes = Counter(), Counter()
        cursor = base
        for obj in table:
            addr, n, name = obj["address"], obj["bytes"], obj["name"]
            require(addr == cursor and addr % 32 == 0 and n > 0, f"allocation boundary {name}")
            cursor += ((n + 31) // 32) * 32
            self.starts.append(addr)
            if obj["writable"]:
                self.valid[name] = bytearray([int(".bank.0." in name)]) * n
        require(cursor - base == allocated, "pool high water")

    def access(self, addr, n, write=False, position=None):
        i = bisect.bisect_right(self.starts, addr) - 1
        require(i >= 0 and n > 0, "access below pool")
        obj = self.table[i]
        name = obj["name"]
        start = addr - obj["address"]
        end = start + n
        require(0 <= start < end <= obj["bytes"], f"cross-object access {name}")
        if write:
            require(obj["writable"], f"write to immutable {name}")
            if position is not None:
                if ".bank." in name:
                    require(f".bank.{1 - position % 2}." in name, "modified the live bank")
                if name.endswith((".keys", ".values")):
                    require(n == 1024 and start % (obj["bytes"] // 2) == position * n,
                            "KV writes must be confined to the candidate row")
            self.valid[name][start:end] = b"\1" * n
            self.writes[name] += n
        else:
            if obj["writable"]:
                require(self.valid[name].find(b"\0", start, end) < 0, f"unpublished operand {name}")
            self.reads[name] += n

    def boundary(self, position, commit):
        for name, validity in self.valid.items():
            if ".bank." in name:
                if f".bank.{position % 2}." in name:
                    require(0 not in validity, f"lost active state {name}")
                    continue
            elif name.endswith((".keys", ".values")):
                for base in (0, len(validity) // 2):
                    at = base + position * 1024
                    require(validity.find(b"\0", base, at) < 0, "lost KV prefix")
                    if commit:
                        require(validity.find(b"\0", at, at + 1024) < 0, "partial KV row")
                    else:
                        validity[at:at + 1024] = bytes(1024)
                continue
            if commit:
                if ".bank." in name or name == "scratch.logits":
                    require(0 not in validity, f"incomplete write {name}")
            else:
                validity[:] = bytes(len(validity))


class Frames:
    def __init__(self, report, layout):
        self.result = report
        self.device = d = report["device"]
        self.ddr = Objects(layout["ddr"], 0, report["ddr_allocated_bytes"])
        self.axi = Objects(layout["axi"], 0x01000000, report["axi_reserved_bytes"])
        self.dtcm = Objects(layout["dtcm"], 0x02000000, report["dtcm_reserved_bytes"])
        self.limits = {0: (d["axi_bytes"], d["dtcm_bytes"]), 128: (2, d["window_bytes"])}
        self.seq, self.generations = {}, [0, 0]
        self.pending = None
        self.operations, self.extensions = Counter(), Counter()
        self.position = self.latest = self.aborts = self.frames = 0
        self.active = self.halted = False
        self.traffic_at_begin = self.discarded = 0
        self.ext_reads = self.ext_writes = 0

    def local(self, address, length, write=False):
        memory = self.axi if address >> 24 == 1 else self.dtcm
        memory.access(address, length, write)

    def boundary(self, event):
        require(self.pending is None and self.frames >= 4 and not self.halted and
                event["position"] == self.position < self.result["positions"], "position boundary")
        total = self.ddr.reads.total() + self.ddr.writes.total()
        ticket = event["ticket"]
        mode = event["transaction"]
        if mode == "begin":
            require(not self.active and ticket == self.latest + 1, "stale or duplicate ticket")
            self.traffic_at_begin = total
            self.latest = ticket
            self.active = True
            self.axi.boundary(self.position, False)
            self.dtcm.boundary(self.position, False)
        else:
            require(mode in ("discard", "commit") and self.active and ticket == self.latest,
                    "unmatched completion")
            self.active = False
            if mode == "discard":
                self.discarded += total - self.traffic_at_begin
        self.ddr.boundary(self.position, mode == "commit")
        self.position += int(mode == "commit")
        self.aborts += int(mode == "discard")

    def extension(self, event):
        require(self.active and not self.pending, "extension outside a transaction")
        label = event["extension"]
        cols = self.result["tile_cols"]
        signatures = {
            "causal_conv4_silu": [(1024, 2), (4096, 0), (3072, 0), (3072, 1)],
            "delta_coefficients": [(64, 0)] * 4 + [(128, 1)],
            "delta_unit": [(512, 2)] * 2,
            "delta_tile": [(512 * cols, 2), (4 * cols, 1), (512, 0), (512, 0),
                           (4 * cols, 0), (8, 0)],
            "sigmoid_gate": [(1024, 2), (1024, 0)],
        }
        signature = [(n, access) for _, n, access in event["operands"]]
        if label == "unit_offset":
            require(signature in ([(1024, 2)], [(4096, 2)]), "gain length")
        else:
            require(signatures.get(label) == signature, "extension signature")
        self.extensions[label] += 1
        slots = []
        for addr, size, access in event["operands"]:
            require(access in (0, 1, 2) and not (addr % 4 or size % 4), "typed operand")
            require(not any(addr < end and start < addr + size for start, end in slots),
                    "aliased extension arguments")
            slots.append((addr, addr + size))
            if access != 1:
                self.ext_reads += size
                self.local(addr, size)
            if access != 0:
                self.ext_writes += size
                self.local(addr, size, True)

    def transfer(self, op, a):
        if op in (128, 129):
            slot, generation = a[:2]
            length = a[4] if op == 128 else a[2]
            require(slot == op - 128 and self.pending is None and
                    generation == self.generations[slot] + 1 and
                    0 < length <= self.device["window_bytes"], "invalid window acquisition")
            self.generations[slot] += 1
            if op == 128:
                self.ddr.access(a[2] + (a[3] << 32), length)
            self.pending = (16 + slot, slot, generation, length)
        elif op in (16, 17):
            require(self.pending == (op, *a[1:4]), "unmatched DMA")
            require(a[0] >> 24 == 1 and a[0] % 32 == 0, "DMA outside aligned AXI")
            self.local(a[0], a[3], op == 16)
            self.pending = None if op == 16 else (130, *a[1:4])
        else:
            require(self.pending == (130, a[0], a[1], a[4]), "unmatched FLUSH")
            self.ddr.access(a[2] + (a[3] << 32), a[4], True, self.position)
            self.pending = None


    def compute(self, op, fmt, flags, a):
        require(not self.pending and (flags == 0 or (op == 33 and flags == 1)), "compute flags")
        formats = {18: (0,), 33: (1, 2), 42: (2,), 43: (2, 3), 46: (4,)}
        require(fmt in formats.get(op, (1,)), "unexpected compute type")
        y, x, w, r, c, stride, _ = a
        if op in (18, 37, 40):
            n = w * (1 if op == 18 else 4)
            self.local(x, n)
        elif op == 33:
            size = 4 if fmt == 1 else 1
            self.local(x, r * c * size)
            self.local(w, c * size)
            n = r * 4
            if flags:
                self.local(y, n)
        elif op in (35, 36):
            n = r * 4
            self.local(x, n)
            self.local(w, n)
        elif op in (38, 41):
            n = r * c * 4
            self.local(x, n)
            self.local(w, (c if op == 38 else stride) * 4)
        elif op == 39:
            require(r == c, "softmax without a full prefix")
            n = w * r * 4
            self.local(x, n)
        elif op == 42:
            n = r * c
            self.local(x, n * 4)
            self.local(w, r * 4, True)
        elif op == 43:
            n = r * c * 4
            self.local(x, r * c if fmt == 2 else n)
            self.local(w, (r if fmt == 2 else c) * 4)
            if fmt == 3:
                self.local(stride, r * 4)
        elif op == 46:
            n = w * r
            self.local(x, n // 2)
        else:
            raise ValueError(f"unexpected op {op}")
        self.local(y, n, True)

    def frame(self, event):
        q = bytes.fromhex(event["request_hex"])
        r = bytes.fromhex(event["response_hex"])
        require(len(q) == len(r) == 52 and q[:5] == b"SA\0\1\1" and r[:5] == b"SA\0\1\x81"
                and q[5:16] == r[5:16], "frame envelope")
        for raw in (q, r):
            require(zlib.crc32(raw[:48]) == int.from_bytes(raw[48:], "little"), "frame CRC")
        ep, count, epoch, seq = struct.unpack_from("<BHII", q, 5)
        require(count == 1 and ep in self.limits, "route or batch length")
        op, fmt, flags, reserved, *a = struct.unpack_from("<4B7I", q, 16)
        require(reserved == 0 and flags in (0, 1) and (not flags or op == 33), "reserved bits")
        limits = self.limits[ep] if op == 3 else (0, 0)
        require(struct.unpack_from("<HH7I", r, 16) == (0, 65535, 1, 0, 0, 0, 0, *limits),
                "unexpected completion")
        if self.frames < 4:
            reset = self.frames // 2
            require((ep, op, epoch, seq, fmt) == (128 * (self.frames % 2), 3 - reset, reset, 0, 0)
                    and not any(a) and not self.active, "probe or reset sequence")
            self.seq[ep] = 0
        else:
            require(epoch == 1 and seq == self.seq[ep] + 1, "stale epoch or sequence")
            self.seq[ep] = seq
            require((op >= 128) == (ep == 128), "record on wrong route")
            if op == 1:
                require(not self.active and not self.pending and not any(a) and fmt == 0
                        and self.position == self.result["positions"] and not self.halted, "HALT")
                self.halted = True
            else:
                require(self.active and not self.halted, "record outside a transaction")
                if op in (16, 17, 128, 129, 130):
                    require(fmt == 0 and not any(a[{16: 4, 17: 4, 128: 5, 129: 3, 130: 5}[op]:]),
                            "DMA operands")
                    self.transfer(op, a)
                else:
                    self.compute(op, fmt, flags, a)
        self.operations[(op, fmt)] += 1
        self.frames += 1

    def replay(self, path):
        sha = hashlib.sha256()
        with path.open("rb") as src:
            for i, raw in enumerate(src, 1):
                sha.update(raw)
                event = json.loads(raw)
                try:
                    if "transaction" in event:
                        self.boundary(event)
                    elif "extension" in event:
                        self.extension(event)
                    else:
                        self.frame(event)
                except ValueError as e:
                    raise ValueError(f"line {i}, position {self.position} - {e}") from e
        d = self.device
        require(sha.hexdigest() == d["operations_sha256"], "operations digest")
        require(self.halted and not self.active and self.pending is None, "unfinished transaction")
        require((self.latest, self.aborts, self.position) ==
                tuple(self.result[k] for k in ("attempts", "aborted", "commits")), "attempt totals")
        require(self.discarded == self.result["aborted_tensor_bytes"], "discarded transfers")
        require(self.frames == d["requests"] and self.operations ==
                {(x["op"], x["fmt"]): x["count"] for x in d["instructions"]}, "instruction totals")
        require(self.extensions == d["extensions"] and self.ext_reads == d["extension_read_bytes"]
                and self.ext_writes == d["extension_write_bytes"], "extension totals")
        for row in self.ddr.table:
            name = row["name"]
            require(self.ddr.reads[name] == row["read_bytes"] and
                    self.ddr.writes[name] == row["write_bytes"], f"traffic discrepancy {name}")


def audit(directory):
    report = read(directory / "result.json")
    d = report["device"]
    require(report["status"] == "OK" and report["execution"] == "bounded"
            and not d["frame_replayable"] and not d["v01_loadable"] and d["wire_version"] == "0.1"
            and report["isa_version"] is None and report["sim_time_ns"] is None, "scope")
    manifest = read(directory / "manifest.json")
    mode = manifest.get("projection", "tile")
    require(report.get("projection", "tile") == mode and mode in ("tile", "group"),
            "projection policy")
    if "projection_groups" in report:
        groups, peak = report["projection_groups"], report["max_projection_group_rows"]
        require(0 < groups <= report["projection_tiles"] and 0 < peak <= 6144, "projection groups")
        if mode == "tile":
            require(groups == report["projection_tiles"] and peak <= 128, "tile grouping")
    layout = (directory / "layout.json").read_bytes()
    require(hashlib.sha256(layout).hexdigest() == report["layout_sha256"], "layout digest")
    for kind in ("ddr", "axi", "dtcm"):
        suffix = "_allocated_bytes" if kind == "ddr" else "_reserved_bytes"
        require(report[kind + suffix] <= d[kind + "_bytes"], f"{kind} overcommitted")
    checks = Frames(report, json.loads(layout))
    require(d["requests"] == d["replies"] == sum(x["count"] for x in d["instructions"])
            and d["request_bytes"] == d["response_bytes"] == 52 * d["requests"], "wire totals")
    require(sum(x["read_bytes"] for x in checks.ddr.table) == report["ddr_read_bytes"]
            == d["load_bytes"] and sum(x["write_bytes"] for x in checks.ddr.table)
            == report["ddr_write_bytes"] == d["store_bytes"], "transfer totals")
    require(d["load_bytes"] + d["store_bytes"] == report["external_tensor_bytes"], "DDR traffic")
    if d["operations_file"] is not None:
        require(d["operations_file"] == "operations.jsonl", "log filename")
        checks.replay(directory / "operations.jsonl")
    return checks


if __name__ == "__main__":
    summary = audit(Path(sys.argv[1]))
    if summary.frames:
        print(f"OK, {summary.frames} independently decoded exchanges and {summary.latest} attempts")
    else:
        print("OK, allocation and transfer totals only, no frame log")
