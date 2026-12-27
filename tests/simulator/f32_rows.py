#!/usr/bin/env python3
"""C11 numerical controls, optional local Cortex-M7 fragments and fixed-prompt row witnesses."""
import argparse
from collections import Counter
import ctypes
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]/"tools/reference"))
from f32_reductions import FLAGS, METHODS, SOURCE, build, digest

CANARY = bytes.fromhex("5a5ac57f")
F32 = struct.Struct("<f")
ARM = ("-mcpu=cortex-m7", "-mthumb", "-mfpu=fpv5-d16", "-mfloat-abi=hard",
       "-fno-tree-loop-distribute-patterns", "-ffunction-sections", "-fstack-usage")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def f(value):
    return F32.unpack(F32.pack(value))[0]


def expected(method, weights, inputs):
    """Round each operation to binary32 via struct. Products in Python use binary64."""
    try:
        pairs = zip(weights, inputs, strict=True)
        if method == "binary64":
            total = 0.
            for w, x in pairs:
                total += w*x
            if abs(total) > f(3.4028234663852886e38):
                return None
        elif method == "lanes16":
            lanes = [0.]*16
            for i, (w, x) in enumerate(pairs):
                lanes[i % 16] = f(lanes[i % 16] + f(w*x))
            while len(lanes) > 1:
                half = len(lanes)//2
                lanes = [f(a+b) for a, b in zip(lanes[:half], lanes[half:], strict=True)]
            total = lanes[0]
        else:
            total = correction = 0.
            for w, x in pairs:
                v = f(w*x)
                both = f(total+v)
                if method == "neumaier":
                    high, low = (total, v) if abs(total) >= abs(v) else (v, total)
                    correction = f(correction + f(f(high-both)+low))
                total = both
            if method == "neumaier":
                total = f(total+correction)
        return F32.pack(total) if math.isfinite(total) else None
    except OverflowError:
        return None


def vectors():
    yield "cancel", [2**26, 1., -2**26], [1.]*3
    yield "product", [1.+2**-12, -1.], [1.-2**-12, 1.]
    yield "signed_zero", [-0., -0.], [1., 1.]
    yield "subnormal", [2**-149], [1.]
    yield "negative_underflow", [-2**-149], [.25]
    yield "inf_input", [1., math.inf], [1., 0.]
    yield "nan_input", [1., 2.], [1., math.nan]
    yield "overflow", [2**127], [2.]
    yield "range", [2**127, -2**127, .5], [2., 2., 1.]
    rng = random.Random(1729)
    for n in (1, 15, 16, 17, 576, 1536):
        w = [rng.uniform(-1, 1) for _ in range(n)]
        x = [rng.uniform(-10, 10) for _ in range(n)]
        yield f"width-{n}", w, x


def host(matrix, method, w, x, width):
    a, b = ctypes.create_string_buffer(w), ctypes.create_string_buffer(x)
    result = ctypes.create_string_buffer(CANARY, 4)
    status = matrix(a, b, result, 1, width, METHODS.index(method))
    check(status in (0, 1) and (status or result.raw == CANARY), "invalid host write on failure")
    return result.raw if status else None


def boundaries(matrix):
    one = ctypes.c_float(1.)
    data = ctypes.byref(one)
    for invalid in ((None, data, data, 1, 1, 0), (data, None, data, 1, 1, 0),
                    (data, data, None, 1, 1, 0), (data, data, data, 0, 1, 0),
                    (data, data, data, 49153, 1, 0), (data, data, data, 1, 1, 4)):
        check(matrix(*invalid) == 0, "accepted invalid matrix")
    for method in range(len(METHODS)):
        count = 49152
        w = (ctypes.c_float*count)()
        w[count-1] = -3.5
        out = (ctypes.c_float*count)()
        check(matrix(w, data, out, count, 1, method) == 1 and out[count-1] == -3.5,
              "matrix last row lost")
        w[count-1] = math.nan
        check(matrix(w, data, out, count, 1, method) == 0, "matrix last fault lost")


