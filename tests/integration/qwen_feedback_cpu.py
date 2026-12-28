"""Single-token Qwen3.5 text oracle. No simulator histories or snapshot activations."""
import hashlib
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/reference"))
import qwen_quant as q
from qwen_attention import PREFIX
from siant_image import checked_open, read_json, require

F = np.float32
VOCAB = 248320


def floats(view):
    if view.dtype == np.dtype("<f4"):
        return view.copy()
    require(view.dtype == np.dtype("<u2"), "expected BF16 or F32")
    return (view.astype("<u4") << np.uint32(16)).view("<f4")


def load(source, precision, check):
    """Read only the 320 text weights from the pinned original safetensors."""
    require(precision in ("w8a8", "w4a8"), "unknown precision")
    q.budget.audit(source)  # File hashes, config, tensor inventory, shapes, dtypes, byte ranges.
    check()
    with checked_open(source/q.WEIGHT, size=q.PINS[q.WEIGHT][0]) as raw:
        size = int.from_bytes(raw.read(8), "little")
        header = read_json(raw.read(size))
        groups = [{} for _ in range(25)]
        for key, shape in q.budget.shapes():
            check()
            if key.startswith("layers."):
                _, number, name = key.split(".", 2)
                dest = groups[int(number)]
            else:
                dest, name = groups[-1], "model."+key
            desc = header[PREFIX+key]
            dtype = "<u2" if desc["dtype"] == "BF16" else "<f4"
            data = np.memmap(raw, mode="r", dtype=dtype, shape=tuple(shape),
                             offset=8+size+desc["data_offsets"][0])
            if len(shape) == 2:
                limit = 127 if precision == "w8a8" or name == q.EMBED else 7
                codes = dest[name] = np.empty(shape, np.int8)
                scales = dest[name+".scale"] = np.empty(len(data), F)
                for j in range(0, len(data), 1024):
                    codes[j:j+1024], scales[j:j+1024] = q.quantize(floats(data[j:j+1024]), limit)
            else:
                dest[name] = floats(data)
            del data
    return groups


def dot(matrix, vector):
    require(matrix.dtype == vector.dtype == np.int8 and vector.ndim == 1 and matrix.ndim == 2
            and matrix.shape[1] == len(vector) and 0 < len(vector)*128**2 < 2**31, "unsafe I8 dot")
    # Force operands and accumulation to I32. Even partial sums cannot overflow.
    return np.einsum("ij,j->i", matrix, vector, dtype=np.int32, optimize=False)


def project(w, name, x):
    code, scale = q.quantize(x[None, :], 127)
    sums = dot(w[name], code[0])
    return sums.astype(F)*w[name+".scale"]*scale[0]


class Linear:
    """Each layer retains the three causal taps and the last delta-rule state."""
    def __init__(self):
        self.taps = np.zeros((3, 6144), F)
        self.state = np.zeros((16, 128, 128), F)

    def step(self, x, w):
        def proj(suffix):
            return project(w, "linear_attn.in_proj_"+suffix+".weight", x)

        raw = proj("qkv")
        z = proj("z").reshape(16, 128)
        a = proj("a")+w["linear_attn.dt_bias"]
        beta = q.sigmoid(proj("b"))
        soft = a.copy()
        mask = a <= F(20)
        soft[mask] = q.apply(q.log1pf, q.apply(q.expf, a[mask]))
        decay = q.apply(q.expf, -q.apply(q.expf, w["linear_attn.A_log"])*soft)
        mixed = np.zeros_like(raw)
        for sample, coef in zip((*self.taps, raw), w["linear_attn.conv1d.weight"][:, 0, :].T, strict=True):
            mixed += sample*coef
        self.taps[:-1] = self.taps[1:]
        self.taps[-1] = raw
        query, key, value = (mixed*q.sigmoid(mixed)).reshape(3, 16, 128)
        query, key = q.unit(query)*(F(1)/np.sqrt(F(128))), q.unit(key)
        prior = self.state*decay[:, None, None]
        prediction = q.total(prior*key[:, :, None], axis=1)
        update = (value-prediction)*beta[:, None]
        self.state = prior+key[:, :, None]*update[:, None, :]
        y = q.total(self.state*query[:, :, None], axis=1)
        heads = q.rms(y, w["linear_attn.norm.weight"], False)*(z*q.sigmoid(z))
        return project(w, "linear_attn.out_proj.weight", heads.ravel())


