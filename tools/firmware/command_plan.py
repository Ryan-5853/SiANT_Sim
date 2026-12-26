"""Bounded reference for the six command-profile opcodes. No board I/O."""
from hashlib import sha256
import re
import struct
import zlib

from config import Invalid, fields, parse_json
from ioc import read_file

OPS = {0: "NOP", 1: "HALT", 2: "RESET", 3: "REPORT", 18: "COPY", 19: "FILL"}
MAX_FILE, MAX_LINES, MAX_LINE, MAX_IO = 65536, 64, 2048, 2 << 20
U32 = (1 << 32) - 1


def need(test, code, field, why):
    if not test:
        raise Invalid(code, field, why)


def frame(node, epoch, seq, body, kind=1):
    header = struct.pack("<2s4BHII", b"SA", 0, 1, kind, node, len(body) // 32, epoch, seq)
    raw = header + body
    return raw + struct.pack("<I", zlib.crc32(raw))


def control(node, op, epoch=0):
    return frame(node, epoch, 0, bytes([op]) + bytes(31))


class Plan:
    def __init__(self, caps):
        self.node = caps["node_id"]
        self.pools = caps["pools"]
        self.data = {k: bytearray(p["bytes"]) for k, p in self.pools.items()}
        self.high = {k: 0 for k in self.data}
        self.valid = {}
        self.epoch = self.seq = self.state = self.executions = self.errors = 0
        self.total = self.largest = self.retries = self.resets = 0
        self.used = set()
        self.last = self.previous = None
        self.steps = []

    def span(self, at, size, field):
        for name, p in self.pools.items():
            offset = at - p["base"]
            if 0 <= offset and offset + size <= p["bytes"]:
                self.high[name] = max(self.high[name], offset + size)
                return name, slice(offset, offset + size)
        raise Invalid("RANGE", field, "区间越过本节点的逻辑池边界")

    def transfer(self, op, a, b, c, field):
        n = b if op == 19 else c
        need(n and (op != 19 or c < 256), "SHAPE", field, "长度或填充值无效")
        dst, out = self.span(a, n, field + ".dst")
        self.total += n if op == 19 else 2 * n
        need(self.total <= MAX_IO, "BUDGET", field, "命令计划累计本地读写超过 2 MiB")
        if op == 19:
            self.data[dst][out] = bytes([c]) * n
        else:
            src, block = self.span(b, n, field + ".src")
            need(abs(a - b) >= n and 0 not in self.valid[src][block],
                 "HAZARD", field, "COPY 区间重叠或源中有尚未写入的字节")
            self.data[dst][out] = self.data[src][block]
        self.valid[dst][out] = b"\x01" * n

    def request(self, data, field):
        need(52 <= len(data) <= 532 and data[:5] == b"SA\x00\x01\x01",
             "FRAME", field, "只接受 ISA 0.1 的完整请求")
        node, count, epoch, seq = struct.unpack_from("<BHII", data, 5)
        need(node == self.node, "ENDPOINT", field, "端点与目标节点不符，不能访问其他节点或控制口")
        need(1 <= count <= 16 and len(data) == 20 + 32 * count, "FRAME", field, "记录条数或长度错误")
        need(struct.unpack_from("<I", data, len(data) - 4)[0] == zlib.crc32(data[:-4]),
             "CRC", field, "请求 CRC 错误")
        if data == self.last:
            self.retries += 1
            need(self.retries <= 2, "RETRIES", field, "最多原样重发两次")
            return self.previous
        reset = count == 1 and data[16] == 2
        report = count == 1 and data[16] == 3
        probe = report and not epoch and not seq
        if reset:
            need(epoch > self.epoch and not seq, "SEQUENCE", field, "需要递增运行代和序号零")
            self.epoch, self.seq, self.state = epoch, 1, 1
            self.executions = self.errors = 0
            self.valid = {k: bytearray(len(v)) for k, v in self.data.items()}
            self.resets += 1
        elif not probe:
            need(self.epoch and epoch == self.epoch and seq == self.seq, "SEQUENCE", field,
                 "须先 RESET，后续帧必须同代且序号连续")
            need(report or self.state == 1, "STATE", field, "节点未处于 READY")
            self.seq += 1
        self.largest = max(self.largest, count)
        for j in range(count):
            key = f"{field}.records[{j}]"
            op, fmt, flags, reserved, a, b, c, *rest = struct.unpack_from("<4B7I", data, 16 + 32 * j)
            need(op in OPS, "PROFILE", key, f"命令镜像未提供操作码 0x{op:02x}")
            need(not (fmt or flags or reserved or any(rest)) and (op >= 18 or not (a or b or c)),
                 "FORMAT", key, "类型、标志或保留字不符合命令功能集")
            need((op not in (2, 3) or count == 1) and (op != 1 or j + 1 == count),
                 "STATE", key, "RESET 和 REPORT 须独立成帧，HALT 只能在末尾")
            self.used.add(OPS[op])
            if op >= 18:
                self.transfer(op, a, b, c, key)
            if op == 1:
                self.state = 3
        if not (reset or report):
            self.executions += count
        detail = (self.state, self.epoch, self.seq, self.pools["axi"]["bytes"],
                  self.pools["dtcm"]["bytes"]) if report else (0,) * 5
        body = struct.pack("<HH7I", 0, 65535, count, 0, *detail)
        reply = frame(node, epoch, seq, body, 129)
        if not probe:
            self.last, self.previous, self.retries = data, reply, 0
        return reply

    def snapshot(self):
        return {k: dict(first32=bytes(v[:32]).hex(), sha256=sha256(v).hexdigest())
                for k, v in self.data.items()}

    def add(self, request, label, field, expected=None, *, damage=False):
        if damage:
            # Deliberately broken CRC in the built-in acceptance test only.
            checksum = bytes(4) if any(request[-4:]) else b"\xff" * 4
            request = request[:-4] + checksum
            self.errors += 1
            reply = "-"
        else:
            reply = self.request(request, field).hex()
            need(expected is None or expected == reply, "EXPECTED", field, "计划的预期应答不符")
        self.steps.append(dict(label=label, command=request.hex(), response=reply,
                               executions=self.executions, link_errors=self.errors, pools=self.snapshot()))

    def finish(self):
        need(self.resets == 1 and self.epoch < U32, "HANDOFF", "plan",
             "审查限定一次新运行代，且须保留下一代用于清理交接")
        summary = dict(ops=sorted(self.used), max_batch=self.largest, local_io_bytes=self.total,
                       required_pool_bytes=self.high, input_frames=len(self.steps), epoch=self.epoch)
        self.add(control(self.node, 3), "final-report", "report")
        self.add(control(self.node, 2, self.epoch + 1), "handoff-reset", "handoff")
        self.add(control(self.node, 3), "handoff-report", "report")
        return dict(requirements=summary, steps=self.steps, pools=self.snapshot())


def acceptance(caps, vectors):
    plan = Plan(caps)
    plan.add(control(plan.node, 3), "cold-report", "report")
    for case in vectors["samples"]:
        plan.add(bytes.fromhex(case["request"]), case["op"], "vectors", case["response"])
    copy = bytes.fromhex(vectors["samples"][-1]["request"])
    plan.add(copy, "replay", "replay")
    plan.add(copy, "bad-crc", "crc", damage=True)
    plan.add(copy, "after-crc", "replay")
    result = plan.finish()
    need(all(p["first32"] == vectors["expected_copy_hex"] for p in result["pools"].values()),
         "VECTORS", "vectors", "自检拷贝内容与固定输入不符")
    return result


def workload(caps, path):
    raw = read_file(path, MAX_FILE)
    lines = raw.splitlines()
    need(1 <= len(lines) <= MAX_LINES, "SIZE", "plan", "一次仅审查 1 到 64 帧")
    plan = Plan(caps)
    for number, line in enumerate(lines, 1):
        key = f"plan.line[{number}]"
        need(len(line) <= MAX_LINE, "SIZE", key, "每行最多 2048 B")
        item = fields(parse_json(line, key, path), key, "label command expected")
        need(all(type(v) is str for v in item.values()), "TYPE", key, "各字段均须为字符串")
        label, cmd = item["label"], item["command"]
        need(label.isprintable() and 1 <= len(label) <= 96, "LABEL", key, "标签限 1..96 个可打印字符")
        need(not cmd.startswith(("W ", "R ")), "PROFILE", key, "命令镜像没有 DDR 或交换服务")
        need(re.fullmatch(r"(?:[0-9a-f]{2}){52,532}", cmd), "FRAME", key, "仅接受小写十六进制请求帧")
        plan.add(bytes.fromhex(cmd), label, key, item["expected"])
    return sha256(raw).hexdigest(), plan.finish()