def assemble(directory):
    obj, elf, binary = (directory/("rows."+suffix) for suffix in ("o", "elf", "bin"))

    def tool(name, *args):
        return subprocess.check_output(["arm-none-eabi-"+name, *args], timeout=30, text=True)

    tool("gcc", *FLAGS, *ARM, "-c", SOURCE, "-o", obj)
    check(not tool("nm", "-u", obj).strip(), "unexpected ARM runtime dependency")
    tool("ld", "-Ttext=0x08000000", "-e", "row_ordered", "-o", elf, obj)
    tool("objcopy", "-O", "binary", "-j", ".text", elf, binary)
    symbols = {name: int(addr, 16) for addr, kind, name in
               (line.split() for line in tool("nm", elf).splitlines() if " T row_" in line)}
    code = tool("objdump", "-d", elf)
    check(not re.search(r"\bvf(n?m[as])\.", code), "fused multiply-add")
    check("vmul.f32" in code and ".f64" in code, "expected hardware FP32 and FP64")
    stack = {}
    for row in obj.with_suffix(".su").read_text().splitlines():
        where, amount, kind = row.split("\t")
        name = where.rsplit(":", 1)[-1]
        if name in symbols:
            check(kind == "static" and 0 <= int(amount) <= 4096, "unexpected row stack budget")
            stack[name] = int(amount)
    details = {}
    for method in METHODS:
        name = "row_"+method
        body = code.split("<"+name+">:", 1)[1].split("\n\n", 1)[0]
        details[method] = dict(stack_bytes=stack[name], lowest_write_bytes=0, calls=0,
                               instructions=[line.strip() for line in body.splitlines()
                                             if re.search(r"\b(?:v?push|v?pop|sp)\b", line)])
    info = dict(compiler=tool("gcc", "--version").splitlines()[0], flags=FLAGS+ARM,
                text_sha256=digest(binary), rows=details)
    return binary.read_bytes(), symbols, info


class Cortex:
    """Map only the row buffers, output page, stack and executable flash. No MMIO."""
    def __init__(self, directory, wheel):
        sys.path.insert(0, str(HERE.parent/"firmware"))
        from test_boot import extract
        extract(wheel, directory)
        sys.path.insert(0, str(directory))
        sys.path.insert(0, str(HERE.parent/"firmware/m7"))
        from boot_model import check_double, make_m7, FLASH, AXI, DTCM, END
        from unicorn import UC_HOOK_MEM_WRITE, UC_PROT_READ, UC_PROT_WRITE
        import unicorn.arm_const as regs
        check_double()
        binary, self.symbols, self.info = assemble(directory)
        self.m = make_m7()
        self.m.mem_write(FLASH, binary)
        self.end, self.regs = END, regs
        self.w_end, self.x_end = AXI+8192, DTCM+8192
        self.output, self.sp = DTCM+16384, DTCM+96*1024
        self.m.mem_map(AXI, 8192, UC_PROT_READ)
        self.m.mem_map(DTCM, 8192, UC_PROT_READ)
        self.m.mem_map(self.output, 4096, UC_PROT_READ | UC_PROT_WRITE)
        self.m.mem_map(self.sp-4096, 4096, UC_PROT_READ | UC_PROT_WRITE)
        self.m.hook_add(UC_HOOK_MEM_WRITE, self.observe)

    def observe(self, cpu, access, address, size, value, context):
        if address == self.output and size == 4:
            self.publications += 1
        else:
            check(self.sp-self.frame <= address and address+size <= self.sp, "outside row frame")
            self.lowest = min(address, self.lowest)

    def call(self, method, w, x, width):
        r, m = self.regs, self.m
        frame = self.info["rows"][method]
        self.frame, self.lowest, self.publications = frame["stack_bytes"], self.sp, 0
        m.mem_write(self.w_end-len(w), w)
        m.mem_write(self.x_end-len(x), x)
        m.mem_write(self.output, CANARY)
        for reg, value in ((r.UC_ARM_REG_R0, self.w_end-len(w)), (r.UC_ARM_REG_R1, self.x_end-len(x)),
                           (r.UC_ARM_REG_R2, self.output), (r.UC_ARM_REG_R3, width),
                           (r.UC_ARM_REG_SP, self.sp), (r.UC_ARM_REG_LR, self.end | 1),
                           (r.UC_ARM_REG_FPSCR, 0)):
            m.reg_write(reg, value)
        m.emu_start(self.symbols["row_"+method] | 1, self.end, timeout=2_000_000, count=150000)
        check(m.reg_read(r.UC_ARM_REG_PC) == self.end and m.reg_read(r.UC_ARM_REG_SP) == self.sp,
              "row did not return cleanly")
        status = m.reg_read(r.UC_ARM_REG_R0)
        result = bytes(m.mem_read(self.output, 4))
        check(status in (0, 1) and self.publications == status and (status or result == CANARY),
              "invalid ARM publication")
        frame["calls"] += 1
        frame["lowest_write_bytes"] = max(frame["lowest_write_bytes"], self.sp-self.lowest)
        return result if status else None


