"""Independent, asset-free checks for a trusted local ordered_ops.c diagnostic.

Compile the supplied C source, then compare little-endian binary32 words. No
model code is imported. RoPE below prepares inputs at the C boundary, not a
test of Transformers' hooks. The attention cache ABI is [position,KV,64].
"""
import argparse
import ctypes as ct
from decimal import Decimal, localcontext
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
import math
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest


F, N = ct.c_float, ct.c_size_t
P = ct.POINTER(F)
MAX, SMALL = float.fromhex("0x1.fffffep127"), 2.0**-149
NAN, INF = float("nan"), float("inf")


def rounded(q, negative_zero=False):
    """Round a finite rational once to binary32, with ties to even."""
    if not q:
        return -0.0 if negative_zero else 0.0
    a = abs(q)
    exponent = a.numerator.bit_length() - a.denominator.bit_length()
    if a < Fraction(2) ** exponent:
        exponent -= 1
    shift = max(-149, exponent - 23)
    bits = round(a / (Fraction(2) ** shift))
    return math.ldexp(-float(bits) if q < 0 else float(bits), shift)


def f32(x):
    return rounded(Fraction(x), math.copysign(1, x) < 0)


def add(x, y):
    return rounded(Fraction(x) + Fraction(y), math.copysign(1, x) + math.copysign(1, y) < 0)


def mul(x, y):
    return rounded(Fraction(x) * Fraction(y), math.copysign(1, x) != math.copysign(1, y))


def div(x, y):
    return rounded(Fraction(x) / Fraction(y), math.copysign(1, x) != math.copysign(1, y))


@lru_cache(None)
def transcendental(x, sqrt=False):
    # These fixtures are selected away from ambiguous last-bit cases for libm.
    def evaluate(digits):
        with localcontext() as context:
            context.prec = digits
            t = Decimal.from_float(x)
            return rounded(Fraction(t.sqrt() if sqrt else t.exp()))

    lo = evaluate(60)
    if lo != evaluate(100):
        raise ArithmeticError("ambiguous transcendental rounding")
    return lo


def dot(x, w):
    total = 0.0
    for a, b in zip(x, w, strict=True):
        total = add(total, mul(a, b))
    return total


def rotary(row, pos):
    # SmolLM2 uses two half vectors, with the same pair of constants for Q/K.
    out = [0.0]*64
    for j in range(32):
        angle = pos * math.pow(100000, -2*j/64)
        c, s = f32(math.cos(angle)), f32(math.sin(angle))
        u, v = row[j], row[j+32]
        out[j] = add(mul(u, c), -mul(v, s))
        out[j+32] = add(mul(u, s), mul(v, c))
    return out


def online(q, keys, values):
    scores = [mul(dot(q, k), 0.125) for k in keys]
    peak, den, state = scores[0], 1.0, values[0][:]
    for score, v in zip(scores[1:], values[1:], strict=True):
        top = max(peak, score)
        u, w = (transcendental(add(x, -top)) for x in (peak, score))
        state = [add(mul(u, a), mul(w, b)) for a, b in zip(state, v, strict=True)]
        peak, den = top, add(mul(u, den), w)
    return [div(v, den) for v in state]


def flat(rows):
    return [x for row in rows for x in row]


def words(xs):
    return struct.pack("<" + str(len(xs)) + "f", *xs)


# Change the caller's rounding only while entirely inside C. Even the small
# input buffers are valid for a successful operation. Restore before returning.
ROUND_TEST = r"""
#include <fenv.h>
#include "ops.c"
int rounding_ok(void);
int linear_f32(size_t,size_t,size_t,const float*,const float*,float*);
int rms_f32(size_t,size_t,float,const float*,const float*,float*);
int silu_f32(size_t,const float*,float*);
int heads_f32(size_t,size_t,const float*,const float*,const float*,float*);
int probe_upward(void) {
    float x[576]={0}, k[192]={0}, v[192]={0}, y[576];
    int old=fegetround();
    if (old<0 || fesetround(FE_UPWARD)!=0) return -1;
    int refused=!rounding_ok() && linear_f32(1,1,1,x,k,y) && rms_f32(1,1,1,x,k,y)
        && silu_f32(1,x,y) && heads_f32(0,1,x,k,v,y);
    if (fesetround(old)!=0) return -1;
    return refused;
}
"""


