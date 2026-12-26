#!/usr/bin/env python3
"""Independent host-only SmolLM2 oracle, using ordered binary32 and exact integer sums."""
import argparse
import ctypes
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"models"))
from siant_image import (CONTEXT, EMBED, REVISION, checked_open, finite_float, invalid_number,
                         load_manifest, read_json, require, unique)

f = np.float32
FIELDS = {"q": 576, "q_rope": 576, "k": 192, "v": 192, "heads": 576, "h": 576, "x": 576}
ATOL, RTOL = 1e-5, 1e-4
# Ubuntu's expf is also used by the reference scalar kernel. NumPy's vector exp
# can differ by one ulp, which can flip a later rounding decision at a half step.
expf = ctypes.CDLL("libm.so.6").expf
expf.argtypes = (ctypes.c_float,)
expf.restype = ctypes.c_float


def cumulative(x):
    return np.add.accumulate(x, axis=-1, dtype=np.float32)[..., -1]


def quantize(x):
    largest = np.abs(x).max()
    scale = largest/f(127) if largest else f(1)
    require(np.isfinite(scale) and scale > 0, "invalid activation scale")
    return np.clip(np.rint(x / scale), -127, 127).astype(np.int32), scale


def unpack4(packed, width):
    require(width > 0 and packed.shape[1] == (width+1)//2, "invalid packed row length")
    require(width % 2 == 0 or np.all((packed[:, -1] >> 4) == 0), "invalid odd-row padding")
    out = np.empty((packed.shape[0], width), dtype=np.int8)
    out[:, ::2] = ((packed & 15) ^ 8).astype(np.int8)-8
    out[:, 1::2] = ((packed[:, :width//2] >> 4) ^ 8).astype(np.int8)-8
    require(not (out == -8).any(), "invalid I4 code")
    return out


class Image:
    def __init__(self, path):
        self.spec = load_manifest(path, verify_image=True)
        self.precision = self.spec["precision"]
        self.file = np.memmap(Path(path).parent/"weights.bin", mode="r", dtype=np.uint8)
        self.tensors = {}
        for t in self.spec["tensors"]:
            a = t["offset"]
            values = self.file[a:a+t["bytes"]]
            rows, *width = t["shape"]
            if t["dtype"] == "i4":
                w = unpack4(values.reshape(rows, -1), width[0])
            elif t["dtype"] == "i8":
                w = values.view("i1").reshape(t["shape"])
            else:
                w = values.view("<f4").reshape(t["shape"])
            self.tensors[t["name"]] = w

    def embed(self, token):
        row = self.tensors[EMBED][token]
        if row.dtype == f:
            return row.copy()
        return row.astype(f)*self.tensors[EMBED+".scale"][token]

    def linear(self, key, x, scales):
        w = self.tensors[key]
        if w.dtype == np.int8:
            codes, scale = quantize(x)
            scales[key] = float(scale)
            # Whole K dot product. 1536 * 127**2 is below INT32_MAX.
            dot = np.matmul(w, codes, dtype=np.int32)
            return dot.astype(f)*self.tensors[key+".scale"]*scale
        out = np.empty(w.shape[0], dtype=f)
        # Bound temporary memory and enforce row-order multiplication and addition.
        for a in range(0, len(out), 512):
            out[a:a+512] = cumulative(w[a:a+512]*x)
        return out

    def norm(self, key, x):
        inv = f(1)/np.sqrt(cumulative(x*x)/f(x.size)+f(1e-5))
        return (x*inv)*self.tensors[key]


def rotate(x, p):
    angles = [p*math.pow(100000, -j/32) for j in range(32)]
    c = np.array([math.cos(v) for v in angles], dtype=f)
    s = np.array([math.sin(v) for v in angles], dtype=f)
    left, right = np.split(x.reshape(-1, 64), 2, axis=1)
    return np.concatenate((left*c-right*s, left*s+right*c), axis=1).ravel()


def silu(x):
    e = np.fromiter(map(expf, -np.abs(x)), dtype=f, count=x.size)
    return x*(np.where(x >= 0, f(1), e)/(f(1)+e))


def exponent(x):
    return np.fromiter(map(expf, x), dtype=f, count=x.size)


def attend(query, history):
    """One independent softmax state for each query head. Visit keys chronologically."""
    q = query.reshape(9, 64)
    m = None
    for key, value in history:
        k, v = (np.repeat(x.reshape(3, 64), 3, axis=0) for x in (key, value))
        scores = cumulative(k*q)*f(0.125)
        if m is None:
            m, z, total = scores, v, np.ones(9, dtype=f)
        else:
            high = np.maximum(m, scores)
            alpha, beta = exponent(m-high), exponent(scores-high)
            z, total = z*alpha[:, None]+v*beta[:, None], total*alpha+beta
            m = high
    return (z/total[:, None]).ravel()


class Sequence:
    def __init__(self, model):
        self.model = model
        self.cache = [[] for _ in range(30)]
        self.past = 0

    def step(self, token):
        require(type(token) is int and 0 <= token < 49152 and self.past < CONTEXT, "token/context")
        model, p, scales = self.model, self.past, {}
        x = model.embed(token)
        layers, pending = [], []
        for i, old in enumerate(self.cache):
            prefix = f"model.layers.{i}."
            u = model.norm(prefix+"input_layernorm.weight", x)

            def project(block, vector):
                return model.linear(prefix+block+"_proj.weight", vector, scales)

            q = project("self_attn.q", u)
            rotated = rotate(q, p)
            k = rotate(project("self_attn.k", u), p)
            v = project("self_attn.v", u)
            pending.append((k, v))
            heads = attend(rotated, old+[(k, v)])
            h = x+project("self_attn.o", heads)
            u = model.norm(prefix+"post_attention_layernorm.weight", h)
            hidden = silu(project("mlp.gate", u))*project("mlp.up", u)
            x = h+project("mlp.down", hidden)
            layers.append(dict(layer=i, q=q, q_rope=rotated, k=k, v=v, heads=heads, h=h, x=x))
        logits = model.linear(EMBED, model.norm("model.norm.weight", x), scales)
        require(np.isfinite(logits).all(), "nonfinite reference")
        for entries, new in zip(self.cache, pending):
            entries.append(new)
        self.past += 1
        return dict(position=p, input_id=token, past_after=p+1, layers=layers,
                    logits=logits, activation_scales=scales)


def top2(x):
    best = int(np.argmax(x))
    next_value = np.partition(x, -2)[-2]
    return {"id": best, "margin": float(x[best]-next_value)}


def checkpoint_report(got, ref, model, *, atol=ATOL, rtol=RTOL):
    for field in ("position", "input_id", "past_after"):
        require(type(got.get(field)) is int and got[field] == ref[field], f"wrong {field}")
    require(len(got["layers"]) == 30, "incorrect layer count")
    issue = None
    maxima = {}
    checked = unequal = 0

    def verify(layer, key, actual, expected):
        nonlocal issue, checked, unequal
        if isinstance(actual, list):
            require(all(type(v) in (int, float) for v in actual), f"nonnumeric {key}")
        values = np.asarray(actual, dtype=f)
        require(values.shape == expected.shape and np.isfinite(values).all(), f"invalid {key}")
        error = np.abs(values.astype(np.float64)-expected)
        limit = atol+rtol*np.abs(expected.astype(np.float64))
        maxima[key] = max(maxima.get(key, 0.0), float(error.max()))
        checked += int(expected.size)
        unequal += int(np.count_nonzero(values.view("u4") != expected.view("u4")))
        bad = np.flatnonzero(error > limit)
        if bad.size and not issue:
            j = int(bad[0])
            issue = dict(position=ref["position"], layer=layer, field=key, index=j,
                         actual=float(values[j]), reference=float(expected[j]),
                         absolute_error=float(error[j]), allowed=float(limit[j]),
                         reference_top2=top2(ref["logits"]))
            if key in ("q", "q_rope", "k", "v", "heads"):
                issue.update(head=j//64, lane=j % 64)
            if layer is not None and "producer_batch" in got["layers"][layer]:
                issue["producer_batch"] = got["layers"][layer]["producer_batch"]
            suffix = {"q": "self_attn.q", "q_rope": "self_attn.q", "k": "self_attn.k",
                      "v": "self_attn.v", "h": "self_attn.o", "x": "mlp.down"}.get(key)
            name = EMBED if layer is None else f"model.layers.{layer}.{suffix}_proj.weight"
            if name in ref["activation_scales"]:
                issue.update(matrix=name, activation_scale=ref["activation_scales"][name],
                             weight_scale=float(model.tensors[name+".scale"][j]))

    for i, (obs, expected) in enumerate(zip(got["layers"], ref["layers"])):
        require(type(obs["layer"]) is int and obs["layer"] == i, "wrong layer order")
        for name in FIELDS:
            verify(i, name, obs[name], expected[name])
    verify(None, "logits", got["logits"], ref["logits"])
    winner = top2(np.array(got["logits"], dtype=f))
    return dict(elements=checked, differing_binary32=unequal, max_abs_by_field=maxima,
                numeric_valid=issue is None, first_mismatch=issue, greedy=winner,
                reference_greedy=top2(ref["logits"]))


def decode(model, prompt, forced, count):
    require(type(prompt) is list and type(forced) is list and type(count) is int
            and prompt and not (forced and count) and count >= 0, "invalid sampling mode")
    require(all(type(t) is int and 0 <= t < 49152 for t in prompt+forced), "invalid token")
    require(len(prompt)+len(forced)+max(0, count-1) <= CONTEXT, "context exhausted")
    sequence = Sequence(model)
    for t in prompt+forced:
        step = sequence.step(t)
        yield step
    for _ in range(1, count):
        t = int(np.argmax(step["logits"]))
        if t == 0:
            return
        step = sequence.step(t)
        yield step


class Validation:
    """Index the simulator's one-position-per-line JSON without keeping 512 positions in RAM."""
    PREFIX = b'{"steps":['
    LINE = 4 << 20
    SMALL = 32 << 20

    def __init__(self, path):
        self.path = path
        self.index, self.small = [], None
        digest = hashlib.sha256()
        with checked_open(path, limit=self.LINE*CONTEXT) as fd:
            line = fd.readline(self.LINE+1)
            if not (line.startswith(self.PREFIX) and line.endswith(b",\n")):
                # Single-position files or short exports from other implementations.
                data = line+fd.read(self.SMALL+1-len(line))
                require(len(data) <= self.SMALL, "large input needs one position per line")
                digest.update(data)
                self.meta = read_json(data)
                self.small = self.meta.pop("steps", None)
                require(type(self.small) is list and 1 <= len(self.small) <= CONTEXT,
                        "invalid checkpoint count")
            else:
                while True:
                    require(0 < len(line) <= self.LINE and len(self.index) < CONTEXT,
                            "oversized or truncated validation")
                    digest.update(line)
                    start = len(self.PREFIX) if not self.index else 0
                    if line.endswith(b",\n"):
                        step = line[start:-2]
                    else:
                        tail = line.decode("utf-8")
                        try:
                            _, stop = json.JSONDecoder(object_pairs_hook=unique,
                                                       parse_constant=invalid_number,
                                                       parse_float=finite_float).raw_decode(tail)
                        except RecursionError as error:
                            raise ValueError("invalid validation depth") from error
                        require(tail[stop:].startswith("],") and not fd.read(1),
                                "invalid validation ending")
                        step = tail[:stop].encode("utf-8")
                        self.meta = read_json(("{"+tail[stop+2:]).encode("utf-8"))
                        require("steps" not in self.meta, "duplicate steps")
                    self.index.append((fd.tell()-len(line)+start, len(step), hashlib.sha256(step).digest()))
                    if not line.endswith(b",\n"):
                        break
                    line = fd.readline(self.LINE+1)
        self.digest = digest.hexdigest()
        require(self.meta.get("executed_numeric") is True or self.meta.get("numeric_checked") is True,
                "validation contains no numeric execution")

    def __len__(self):
        return len(self.small if self.small is not None else self.index)

    def at(self, position):
        require(0 <= position < len(self), "missing simulation position")
        if self.small is not None:
            require(isinstance(self.small[position], dict), "invalid position")
            return self.small[position]
        offset, size, digest = self.index[position]
        with checked_open(self.path, limit=self.LINE*CONTEXT) as fd:
            fd.seek(offset)
            raw = fd.read(size)
        require(hashlib.sha256(raw).digest() == digest, "validation changed during comparison")
        return read_json(raw)


def run_metadata(directory, model):
    """Bind numeric evidence to a single execution, independently of the large batch ledger."""
    bindings, docs = {}, {}
    for name in ("manifest", "summary", "validation-summary"):
        with checked_open(directory/(name+".json"), limit=4 << 20) as file:
            raw = file.read()
        bindings[name.replace("-", "_")+"_sha256"] = hashlib.sha256(raw).hexdigest()
        docs[name] = read_json(raw)
    manifest, run, mini = (docs[k] for k in ("manifest", "summary", "validation-summary"))
    exp, asset = manifest["experiment"], manifest["model"]
    require(exp["workload"] in ("decoder", "smollm2-135m") and
            manifest["mode"] == run["mode"] == exp["mode"] in ("functional", "full")
            and exp["sampling"] == "greedy" and exp["context"] == CONTEXT and not exp["replay_ids"]
            and type(exp["eos_id"]) is int and exp["eos_id"] == 0,
            "expected a numeric greedy decoder run")
    require(run["status"] == "OK" and run["executed_numeric"] is True and mini["executed_numeric"] is True,
            "missing valid execution")
    require(run["id"] == exp["id"] == mini["id"] and type(run["repetition"]) is int and
            type(mini["repetition"]) is int and type(exp["repetitions"]) is int and
            run["repetition"] == mini["repetition"] == exp["repetitions"] and
            exp["precision"] == run["precision"] == asset["precision"] == mini["precision"] == model.precision,
            "run metadata mismatch")
    for key in ("channel_balance", "row_fit"):
        require((key in asset) == (key in model.spec) and
                json.dumps(asset.get(key), sort_keys=True) == json.dumps(model.spec.get(key), sort_keys=True),
                key+" mismatch")
    for field in ("revision", "model_id", "image", "tokenizer", "source_files", "aliases",
                  "converter", "quantization"):
        require(asset[field] == model.spec[field], f"model mismatch {field}")
    bindings.update(id=run["id"], workload=exp["workload"], mode=run["mode"], repetition=run["repetition"])
    return exp, run, mini, bindings


def evaluate(model, prompt, forced, count, check=None, bound=None):
    report = dict(schema_version=1, reference="siant-numpy-ordered-binary32-v1",
                  implementation_version=np.__version__, revision=REVISION,
                  precision=model.precision, image_sha256=model.spec["image"]["sha256"],
                  measured_hardware=False, prompt_ids=prompt, forced_ids=forced,
                  max_new_tokens=count, input_ids=[], generated_ids=[], positions=[],
                  numeric_checked=check is not None, numeric_valid=None, first_mismatch=None,
                  atol=ATOL, rtol=RTOL, max_abs_error=None, elements=0, differing_binary32=0)
    for key in ("channel_balance", "row_fit"):
        if key in model.spec:
            report["converter"] = model.spec["converter"]
            report[key] = model.spec[key]
    if check:
        checkpoints = Validation(check)
        doc = checkpoints.meta
        if bound:
            exp, run, mini, bindings = bound
            for field in ("id", "precision", "repetition"):
                require(doc[field] == mini[field], f"validation mismatch {field}")
            require(doc["executed_numeric"] is True and
                    type(doc["repetition"]) is int and len(checkpoints) == len(mini["steps"]) == run["past"]
                    and [s["input_id"] for s in mini["steps"]] == run["input_ids"], "inputs or length")
            report.update(bindings)
        report.update(validation_sha256=checkpoints.digest,
                      numeric_valid=True, max_abs_error=0.0)
    for step in decode(model, prompt, forced, count):
        pos = step["position"]
        report["input_ids"].append(step["input_id"])
        top = top2(step["logits"])
        if count and pos >= len(prompt)-1:
            report["generated_ids"].append(top["id"])
        point = dict(position=pos, input_id=step["input_id"], reference_greedy=top)
        if check:
            actual = checkpoints.at(pos)
            if bound:
                reduced = mini["steps"][pos]
                for key in ("position", "input_id", "past_after", "phase", "start_ns", "end_ns",
                            "host_start_ns", "failed_batch"):
                    require(actual[key] == reduced[key], f"validation summary mismatch {key}")
                require([(v["layer"], v["producer_batch"]) for v in actual["layers"]] ==
                        [(v["layer"], v["producer_batch"]) for v in reduced["layers"]],
                        "producer batch mismatch")
            point.update(checkpoint_report(actual, step, model))
            report["elements"] += point["elements"]
            report["differing_binary32"] += point["differing_binary32"]
            report["max_abs_error"] = max(report["max_abs_error"], *point["max_abs_by_field"].values())
            if not point["numeric_valid"] and report["numeric_valid"]:
                report["first_mismatch"] = point["first_mismatch"]
                report["numeric_valid"] = False
            if count and pos >= len(prompt)-1 and point["greedy"]["id"] != top["id"]:
                report["numeric_valid"] = False
                report["first_mismatch"] = report["first_mismatch"] or dict(
                    position=pos, field="greedy", actual=point["greedy"], reference=top)
        report["positions"].append(point)
        # Never compare populations after unconstrained generation diverges.
        if count and report["numeric_valid"] is False:
            break
    if check and report["numeric_valid"]:
        require(len(checkpoints) == len(report["positions"]), "extra positions")
        if bound:
            require(bound[1]["generated_ids"] == report["generated_ids"], "generated ID mismatch")
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", type=Path, required=True, help="manifest.json for converted weights")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--prompt", type=int, nargs="+")
    group.add_argument("--text")
    group.add_argument("--run", type=Path, help="verify a simulator directory, including its three summaries")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--forced", type=int, nargs="+", default=[])
    mode.add_argument("--max-new-tokens", type=int, default=0)
    p.add_argument("--check", type=Path, help="simulator validation.json")
    p.add_argument("--output", type=Path, help="new JSON report, defaults to RUN/reference-check.json with --run")
    args = p.parse_args()
    try:
        if args.run:
            require(not (args.check or args.forced or args.max_new_tokens), "--run selects its own inputs")
            args.output = args.output or args.run/"reference-check.json"
        require(args.output and not args.output.exists(), "a new output path is required")
        model = Image(args.model)
        from tokenizers import Tokenizer, __version__ as version
        require(version == "0.21.4", "tokenizers==0.21.4 required")
        tokenizer = Tokenizer.from_file(str(args.model.parent/"tokenizer.json"))
        if args.run:
            bound = run_metadata(args.run, model)
            exp = bound[0]
            report = evaluate(model, exp["prompt_ids"], exp["forced_ids"], exp["max_new_tokens"],
                              args.run/"validation.json", bound)
        else:
            prompt = args.prompt or tokenizer.encode(args.text, add_special_tokens=False).ids
            report = evaluate(model, prompt, args.forced, args.max_new_tokens, args.check)
        report["generated_text"] = tokenizer.decode(report["generated_ids"], skip_special_tokens=False)
        report["tokenizer"] = model.spec["tokenizer"]
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(report, file, indent=2, allow_nan=False, ensure_ascii=False)
            file.write("\n")
        print(json.dumps({k: report[k] for k in ("precision", "generated_ids", "generated_text",
              "numeric_valid", "elements", "max_abs_error", "first_mismatch")}, ensure_ascii=False))
        return 4 if report["numeric_valid"] is False else 0
    except (KeyError, TypeError, IndexError, ImportError, OSError, OverflowError, ValueError) as err:
        print(f"smollm2-cpu: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