def rotary_table(length):
    freq = F(1)/np.array([q.powf(10000000, i/32) for i in range(32)], dtype=F)
    angle = np.arange(length, dtype=F)[:, None]*freq
    return q.apply(q.cosf, angle), q.apply(q.sinf, angle)


def rotate(x, c, s):
    a, b = x[:, :32], x[:, 32:64]
    return np.concatenate((a*c-b*s, b*c+a*s, x[:, 64:]), axis=1)


class Full:
    """One increasing position per call. Two KV heads, four queries each."""
    def __init__(self, length):
        self.kv = np.empty((2, length, 2, 256), F)
        self.past = 0

    def step(self, x, w, cos, sin):
        def proj(suffix):
            return project(w, "self_attn."+suffix+"_proj.weight", x)

        p = self.past
        require(p < self.kv.shape[1], "KV capacity")
        query, gate = np.moveaxis(proj("q").reshape(8, 2, 256), 1, 0)
        query = rotate(q.rms(query, w["self_attn.q_norm.weight"]), cos, sin)
        key = q.rms(proj("k").reshape(2, 256), w["self_attn.k_norm.weight"])
        self.kv[0, p] = rotate(key, cos, sin)
        self.kv[1, p] = proj("v").reshape(2, 256)
        self.past += 1
        keys, values = self.kv[:, :p+1, :, None, :]
        scores = q.total(query.reshape(2, 4, 256)*keys)*F(1/16)
        numer = q.apply(q.expf, scores-scores.max(axis=0))
        prob = numer/q.total(numer, axis=0)
        y = q.total(prob[..., None]*values, axis=0)
        return project(w, "self_attn.o_proj.weight", y.ravel()*q.sigmoid(gate).ravel())


class Decoder:
    def __init__(self, weights, length):
        require(1 <= length <= 512 and len(weights) == 25, "decoder shape")
        self.weights = weights
        self.layers = [Linear() if k == q.budget.LINEAR else Full(length) for k in q.budget.ORDER]
        self.c, self.s = rotary_table(length)
        self.past = 0

    def step(self, token):
        require(type(token) is int and 0 <= token < VOCAB and self.past < len(self.c), "input or capacity")
        tied = self.weights[-1]
        x = tied[q.EMBED][token].astype(F)*tied[q.EMBED+".scale"][token]
        for op, w in zip(self.layers, self.weights[:-1], strict=True):
            hidden = q.rms(x, w["input_layernorm.weight"])
            if isinstance(op, Linear):
                attention = op.step(hidden, w)
            else:
                require(op.past == self.past, "misaligned history")
                attention = op.step(hidden, w, self.c[self.past], self.s[self.past])
            residual = x+attention
            norm = q.rms(residual, w["post_attention_layernorm.weight"])
            gate = project(w, "mlp.gate_proj.weight", norm)
            product = (gate*q.sigmoid(gate))*project(w, "mlp.up_proj.weight", norm)
            x = residual+project(w, "mlp.down_proj.weight", product)
        logits = project(tied, q.EMBED, q.rms(x, tied["model.norm.weight"]))
        self.past += 1
        return logits

    def state_hashes(self):
        """Reference-side diagnostic only. The generator observes logits."""
        result = []
        for layer, op in enumerate(self.layers):
            if isinstance(op, Linear):
                items = dict(conv=op.taps, recurrent=op.state)
            else:
                require(op.past == self.past, "incomplete KV")
                items = dict(k=op.kv[0, :op.past], v=op.kv[1, :op.past])
            result.append(dict(layer=layer, **{k: hashlib.sha256(v.astype("<f4", copy=False)).hexdigest()
                                               for k, v in items.items()}))
        return result
