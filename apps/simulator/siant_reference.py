"""Tiny verification only. Dense causal reference without the device KV cache or ISA."""

import math
import struct


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def quantize(row, limit=127):
    values = list(map(f32, row))
    a = max(map(abs, values))
    scale = f32(a / limit) if a else 1.
    return [max(-limit, min(limit, round(f32(v / scale)))) for v in values], scale


def norm(x):
    inv = 1 / math.sqrt(math.fsum(v * v for v in x) / len(x) + 1e-5)
    return [v * inv for v in x]


def rotate(x, p):
    out = list(x)
    for start in range(0, len(x), 8):
        for j in range(4):
            a = p * 10_000 ** (-j / 4)
            c, s = math.cos(a), math.sin(a)
            u, v = x[start + j], x[start + j + 4]
            out[start + j], out[start + j + 4] = u * c - v * s, u * s + v * c
    return out


def attention(q, keys, values):
    result = []
    for h in range(4):
        kv = h // 2
        begin = 8 * kv
        scores = [math.fsum(q[8 * h + j] * k[begin + j] for j in range(8)) / math.sqrt(8)
                  for k in keys]
        high = max(scores)
        probs = [math.exp(score - high) for score in scores]
        total = math.fsum(probs)
        for col in range(8):
            result.append(math.fsum(p * v[begin + col] for p, v in zip(probs, values, strict=True))
                          / total)
    return result


def reference(model, ids):
    """Materialize all visible positions; use masked dense softmax per row.

    This deliberately has no device weight tiles, event slots, online states,
    or reference to the C++ result arrays. Quantized dot products remain
    exact integers, with the two scale multiplications rounded separately.
    """
    zero = model["id"] == "tiny-zero"
    quantized = model["precision"] != "f32"

    def matrix(index, rows, cols):
        def weight(i, j):
            if zero:
                return float((i == j) - (i == j + 32)) if index == 1 else 0.
            return ((17 * i + 13 * j + 7 * index + i * j) % 31 - 15) / 128
        data = [[weight(i, j) for j in range(cols)] for i in range(rows)]
        if not quantized:
            return data
        limit = 7 if model["precision"] == "w4a8" and index != 1 else 127
        return [quantize(row, limit) for row in data]

    def linear(w, x):
        if quantized:
            code, u = quantize(x)
            sums = [sum(i * j for i, j in zip(code, row, strict=True)) for row, _ in w]
            return [f32(f32(f32(s) * scale) * u) for s, (_, scale) in zip(sums, w, strict=True)]
        return [math.fsum(i * j for i, j in zip(x, row, strict=True)) for row in w]

    embed = matrix(1, 64, 32)
    vectors = [embed[token] for token in ids]
    if quantized:
        vectors = [[f32(q * scale) for q in row] for row, scale in vectors]
    result = [dict(layers=[]) for _ in ids]
    for layer in range(2):
        shapes = ((32, 32), (16, 32), (16, 32), (32, 32), (64, 32), (64, 32), (32, 64))
        q, k, v, o, gate, up, down = [matrix(2 + 7 * layer + i, r, c)
                                     for i, (r, c) in enumerate(shapes)]
        u = list(map(norm, vectors))
        queries = [linear(q, row) for row in u]
        keys = [rotate(linear(k, row), p) for p, row in enumerate(u)]
        values = [linear(v, row) for row in u]
        for p, row in enumerate(vectors):
            qr = rotate(queries[p], p)
            heads = attention(qr, keys[:p + 1], values[:p + 1])
            h = list(map(float.__add__, row, linear(o, heads)))
            normalized = norm(h)
            product = [g / (1 + math.exp(-g)) * z
                       for g, z in zip(linear(gate, normalized), linear(up, normalized), strict=True)]
            vectors[p] = list(map(float.__add__, h, linear(down, product)))
            result[p]["layers"].append(dict(q=queries[p], q_rope=qr, k=keys[p], v=values[p],
                                                    heads=heads, h=h, x=vectors[p]))
    for step, row in zip(result, vectors, strict=True):
        step["logits"] = linear(embed, norm(row))
    return result


def producers(plan):
    writes = {}
    for batch in plan["batches"]:
        if batch["records"][0]["op"] != 130:
            continue
        key = batch["position"], batch["layer"], batch["tensor"]
        writes.setdefault(key, []).append(batch)
    return writes


def validate(model, steps, run, plan, numeric):
    checked = numeric and run["status"] == "OK"
    report = dict(schema_version="0.1", numeric_checked=checked, numeric_valid=None,
                  reference="Tiny dense causal FP64 with binary32 Q8/Q4 scales",
                  atol=.0001, rtol=.001, first_mismatch=None, max_abs_error=None, steps=steps)
    if not checked:
        return report
    oracle = reference(model, run["input_ids"])
    writes = producers(plan)

    def compare(actual, expected, p, layer, field):
        obj = {"k": "Kcache", "v": "Vcache", "logits": "logits"}.get(
            field, f"model.layers.{layer}.{field}")
        commits = writes[p, layer, obj]
        maximum = 0.
        for index, (got, ref) in enumerate(zip(actual, expected, strict=True)):
            err = abs(got - ref)
            maximum = max(maximum, err)
            if report["first_mismatch"] is None and err > report["atol"] + report["rtol"] * abs(ref):
                head = index // 8 if field in ("q", "q_rope", "k", "v", "heads") else None
                owner = next((b for b in commits if
                              (b["first_row"] is not None and
                               b["first_row"] <= index < b["first_row"] + b["rows"]) or
                              (b["kv_head"] is not None and
                               b["kv_head"] == (head if field in ("k", "v") else (head or 0) // 2))),
                             commits[-1])
                report["first_mismatch"] = dict(position=p, layer=layer, field=field, index=index,
                    head=head, expected=ref, actual=got, absolute_error=err, producer_batch=owner["batch"])
        return maximum

    for p, (actual, expected) in enumerate(zip(steps, oracle, strict=True)):
        for l, (got, ref) in enumerate(zip(actual["layers"], expected["layers"], strict=True)):
            got["max_abs_error"] = max(compare(got[key], value, p, l, key) for key, value in ref.items())
            got["producer_batch"] = writes[p, l, f"model.layers.{l}.x"][-1]["batch"]
            got["valid"] = all(abs(a - b) <= report["atol"] + report["rtol"] * abs(b)
                               for key in ref for a, b in zip(got[key], ref[key], strict=True))
        logits_error = compare(actual["logits"], expected["logits"], p, None, "logits")
        actual["max_abs_error"] = max(logits_error, *(layer["max_abs_error"]
                                                      for layer in actual["layers"]))
    report["max_abs_error"] = max(s["max_abs_error"] for s in steps)
    report["numeric_valid"] = report["first_mismatch"] is None
    run.update(numeric_checked=True, numeric_valid=report["numeric_valid"])
    if not report["numeric_valid"]:
        run["status"] = "MISMATCH"
    return report