def witnesses(path):
    report = json.loads((path/"report.json").read_bytes())
    file = path/"rows.json"
    check(digest(file) == report["rows_sha256"], "row evidence digest")
    evidence = json.loads(file.read_bytes())
    check(evidence["kernel_sha256"] == digest(SOURCE) == report["kernel_sha256"] and
          evidence["image_sha256"] == report["image_sha256"], "mismatched kernel or model")
    seen = set()
    for row in evidence["rows"]:
        key = row["method"], row["position"], row["key"], row["index"]
        check(key not in seen, "duplicate row")
        seen.add(key)
        w, x = bytes.fromhex(row["weight"]), bytes.fromhex(row["input"])
        check(4*row["width"] == len(w) == len(x) and row["width"] in (576, 1536), "row shape")
        yield str(key), key[0], w, x, row["width"], bytes.fromhex(row["output"])
    check(len(seen) == 16 and Counter(key[0] for key in seen) == dict.fromkeys(METHODS, 4),
          "incomplete row set")


def cases():
    for name, ws, xs in vectors():
        def pack(values):
            return struct.pack(f"<{len(values)}f", *values)
        w, x = pack(ws), pack(xs)
        for method in METHODS:
            yield name, method, w, x, len(ws), None
    for n in (0, 1537):
        for method in METHODS:
            yield f"invalid-{n}", method, F32.pack(1.), F32.pack(1.), n, None


def run(args, directory):
    matrix = build(directory)
    boundaries(matrix)
    arm = Cortex(directory, args.wheel) if args.wheel else None
    count = Counter()
    outputs = sha256()

    def verify(name, method, w, x, n, witness):
        target = None
        if 1 <= n <= 1536:
            target = expected(method, struct.unpack(f"<{n}f", w), struct.unpack(f"<{n}f", x))
        if witness is not None:
            check(target == witness, f"{name} model differs from independent row")
        check(host(matrix, method, w, x, n) == target, f"{name} {method} C row")
        if arm:
            check(arm.call(method, w, x, n) == target, f"{name} {method} ARM row")
        outputs.update(target if target is not None else CANARY)
        count["witness" if witness is not None else "synthetic"] += 1
        count["accepted" if target is not None else "rejected"] += 1

    for row in cases():
        verify(*row)
    if args.report:
        for row in witnesses(args.report):
            verify(*row)
    record = dict(kind="f32-row-fragments", diagnostic_only=True, measured_hardware=False,
                  kernel_sha256=digest(SOURCE), cases=dict(count), output_sha256=outputs.hexdigest(),
                  report_sha256=digest(args.report/"report.json") if args.report else None,
                  cortex_m7=arm.info if arm else None)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(record, stream, allow_nan=False, indent=2)
            stream.write("\n")
    print(json.dumps(record, separators=(",", ":")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, help="local pinned Unicorn wheel")
    parser.add_argument("--report", type=Path, help="new smollm2_reductions output directory")
    parser.add_argument("--output", type=Path, help="new result JSON")
    with TemporaryDirectory() as temporary:
        run(parser.parse_args(), Path(temporary))
