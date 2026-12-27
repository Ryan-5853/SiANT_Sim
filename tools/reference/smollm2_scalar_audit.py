#!/usr/bin/env python3
"""Check F32 scalar functions with directed MPFR bounds. Do not change the model or gate."""
import argparse
from collections import Counter
import copy
import ctypes as c
from hashlib import sha256
import importlib.util
import math
from pathlib import Path
import platform
import random
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

from f32_reductions import FLAGS, digest

SOURCE = Path(__file__).with_name("f32_bounds.c")
INTEGER = SOURCE.with_name("f32_integer.c")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def bits(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


def from_bits(word):
    return struct.unpack("<f", struct.pack("<I", word))[0]


def build(directory):
    lib = directory/"bounds.so"
    subprocess.run(["gcc", *FLAGS, "-shared", "-fPIC", SOURCE, INTEGER, "-o", lib, "-lmpfr", "-lgmp"],
                   timeout=60, check=True)
    bound = c.CDLL(str(lib))
    bound.version.restype = c.c_char_p
    bound.scalar.argtypes = (c.c_float, c.c_int, c.POINTER(c.c_float))
    bound.table.argtypes = (c.c_uint32, c.c_uint32, c.c_int, c.POINTER(c.c_float))
    for pair in (bound.integer_pair, bound.exact_pair):
        pair.argtypes = (c.c_uint32, c.c_uint32, c.c_int, c.POINTER(c.c_uint32))
    bound.integer_rows.argtypes = (c.c_void_p, c.c_void_p, c.c_void_p, c.c_uint32,
                                   c.c_uint32, c.POINTER(c.c_uint64))
    return bound


def nearest(fn, *args):
    result = c.c_float()
    status = fn(*args, c.byref(result))
    if status == -1:
        raise ArithmeticError(f"rounding interval inconclusive at {args}")
    if status != 1:
        raise ValueError(f"bad argument {args}")
    return result.value


def boundaries(bound):
    # Signed zero, smallest positive subnormal, extremes and both sides of
    # the round-to-zero boundary. Check bit patterns, not approximate equality.
    for x, root, word in (
        (0., 0, 0x3f800000), (-0., 0, 0x3f800000), (-103., 0, 1), (-104., 0, 0),
        (from_bits(0xff7fffff), 0, 0), (0., 1, 0), (-0., 1, 0x80000000),
        (from_bits(1), 1, 0x1a3504f3), (from_bits(0x7f7fffff), 1, 0x5f7fffff)
    ):
        require(bits(nearest(bound.scalar, x, root)) == word, f"scalar boundary {x, root}")
    for fn, args in (
        (bound.scalar, (math.nan, 0)), (bound.scalar, (-math.inf, 0)),
        (bound.scalar, (1., 0)), (bound.scalar, (-1., 1)), (bound.scalar, (0., 2)),
        (bound.table, (512, 0, 0)), (bound.table, (0, 32, 0)), (bound.table, (0, 0, -1))
    ):
        before = c.c_float(123.)
        require(fn(*args, c.byref(before)) == 0 and before.value == 123., "invalid scalar accepted")


def rotation(bound):
    # Use the exact host table formula. The MPFR path independently bounds
    # the real angle and the real sin/cos, then rounds only the final value.
    checked = 0
    data = sha256()
    for p in range(512):
        for j in range(32):
            angle = p*math.pow(100000, -j/32)
            for sine, function in enumerate((math.cos, math.sin)):
                host = bits(function(angle))
                exact = bits(nearest(bound.table, p, j, sine))
                require(host == exact, f"RoPE table mismatch at {p, j, sine}")
                data.update(struct.pack("<I", host))
                checked += 1
    return dict(checked=checked, table_sha256=data.hexdigest())


def integer_controls(bound):
    """Test signed zeros, ties, exponent gaps, subnormals, overflow and nonfinites."""
    edges = (0, 1, 2, 3, 0x7ffffe, 0x7fffff, 0x800000, 0x800001, 0x00ffffff,
             0x32800000, 0x33000000, 0x33800000, 0x34000000, 0x3f000000, 0x3f7fffff,
             0x3f800000, 0x3f800001, 0x3fc00000, 0x40000000, 0x73000000, 0x7f7ffffe,
             0x7f7fffff, 0x7f800000, 0x7fa00000, 0x7fc12345)
    values = [w | sign for w in edges for sign in (0, 0x80000000)]
    rng = random.Random(0x5a17)
    counts = Counter()

    def check(a, b):
        for multiply in (0, 1):
            observed, reference = c.c_uint32(123), c.c_uint32(123)
            left = bound.integer_pair(a, b, multiply, c.byref(observed))
            right = bound.exact_pair(a, b, multiply, c.byref(reference))
            require(left == right and left in (0, 1) and observed.value == reference.value and
                    (left or observed.value == 123), f"binary32 discrepancy {a:x} {b:x} {multiply}")
            counts["finite" if left else "rejected"] += 1
    for a in values:
        for b in values:
            check(a, b)
    for _ in range(25000):
        check(rng.getrandbits(32), rng.getrandbits(32))

    def row(w, x, expected):
        words = c.c_uint32*len(w)
        observed = c.c_uint32(123)
        ok = bound.integer_rows(words(*w), words(*x), c.byref(observed), 1, len(w), (c.c_uint64*5)())
        require(ok == int(expected is not None) and observed.value == (123 if not ok else expected),
                "ordered row boundary")

    one, maximum = 0x3f800000, 0x7f7fffff
    row([0x80000000], [one], 0)  # initial +0 plus -0
    row([1, 1], [0x3f000000, 0x3f000000], 0)  # two ties round separately
    row([one | 0x80000000, 0x3f800400], [one, 0x3f7ff800], 0)  # rounded product
    row([maximum, maximum], [one, one], None)  # addition overflows
    row([maximum, maximum], [0x40000000, 0xc0000000], None)  # multiplication overflows first
    row([0x7fc12345], [one], None)
    row([one], [0x7f800000], None)
    return dict(precision_bits=320, row_controls=7, **counts)


class IntegerCheck:
    """Observe the control's actual rows. No recomputed value is fed to the model."""
    def __init__(self, bound):
        self.bound = bound
        self.calls = self.rows = self.terms = 0
        self.stats = (c.c_uint64*5)()
        self.outputs = sha256()

    def inspect(self, name, w, x, y):
        import numpy as np
        require(w.ndim == 2 and x.shape == (w.shape[1],) and y.shape == (w.shape[0],) and
                all(t.flags.c_contiguous and t.dtype == np.float32 for t in (w, x, y)), "bad row")
        exact = np.empty(w.shape[0], dtype=np.uint32)
        ok = self.bound.integer_rows(w.ctypes.data, x.ctypes.data, exact.ctypes.data, *w.shape, self.stats)
        require(ok == 1, f"nonfinite row in {name}")
        bad = np.flatnonzero(exact != y.view(np.uint32))
        if len(bad):
            raise ValueError(f"ordered projection differs at call {self.calls}, {name}, row {bad[0]}")
        self.outputs.update(exact)
        self.calls += 1
        self.rows += w.shape[0]
        self.terms += w.size

    def summary(self):
        require((self.calls, self.rows, self.terms) == (1477, 1432704, 941359104),
                "missing ordered projection")
        z, neg, sub, zsum, subsum = self.stats
        return dict(calls=self.calls, rows=self.rows, products=self.terms, additions=self.terms,
                    zero_products=z, negative_zero_products=neg, subnormal_products=sub,
                    zero_intermediate_sums=zsum, subnormal_intermediate_sums=subsum,
                    row_outputs_sha256=self.outputs.hexdigest(), bitwise_equal=True)


class Audit:
    """Wrap a private CPU sequence. The original module and HF graph remain untouched."""
    def __init__(self, bound, image, corrected):
        import smollm2_cpu as original
        source = importlib.util.spec_from_file_location("private_sequence", original.__file__)
        self.cpu = importlib.util.module_from_spec(source)
        source.loader.exec_module(self.cpu)
        self.bound = bound
        self.image = image
        self.integer = None if corrected else IntegerCheck(bound)
        self.embed = image.embed
        self.library_exp = self.cpu.expf
        self.cpu.expf = self.exponent
        self.corrected = corrected
        self.kind = None
        self.counts = Counter()
        self.deviations = []
        self.encoding = sha256()

    def linear(self, key, x, scales):
        result = self.image.linear(key, x, scales)
        if self.integer:
            self.integer.inspect(key, self.image.tensors[key], x, result)
        return result

    def check_calls(self):
        if self.kind:
            n = 1536 if self.kind == "silu" else 18*self.position
            require(self.index == n, f"unexpected {self.kind} invocation count")

    def norm(self, key, x):
        import numpy as np
        self.check_calls()
        f = np.float32
        v = self.cpu.cumulative(x*x)/f(x.size) + f(1e-5)
        require(bits(np.sqrt(v)) == bits(nearest(self.bound.scalar, float(v), 1)), "sqrt mismatch")
        self.counts["sqrt"] += 1
        self.kind = None
        if key != "model.norm.weight":
            self.layer = int(key.split(".")[2])
            self.kind = "attention" if "input_layernorm" in key else "silu"
            self.index = 0
        return self.image.norm(key, x)

    def exponent(self, x):
        value = float(x)
        original = self.library_exp(value)
        exact = nearest(self.bound.scalar, value, 0)
        a, b = bits(original), bits(exact)
        self.encoding.update(struct.pack("<fII", value, a, b))
        self.counts[self.kind] += 1
        if b < 0x00800000:
            self.counts["subnormal" if b else "zero"] += 1
        if a != b:
            point = dict(position=self.position, layer=self.layer, operation=self.kind,
                         argument=value, host=original, nearest=exact, ulp=abs(a-b))
            if self.kind == "silu":
                point.update(index=self.index)
            else:
                point.update(history=1+self.index//18, head=self.index % 9,
                             coefficient="u" if self.index % 18 < 9 else "v")
            self.deviations.append(point)
        self.index += 1
        return exact if self.corrected else original

    def run(self, ids):
        seq = self.cpu.Sequence(self)
        steps = []
        for position, token in enumerate(ids):
            self.position = position
            steps.append(seq.step(token))
        require(self.counts["sqrt"] == 427 and self.counts["silu"] == 322560 and
                self.counts["attention"] == 11340, "incomplete scalar coverage")
        return steps, dict(integer_check=self.integer.summary() if self.integer else None,
                           counts=self.counts, exponent_triples_sha256=self.encoding.hexdigest(),
                           differences=Counter(p["operation"] for p in self.deviations),
                           maximum_ulp=max((p["ulp"] for p in self.deviations), default=0),
                           deviations=self.deviations)


def without_hooks(framework, ids, observed):
    """Independent forward with no capture hooks. Hidden state 30 is after final norm."""
    import torch
    model = type(framework.model)(copy.deepcopy(framework.model.config)).eval().float()
    model.load_state_dict(framework.model.state_dict(), strict=True)
    require(model.config._attn_implementation == "eager", "unexpected attention implementation")
    with torch.inference_mode():
        output = model(torch.tensor([ids]), use_cache=False, return_dict=True, output_hidden_states=True)
    for p, step in enumerate(observed):
        require(output.logits[0, p].numpy().tobytes() == step["logits"].tobytes(), "logits hook")
        for index in range(29):
            require(output.hidden_states[index+1][0, p].numpy().tobytes() ==
                    step["layers"][index]["x"].tobytes(), f"residual hook {p, index}")
    return dict(logits_elements=len(ids)*49152, residual_elements=len(ids)*29*576,
                residual_layers=list(range(29)), bitwise_equal=True)


def audit(args, bound, report):
    import numpy as np
    import torch
    import transformers
    from smollm2_cpu import Image, Sequence
    from smollm2_quality import Framework, weight_check
    from smollm2_reductions import (ATOL, FIXED, IMAGE, NATIVE, ORDERED, POSITION, RTOL,
                                    compare, flatten, write)
    from smollm2_rounding import full_prefix64
    from siant_image import REVISION
    require(sys.byteorder == "little" and torch.__version__ == "2.8.0+cpu" and
            transformers.__version__ == "4.52.4" and np.__version__ == "1.26.4", "wrong environment")
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    image = Image(args.model)
    require(image.precision == "f32" and image.spec["image"]["sha256"] == IMAGE, "wrong image")
    graph = Framework(args.source)
    observed = list(graph.checkpoints(FIXED))
    native = flatten(observed)
    sequence = Sequence(image)
    control = flatten([sequence.step(t) for t in FIXED])
    require(sha256(native).hexdigest() == NATIVE and sha256(control).hexdigest() == ORDERED,
            "fixed prompt no longer matches the archived control")
    report.update(input_ids=FIXED, revision=REVISION, image_sha256=IMAGE,
                  weight_check=weight_check(graph, image), without_hooks=without_hooks(graph, FIXED, observed),
                  torch=torch.__version__, numpy=np.__version__, transformers=transformers.__version__,
                  native_sha256=NATIVE, ordered_sha256=ORDERED, atol=ATOL, rtol=RTOL,
                  frozen_allowance="atol + rtol * abs(ordered)", paths={})
    precise = flatten(full_prefix64(image, FIXED), np.float64)
    for corrected, label in ((False, "ordered"), (True, "nearest_exp")):
        steps, record = Audit(bound, image, corrected).run(FIXED)
        values = flatten(steps)
        if not corrected:
            require(values.tobytes() == control.tobytes(), "observer changed the control")
        changed = (values.view(np.uint32) != control.view(np.uint32)).reshape(-1, POSITION)
        report["paths"][label] = dict(
            **record, checkpoint_sha256=sha256(values).hexdigest(),
            changed_by_position=changed.sum(axis=1).tolist(),
            errors=compare(native.astype(float), control.astype(float), values.astype(float), precise))
    require(sha256(flatten(list(graph.checkpoints(FIXED)))).hexdigest() == NATIVE,
            "native eager changed")
    report["numeric_valid"] = report["paths"]["ordered"]["errors"]["outside"] == 0
    write(args.output, report)
    for label, row in report["paths"].items():
        print(label, dict(row["differences"]), row["errors"]["outside"], "outside")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--output", type=Path, help="new result JSON")
    parser.add_argument("--self-check", action="store_true", help="no weights or Python packages required")
    args = parser.parse_args()
    supplied = args.source, args.model, args.output
    if (args.self_check and any(supplied)) or (not args.self_check and not all(supplied)):
        parser.error("choose --self-check or supply --source, --model and --output")
    if args.output and args.output.exists():
        parser.error("refusing to replace an existing report")
    with TemporaryDirectory() as tmp:
        bound = build(Path(tmp))
        boundaries(bound)
        report = dict(schema_version=1, kind="smollm2-scalar-rounding", diagnostic_only=True,
                      measured_hardware=False, kernel_sha256=digest(SOURCE), libc=platform.libc_ver(),
                      integer_sha256=digest(INTEGER), integer_controls=integer_controls(bound),
                      mpfr=bound.version().decode("ascii"), precision_bits=160, rotation=rotation(bound))
        if args.self_check:
            print(report)
        else:
            audit(args, bound, report)


if __name__ == "__main__":
    main()