def compile_ops(source, work):
    # Do not create files in the directory holding the diagnostic.
    raw = source.read_bytes()
    (work/"ops.c").write_bytes(raw)
    (work/"environment.c").write_text("#include <stddef.h>\n" + ROUND_TEST, encoding="ascii")
    subprocess.run(["cc", "-std=c11", "-fPIC", "-shared", "-O3", "-ffp-contract=off", "-fno-fast-math",
                    "-Wall", "-Wextra", "-Werror", "environment.c", "-o", "ops.so", "-lm"],
                   cwd=work, check=True, timeout=60)
    lib = ct.CDLL(str((work/"ops.so").resolve()))
    for name, types in (("rounding_ok", []), ("probe_upward", []), ("linear_f32", [N]*3+[P]*3),
                        ("rms_f32", [N, N, F]+[P]*3), ("silu_f32", [N, P, P]),
                        ("heads_f32", [N, N]+[P]*4)):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = types, ct.c_int
    print("ordered_ops.c", sha256(raw).hexdigest(), flush=True)
    return lib


class Ordered(unittest.TestCase):
    def compare(self, name, args, arrays, expected):
        inputs = [(F*len(a))(*a) for a in arrays]
        original = [bytes(a) for a in inputs]
        n = len(expected)
        out = (F*(n+2))(*([NAN]*(n+2)))
        guard = bytes(out)[:4]
        fn = getattr(LIB, name + "_f32")
        self.assertEqual(fn(*args, *inputs, ct.cast(ct.byref(out, 4), P)), 0)
        self.assertTrue([bytes(a) for a in inputs] == original, "input or cache overwritten")
        self.assertEqual(bytes(out)[:4], guard)
        self.assertEqual(bytes(out)[-4:], guard)
        got, want = bytes(out)[4:-4], words(expected)
        if got != want:
            j = next(i for i in range(0, len(want), 4) if want[i:i+4] != got[i:i+4])
            self.fail(f"{name}{args} word {j//4}: {got[j:j+4].hex()} != {want[j:j+4].hex()}")
        return got

    def test_linear(self):
        # Reverse reduction, contraction and ties change these exact answers.
        u = 2.0**-23
        rows = [[2.0**24, 1, -2.0**24], [-1, 1+u, 0], [1, u/2, 0], [1+u, u/2, 0],
                [-0.0]*3, [SMALL, 0, 0], [3*SMALL, 0, 0], [9, -7, 2]]
        weights = [[1, 1, 1], [1, 1-u, 1], [0.5, -1, 4]]
        rows = rows + rows[::-1] + [rows[1]]
        expected = [dot(x, w) for x in rows for w in weights]
        self.assertEqual(expected[0], 0)
        self.assertEqual(dot(rows[0][::-1], weights[0]), 1)
        self.assertEqual(expected[4], 0)
        self.assertEqual(rounded(Fraction(1+u)*Fraction(1-u)-1), -u*u)
        self.assertEqual((expected[6], expected[9], expected[17], expected[20]), (1, 1+2*u, 0, 2*SMALL))
        for n in (1, 7, 8, 9, 17):
            self.compare("linear", (n, 3, 3), [flat(rows[:n]), flat(weights)], expected[:3*n])

    def test_rms(self):
        eps = f32(1.e-5)
        rows = [[0., -0., 0., -0.], [4096, 1, 1, 1], [-3, 4, f32(0.1), -SMALL], [1, 1, 1, 4096]]
        gain = [f32(1/7), -3, 8, f32(2/3)]
        expected, wrong = [], []
        for row in rows:
            mean = div(dot(row, row), len(row))
            inv = div(1, transcendental(add(mean, eps), True))
            expected.extend(mul(mul(a, inv), b) for a, b in zip(row, gain))
            wrong.extend(mul(mul(a, b), inv) for a, b in zip(row, gain))
        self.assertNotEqual(words(expected), words(wrong))
        self.assertNotEqual(dot(rows[1], rows[1]), dot(rows[3], rows[3]))
        self.compare("rms", (4, 4, eps), [flat(rows), gain], expected)

    def test_silu(self):
        values = [0., -0., SMALL, -SMALL, 3*SMALL, -3*SMALL, 1., -1., -2., 4., 16., -100., -120.]
        expected = []
        for x in values:
            e = transcendental(-abs(x))
            expected.append(mul(x, div(1 if x >= 0 else e, add(1, e))))
        self.assertLess(expected[-2], 0)  # The unstable exp(+100) path would overflow.
        self.compare("silu", (len(values),), [values], expected)

    def test_rotated_gqa(self):
        # Include pairs 0/32 and 31/63 to expose interleaved and double RoPE.
        def vector(a, b):
            r = [0.0]*64
            r[0], r[31], r[32], r[63] = a, -b, a/4, b/2
            return r

        q = [rotary(vector((h-4)/2, 1+p/4), p) for p in range(5) for h in range(9)]
        k = [rotary(vector((g+1)/4, (p-2)/2), p) for p in range(5) for g in range(3)]
        v = [[(g*16+p*3-j%7)/8 for j in range(64)] for p in range(5) for g in range(3)]
        for g in range(3):
            v[g][0] = -0.0
        expected = []
        for i, query in enumerate(q):
            end, group = i//9+1, i%9//3
            expected.extend(online(query, k[group:3*end:3], v[group:3*end:3]))
        all_at_once = self.compare("heads", (0, 5), [flat(q), flat(k), flat(v)], expected)
        for start, n in ((0, 1), (1, 2), (3, 1), (4, 1)):
            end = start+n
            # Poison unused capacity. For n>1 the first query also sees a
            # finite future row in storage and must stay causal.
            inputs = [flat(q[start*9:end*9]), flat(k[:end*3])+[NAN]*192, flat(v[:end*3])+[NAN]*192]
            part = self.compare("heads", (start, n), inputs, expected[start*576:end*576])
            self.assertEqual(part, all_at_once[start*2304:end*2304])
        for j in range(9):
            self.assertEqual(all_at_once[j*256:j*256+4], b"\x00\x00\x00\x80")
        # These legal but wrong caller inputs must be observable in outputs.
        for mutated in ([rotary(row, p//3) for p, row in enumerate(k)],
                        [k[(p//3)*3+(p+1)%3] for p in range(15)]):
            with self.assertRaisesRegex(AssertionError, "word"):
                self.compare("heads", (0, 5), [flat(q), flat(mutated), flat(v)], expected)

    def test_history_end(self):
        # Equal scores make the ordered numerator an exact integer. Sentinels
        # on both sides of every 128-row boundary distinguish stale prefixes.
        markers = (0, 127, 128, 255, 256, 383, 384, 510, 511)
        v = [0.0]*(512*192)
        for i, p in enumerate(markers):
            for g in range(3):
                v[p*192+g*64+i] = (g+1)*(i+1)
        expected = []
        for p in (510, 511):
            for h in range(9):
                for j in range(64):
                    total = (h//3+1)*(j+1) if j < len(markers) and markers[j] <= p else 0
                    expected.append(div(total, p+1))
        k = [0.0]*len(v)
        self.compare("heads", (510, 2), [[0.0]*1152, k, v], expected)
        self.compare("heads", (511, 1), [[0.0]*576, k, v], expected[576:])
        v[511*192+8] = 0.0
        with self.assertRaisesRegex(AssertionError, "word"):
            self.compare("heads", (511, 1), [[0.0]*576, k, v], expected[576:])

    def test_numerical_failures(self):
        def refused(name, args, *xs):
            arrays = [(F*len(x))(*x) for x in xs]
            self.assertNotEqual(getattr(LIB, name + "_f32")(*args, *arrays, (F*576)()), 0, name)

        for bad in (NAN, INF, -INF):
            refused("linear", (1, 1, 1), [bad], [0.0])
            refused("linear", (1, 1, 1), [0.0], [bad])
            refused("silu", (1,), [bad])
            refused("rms", (1, 1, 1.0), [0.0], [bad])
            refused("rms", (1, 1, 1.0), [bad], [0.0])
            for index in range(3):
                tensors = [[0.0]*576, [0.0]*384, [0.0]*384]
                tensors[index][-1] = bad
                refused("heads", (1, 1), *tensors)
        refused("rms", (1, 1, 1.0), [MAX], [1.0])
        refused("rms", (1, 2, 1.0), [8.0, 0.0], [MAX, 1.0])
        refused("linear", (1, 2, 1), [MAX, MAX], [1.0, 1.0])
        refused("linear", (8, 1, 1), [0]*7+[MAX], [2.0])
        refused("heads", (0, 1), [MAX]*576, [2.0]*192, [0.0]*192)
        refused("heads", (1, 1), [0.0]*576, [0.0]*384, [MAX]*384)

    def test_shapes_and_environment(self):
        self.assertEqual(LIB.rounding_ok(), 1)
        self.assertEqual(LIB.probe_upward(), 1)
        self.assertEqual(LIB.rounding_ok(), 1)
        x, w, y = (F*576)(), (F*192)(), (F*576)()
        for shape in ((0, 1, 1), (513, 1, 1), (1, 0, 1), (1, 2049, 1), (1, 1, 0), (1, 1, 49153)):
            self.assertNotEqual(LIB.linear_f32(*shape, x, w, y), 0)
        for n, k in ((0, 1), (513, 1), (1, 0), (1, 2049)):
            self.assertNotEqual(LIB.rms_f32(n, k, 1, x, w, y), 0)
        for eps in (0.0, -1.0, INF, NAN):
            self.assertNotEqual(LIB.rms_f32(1, 1, eps, x, w, y), 0)
        for n in (0, 512*2048+1):
            self.assertNotEqual(LIB.silu_f32(n, x, y), 0)
        for start, n in ((0, 0), (0, 513), (511, 2), (512, 1), (N(-1).value, 1), (1, N(-1).value)):
            self.assertNotEqual(LIB.heads_f32(start, n, x, w, (F*192)(), y), 0)
        for name, args, buffers in (("linear", (1, 1, 1), [x, w, y]), ("rms", (1, 1, 1), [x, w, y]),
                                    ("silu", (1,), [x, y]), ("heads", (0, 1), [x, w, (F*192)(), y])):
            for i in range(len(buffers)):
                operands = buffers[:i] + [None] + buffers[i+1:]
                self.assertNotEqual(getattr(LIB, name + "_f32")(*args, *operands), 0)

    def test_maxima(self):
        for n, k, m in ((512, 1, 1), (1, 2048, 1), (1, 1, 49152)):
            x, w, y = (F*(n*k))(), (F*(m*k))(), (F*(n*m))()
            x[-1], w[-1] = 2.0, 3.0
            self.assertEqual(LIB.linear_f32(n, k, m, x, w, y), 0)
            self.assertEqual(y[-1], 6.0)
        for n, k in ((512, 1), (1, 2048)):
            self.compare("rms", (n, k, 1.0), [[0.0]*(n*k), [1.0]*k], [0.0]*(n*k))
        n = 512*2048
        x, y = (F*n)(), (F*n)()
        x[-1] = -0.0
        self.assertEqual(LIB.silu_f32(n, x, y), 0)
        self.assertEqual(words(y[-1:]), words([-0.0]))
        # A final-row-only impulse must not leak to any of 511 older rows.
        q, k, v = (F*(512*576))(), (F*(512*192))(), (F*(512*192))()
        heads, expected = (F*len(q))(), (F*len(q))()
        v[-1] = 512
        for i in range(3):
            expected[-1-i*64] = 1
        self.assertEqual(LIB.heads_f32(0, 512, q, k, v, heads), 0)
        self.assertTrue(bytes(heads) == bytes(expected), "full causal capacity")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    options = parser.parse_args()
    with TemporaryDirectory(prefix="ordered-control-") as temporary:
        LIB = compile_ops(options.source, Path(temporary))
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Ordered)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(0 if result.wasSuccessful() else 1)
