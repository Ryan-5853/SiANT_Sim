"""Host-only reconstruction of the canonical paired, first-token W8 residual path."""
from hashlib import sha256
import math
import struct
from zlib import crc32

X, G, Y, W, S = 16907392, 16913536, 16919680, 16777216, 16993152
N = 2304
EPS = struct.unpack("<I", struct.pack("<f", 1e-5))[0]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(raw):
    return sha256(raw).hexdigest()


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def normalized(source, gain):
    # Re-round each non-contracted operation, including sqrt and both products.
    x = struct.unpack("<576f", source)
    g = struct.unpack("<576f", gain)
    total = 0.0
    for value in x:
        total = f32(total + f32(value*value))
    inv = f32(1.0/f32(math.sqrt(f32(f32(total/576)+f32(1e-5)))))
    return struct.pack("<576f", *(f32(value*inv)*weight for value, weight in zip(x, g)))


def record(*words):
    return struct.pack("<8I", *words, *([0]*(8-len(words))))


def wire(kind, endpoint, seq, *code):
    frame = struct.pack("<4sBBHII", b"SA\x00\x01", kind, endpoint, len(code), 1, seq) + b"".join(code)
    return (frame+struct.pack("<I", crc32(frame))).hex()


def plan(manifest, file, full):
    tensors = {v["name"]: v for v in manifest["tensors"]}
    path, published, copies, kernels = [], [], [], []

    def read(name, offset, n, dtype):
        spec = tensors[name]
        require(spec["dtype"] == dtype and spec["access"] == "read-only" and
                0 <= offset <= spec["bytes"]-n, "unexpected tensor span " + name)
        at = spec["offset"] + offset
        file.seek(at)
        payload = file.read(n)
        require(len(payload) == n, "short tensor")
        return at, payload

    def pair(batch, ep, seq, *code):
        path.append([batch, wire(1, ep, seq, *code), wire(129, ep, seq, record(0xffff0000, len(code)))])

    def mdma(batch, seq, w, gen, load, logical, payload):
        copies.append([batch, seq, w, gen, load, logical+0x23000000, w*65536, len(payload), digest(payload)])

    def flush(batch, seq, generation, at, payload):
        pair(batch, 128, seq, record(130, 0, generation, at, 0, N))
        published.append([batch, at, digest(payload)])

    # These are the only bytes needed from the model, apart from 61 gain tensors.
    w, row = read("model.embed_tokens.weight", 504*576, 576, "i8")
    s, scale = read("model.embed_tokens.weight.scale", 504*4, 4, "f32")
    pair(1, 128, 1, record(128, 0, 1, w, 0, 576))
    pair(2, 128, 2, record(128, 4, 1, s, 0, 4))
    pair(3, 0, 1, record(16, W, 0, 1, 576), record(16, S, 4, 1, 4))
    pair(4, 128, 3, record(129, 0, 2, N))
    mdma(3, 1, 0, 1, 1, W, row)
    mdma(3, 1, 4, 1, 1, S, scale)
    factor, = struct.unpack("<f", scale)
    embedding = struct.pack("<576f", *(x*factor for x in struct.unpack("<576b", row)))
    emitted = bytearray()
    for i in range(61):
        if not i:
            batch, mcu, fabric, g = 9, 3, 7, 2
            source, at, residual = X, 159163136, embedding
            operation = record(0x22b, X, W, S, 1, 576)
        else:
            layer, part = divmod(i-1, 2)
            batch = 175 + 288*layer + 128*part
            mcu, fabric, g = 20+30*layer+14*part, 44+66*layer+30*part, 13+22*layer+11*part
            source, at = Y, 159396608 + 13056*layer + N*part
            start = 13056*layer + 8448 + N*part
            residual = full[start:start+N]
            operation = record(0x123, Y, X, G, 576)
        suffix = "post_attention_layernorm" if i % 2 else "input_layernorm"
        name = "model.norm.weight" if i == 60 else f"model.layers.{i//2}.{suffix}.weight"
        offset, gain = read(name, 0, N, "f32")
        output = normalized(residual, gain)
        norm = record(0x126, Y, source, G, 1, 576, EPS)
        pair(batch-4, 0, mcu-1, operation, record(17, source, 0, mcu-1, N))
        mdma(batch-4, mcu-1, 0, mcu-1, 0, source, residual)
        flush(batch-3, fabric-3, mcu-1, at, residual)
        pair(batch-2, 128, fabric-2, record(128, 4, g, offset, 0, N))
        pair(batch-1, 128, fabric-1, record(129, 0, mcu, N))
        pair(batch, 0, mcu, record(16, G, 4, g, N), norm, record(17, Y, 0, mcu, N))
        mdma(batch, mcu, 4, g, 1, G, gain)
        mdma(batch, mcu, 0, mcu, 0, Y, output)
        flush(batch+1, fabric, mcu, 159172352 if i == 60 else 159165440, output)
        kernels.append(dict(batch=batch, instruction=norm.hex(), source=source, gain=digest(gain),
                            input=digest(residual), output=digest(output)))
        emitted.extend(residual+output)
    return dict(path=path, copies=copies, norms=kernels, published=published, windows=bytes(emitted))


def verify(plan, trace, stats, actual, pc, fault):
    require(len(trace["path"]) == 370 and trace["path"] == plan["path"],
            "wrong residual wire order, alias, scope, arguments or CRC")
    require(stats["copies"] == plan["copies"] and len(stats["copies"]) == 185,
            "embedding, residual, gain or output MDMA mismatch")
    require(trace["published"] == plan["published"] and actual == plan["windows"] and
            len(actual) == 122*N, "published residual or normalized F32 bits differ")
    require(len(stats["probes"]) == 122 and len(stats["norms"]) == 61, "missing observation")
    previous = 0
    for observed, expected in zip(stats["norms"], plan["norms"]):
        require(all(observed[k] == v for k, v in expected.items()) and observed["pc"] == pc and
                len(observed["guards"]) == 3 and previous < observed["ordinal"] <= 1727,
                f"wrong fw_kernel input or output at {expected['batch']}")
        previous = observed["ordinal"]
    for entry, (batch, _, _) in zip(stats["probes"], trace["published"]):
        require(entry[:2] == [batch, 16+batch] and len(entry[2]) == 4 and len(entry[3]) == 64,
                "diagnostic read not at the committed boundary")

    original = next(raw for i, raw, _ in plan["path"] if i == 175)
    invalid = wire(1, 0, 20, record(16, G, 4, 13, N), record(0x126, Y+4, Y, G, 1, 576, EPS),
                   record(17, Y, 0, 20, N))
    reply = wire(255, 0, 20, record(0x1000a, 0, Y+4))
    a = fault["before"]
    require(fault["fresh_session"] is True and fault["batch"] == 175 and original == fault["original"] and
            invalid == fault["request"] and reply == fault["reply"] == fault["retry"] and
            not fault["checkpoint_permitted"] and not fault["idle"] and
            fault["after"] == dict(a, probes=a["probes"]+1, decisions=a["decisions"]+1),
            "partial overlap accepted, wrong diagnostic or replay changed data")
    return dict(first_input="embedding", inplace=60, residual_rows=61, gain_rows=61, output_rows=61,
                diagnostic_reads=122, diagnostic_bytes=len(actual), diagnostic_sha256=digest(actual),
                selected_frames=len(trace["path"]), observed_segments=len(stats["copies"]),
                first_partial_overlap=dict(batch=175, index=1, completed=0, code=10, detail=Y+4,
                                           preflight_probes=1, commits=0, kernels=0, duplicate_identical=True))
