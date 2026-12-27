"""Independent wire and DDR checks for the bounded firmware continuation test."""
from collections import Counter
from hashlib import sha256
import struct
from zlib import crc32

ROUTES = tuple(ep for node in range(4) for ep in (node, 128+node))
ROW, ROWS, HEADS, BLOCK = 256, 512, 90, 128
CELL = struct.Struct("<4B7I")
ROPE_BYTES = 131072
OP_NAMES = {0x10: "LOAD", 0x11: "STORE", 0x14: "LOAD_ASYNC", 0x15: "STORE_ASYNC",
            0x2c: "ATT_STEP", 0x2d: "ATT_END", 0x80: "PREFETCH", 0x81: "RESERVE", 0x82: "FLUSH"}


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def packet(ep, epoch, seq, body, kind=1):
    raw = struct.pack("<2s4BHII", b"SA", 0, 1, kind, ep, len(body)//32, epoch, seq) + body
    return raw + struct.pack("<I", crc32(raw))


def restoration(past, stage, offsets, local):
    """Independently require each five-frame copy, including the last short block."""
    for key in ("K", "V"):
        for h in range(HEADS):
            node = h % 3
            a, b = node, node+4
            for start in range(0, past, BLOCK):
                n = ROW * min(BLOCK, past-start)
                g = ((key == "V")*30 + h//3)*((past+127)//128) + start//128 + 1
                dst = offsets[key+"cache"] + (h*ROWS+start)*ROW
                yield node+128, (0x80, a, g, stage, 0, n)
                yield node, (0x10, local[key], a, g, n)
                yield node+128, (0x81, b, g, n)
                yield node, (0x11, local[key], b, g, n)
                yield node+128, (0x82, b, g, dst, 0, n)
                stage += n


def check_copy(expected, endpoint, body):
    record = next(expected, None)
    require(record is not None and record[0] == endpoint, "wrong prefix route")
    code, *args = record[1]
    require(body == CELL.pack(code, 0, 0, 0, *args, *([0]*(7-len(args)))), "wrong prefix transaction")


class Step:
    """Track this position's KV and activation visibility independently of the peer."""
    def __init__(self, at, high, local, pos, token, precision, schedule):
        self.at, self.high, self.local, self.pos = at, high, local, pos
        self.stride = 576*(4 if precision == "f32" else 1)
        self.embedding = (token*self.stride, self.stride)
        self.schedule = schedule
        self.first = True
        self.rope = 0
        self.blocks = pos//BLOCK + 1
        self.steps, self.ends = [0]*4, [0]*4
        self.read = [0]*(2*HEADS)
        self.written = [False]*(2*HEADS)
        self.published = bytearray(high-at["input"])

    def shared(self, node, write, address, n):
        require(n > 0 and address+n <= self.high, "outside decoder DDR")
        if self.first:
            require(not write and (address, n) == self.embedding, "wrong embedding row")
            self.first = False
        if address < self.at["rope"]:
            require(not write and address+n <= self.at["rope"], "crossed image")
        elif address < self.at["Kcache"]:
            require(not write and n == ROW and address == self.at["rope"] + self.pos*ROW,
                    "wrong rotary position")
            self.rope += 1
        elif address < self.at["input"]:
            h, offset = divmod(address-self.at["Kcache"], ROWS*ROW)
            require(node == h%3 and n%ROW == offset%ROW == 0, "wrong cache owner or row alignment")
            if write:
                require(not self.written[h] and offset == self.pos*ROW and n == ROW,
                        "cache write outside unique current row")
                self.written[h] = True
            else:
                first = self.read[h]
                require(self.written[h] and first*ROW == offset and
                        n == ROW*min(BLOCK, self.pos+1-first), "missing, repeated or future KV block")
                self.read[h] += n//ROW
        else:
            # The C backend retains bytes between calls. A fresh publication
            # is mandatory before any activation may be reused by this step.
            i = address-self.at["input"]
            if write:
                self.published[i:i+n] = b"\1"*n
            else:
                require(self.published.find(b"\0", i, i+n) == -1, "stale scratch activation")

    def attention(self, node, body):
        steps = ends = 0
        for opcode, fmt, flags, reserved, *args in CELL.iter_unpack(body):
            if opcode == 0x2c:
                block, i = divmod(self.steps[node], 3)
                block %= self.blocks
                first = block == 0
                n = min(BLOCK, self.pos+1-BLOCK*block)
                require(node < 3 and (fmt, flags, reserved) == (1, 8*first, 0) and
                        args == [self.local["state"]+264*i, self.local["Q"]+ROW*i,
                                 self.local["K"], self.local["V"], n, 64, 0x3e000000],
                        "ATT_STEP grouping, state, width or alpha")
                self.steps[node] += 1
                steps += 1
            elif opcode == 0x2d:
                layer, i = divmod(self.ends[node], 3)
                require(node < 3 and (fmt, flags, reserved) == (1, 0, 0) and
                        self.steps[node] == (layer+1)*3*self.blocks and
                        args == [self.local["heads"]+ROW*i, self.local["state"]+264*i, 64, 0, 0, 0, 0],
                        "premature or misplaced ATT_END")
                self.ends[node] += 1
                ends += 1
        if steps or ends:
            kinds = body[::32]
            if self.schedule == "paired":
                require(kinds == b"\x10\x10"+b"\x2c"*3 + b"\x2d"*ends and ends in (0, 3),
                        "expected paired attention")
            else:
                require(kinds in (b"\x2c"*3, b"\x2d"*3), "expected pipeline attention")

    def validate(self):
        require(all(self.written) and set(self.read) == {self.pos+1}, "incomplete cache coverage")
        require(self.steps == [90*self.blocks]*3+[0] and self.ends == [90]*3+[0]
                and self.rope == (3 if self.schedule == "paired" else 90), "incomplete attention")


class Wire:
    def __init__(self, probe):
        self.probe = probe
        self.seq = dict.fromkeys(ROUTES, 0)
        self.generations = [0]*8
        self.requests = sha256()
        self.replies = sha256()
        self.phase()

    def phase(self):
        self.tx, self.rx = sha256(), sha256()
        self.counts = Counter(frames=0, request_bytes=0, reply_bytes=0, mcu_frames=0,
                              control_frames=0, dma_commits=0, dma_segments=0, load_bytes=0, store_bytes=0)
        self.endpoints = {ep: Counter() for ep in ROUTES}
        self.operations = Counter()

    def evidence(self):
        return dict(self.counts, by_endpoint={str(k): dict(v) for k, v in self.endpoints.items()},
                    operations=dict(self.operations), request_sha256=self.tx.hexdigest(),
                    replies_sha256=self.rx.hexdigest(), generations_after=list(self.generations))

    def startup(self):
        for epoch in (0, 1):
            for ep in ROUTES:
                self.send(packet(ep, epoch, 0, bytes([3-epoch])+bytes(31)), startup=True)
        return self.evidence()

    def send(self, raw, *, startup=False, restore=None, step=None):
        require(52 <= len(raw) <= 532 and len(raw) == 20 + 32*int.from_bytes(raw[6:8], "little"),
                "bad frame length")
        ep, count, epoch, seq = struct.unpack_from("<BHII", raw, 5)
        require(ep in ROUTES and (startup or (epoch == 1 and seq == self.seq[ep]+1)), "wrong route or sequence")
        node, body = ep & 127, raw[16:-4]
        self.seq[ep] = seq
        if restore is not None:
            check_copy(restore, ep, body)
        if not startup:
            if ep >= 128:
                require(count == 1 and body[0] in (128, 129, 130), "unexpected controller command")
                opcode, fmt, flags, reserved, w, g, lo, hi, n, a, b = CELL.unpack(body)
                require(not (fmt or flags or reserved or a or b or hi)
                        and w in (node, node+4), "wrong window owner or DDR offset")
                if opcode in (128, 129):
                    self.generations[w] += 1
                require(g == self.generations[w], "invalid window generation")
                if step and opcode != 129:
                    step.shared(node, opcode == 130, lo, n)
            else:
                require(all(op not in (1, 2, 3) for op in body[::32]), "control inside work")
                if step:
                    step.attention(node, body)
        actual = self.probe.frame(raw)
        a, b = ((8, 65536) if ep >= 128 else (262144, 98304)) if startup and not epoch else (0, 0)
        ack = struct.pack("<HH7I", 0, 65535, count, 0, 0, 0, 0, a, b)
        require(actual == packet(ep, epoch, seq, ack, 129), f"bad reply endpoint={ep} seq={seq}: {actual.hex()}")
        self.requests.update(raw)
        self.replies.update(actual)
        self.tx.update(raw)
        self.rx.update(actual)
        counts = self.endpoints[ep]
        counts.update(frames=1, instructions=count, request_bytes=len(raw), reply_bytes=len(actual))
        self.counts.update(frames=1, request_bytes=len(raw), reply_bytes=len(actual))
        self.counts["mcu_frames" if ep < 128 else "control_frames"] += 1
        for i in range(0, len(body), 32):
            op = body[i]
            self.operations[OP_NAMES.get(op, f"{op:02x}")] += 1
            if op in (16, 17, 20, 21):
                n = struct.unpack_from("<I", body, i+16)[0]
                for target in (counts, self.counts):
                    target["dma_commits"] += 1
                    target["dma_segments"] += (n+4095)//4096
                    target["load_bytes" if op in (16, 20) else "store_bytes"] += n
