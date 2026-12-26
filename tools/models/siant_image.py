"""SiANT decoder assets. No ML framework, network or external code at load time."""
import hashlib
import json
import math
import os
import stat
from pathlib import Path

MODEL = "HuggingFaceTB/SmolLM2-135M"
REVISION = "93efa2f097d58c2a74874c7e644dbc9b0cee75a2"
SOURCES = {
    "config.json": (704, "1d556eab73b69c7f11f64c557a2f9c6f440bd4c6b89bb2584a6b498c92603843"),
    "generation_config.json": (111, "2056c988e990b0d13670f63f2f3b87b3b6d07edaf7a3416998ba27dab2d8a059"),
    "tokenizer.json": (2104556, "9ca9acddb6525a194ec8ac7a87f24fbba7232a9a15ffa1af0c1224fcd888e47c"),
    "tokenizer_config.json": (3658, "4bb9af56a342753d39374f4016a16574cab299fe088e896f425ce3c433f61424"),
    "special_tokens_map.json": (831, "e786b595b9a23148bf1630df78d9037a048ea671e48bfd3549a1e3c233742bb3"),
    "model.safetensors": (269060552, "80521b40281d6ce74e35c9282c22539e75aa0ac8578892b2a59955ef78d55da1"),
}
CONFIG = {
    "model_type": "llama", "architectures": ["LlamaForCausalLM"], "hidden_size": 576,
    "intermediate_size": 1536, "num_hidden_layers": 30, "num_attention_heads": 9,
    "num_key_value_heads": 3, "vocab_size": 49152, "max_position_embeddings": 8192,
    "rms_norm_eps": 1e-5, "rope_theta": 100000, "rope_interleaved": False,
    "rope_scaling": None, "hidden_act": "silu", "attention_bias": False,
    "tie_word_embeddings": True, "bos_token_id": 0, "eos_token_id": 0,
    "torch_dtype": "bfloat16", "pretraining_tp": 1,
}
WEIGHTS = {"f32": 538060032, "w8a8": 135439104, "w4a8": 82354944}
DIGESTS = {
    "f32": "9056f31801140a6c7063b7ae535a19adf6fc5c913be712f3ba5c170c9ae3a694",
    "w8a8": "4a6089732f84f0c8a6ecebe06d1a74fb2a2cb5fccacc6de405dad23ba19dbd70",
    "w4a8": "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c",
}
BALANCE_CONVERTER = "siant-channel-pow2-v1"
BALANCE_CORPUS = "d012150724d6fb70fad7f32cfd9cbe6d5a8c016f25f00aa57830459fbb424dcc"
BALANCE = {
    "w8a8": {
        "powers_sha256": "dce5c58461f510c7c1bec7e4189aad50e3ed0462a7aa07cb9981471a23d3f59e",
        "image_sha256": "8d3cd85956afd9d41077a799fc4c933df93cf1643c3173fa491273d932b74d7c",
    },
    "w4a8": {
        "powers_sha256": "ef2f5aff20a1137129262e63bd4a9baa27f047e2e991e95e61ca690c9e85adca",
        "image_sha256": "43d1161aa898153eb8e0f5b739be81dee189b17917accfb5e4c978fb7c2f72d7",
    },
}
ROW_CONVERTER = "siant-row-fit-v1"
ROW_STEPS = "a313e5d52af0e1daf8426f47c8eacdfd12cf93be218a38b1dbabd6c4db4c1d31"
ROW_IMAGE = "434b4a81ca10b2a7d13018853d8a252a4d454f20d5334a8e6db5b98634ff5220"
EMBED = "model.embed_tokens.weight"
CONTEXT = 512


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, f"duplicate key {key}")
        out[key] = value
    return out


def invalid_number(value):
    raise ValueError(f"nonfinite number: {value}")


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        invalid_number(value)
    return number


def read_json(raw):
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_number,
                         parse_float=finite_float)
    except RecursionError as err:
        raise ValueError("JSON nesting too deep") from err
    require(isinstance(obj, dict), "object required")
    return obj


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checked_open(path, *, size=None, limit=None):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode), f"{path.name}: expected regular file")
        if size is not None:
            require(st.st_size == size, f"{path.name}: expected {size} bytes, got {st.st_size}")
        if limit is not None:
            require(0 < st.st_size <= limit, f"{path.name}: invalid file size")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def file_digest(path, size):
    sha = hashlib.sha256()
    with checked_open(path, size=size) as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            sha.update(block)
        require(f.tell() == size, "file changed during verification")
    return sha.hexdigest()


def verify_source(path):
    path = Path(path)
    require(path.name in SOURCES, "unknown source")
    size, digest = SOURCES[path.name]
    require(file_digest(path, size) == digest, f"{path.name}: wrong revision or damaged file")


def shapes():
    yield EMBED, [49152, 576]
    for layer in range(30):
        name = f"model.layers.{layer}."
        yield name+"input_layernorm.weight", [576]
        for k, rows in (("q", 576), ("k", 192), ("v", 192), ("o", 576)):
            yield name+"self_attn."+k+"_proj.weight", [rows, 576]
        yield name+"post_attention_layernorm.weight", [576]
        for k in ("gate", "up", "down"):
            yield name+"mlp."+k+"_proj.weight", [576, 1536] if k == "down" else [1536, 576]
    yield "model.norm.weight", [576]


def layout(precision):
    require(isinstance(precision, str) and precision in WEIGHTS, "unsupported precision")
    tensors = []
    offset = 0

    def add(name, shape, dtype, scale, axes):
        nonlocal offset
        rows, cols = (shape[0], shape[1]) if len(shape) == 2 else (1, shape[0])
        size = rows * ((cols * {"f32": 32, "i8": 8, "i4": 4}[dtype]+7)//8)
        allocated = (size+31) & ~31
        tensors.append(dict(name=name, axes=axes, shape=shape, dtype=dtype,
                            layout="row-major", space="ddr", access="read-only",
                            lifetime="model", alignment=32, offset=offset, bytes=size,
                            allocated_bytes=allocated, scale=scale))
        offset += allocated

    for name, shape in shapes():
        if len(shape) == 1:
            add(name, shape, "f32", None, ["hidden"])
        else:
            axes = ["token", "hidden"] if name == EMBED else ["output", "input"]
            if precision == "f32":
                add(name, shape, "f32", None, axes)
            else:
                dtype = "i4" if precision == "w4a8" and name != EMBED else "i8"
                add(name, shape, dtype, name+".scale", axes)
                add(name+".scale", shape[:1], "f32", None, axes[:1])
    require(offset == WEIGHTS[precision], "inconsistent model layout")
    return tensors


def minimum_bytes(precision):
    """Lower bound only. The actual execution plan must also reserve its scratch."""
    return WEIGHTS[precision] + 2*30*3*CONTEXT*64*4 + CONTEXT*64*4 + 49152*4


def manifest(precision, digest):
    require(isinstance(digest, str) and len(digest) == 64
            and all(x in "0123456789abcdef" for x in digest), "invalid SHA-256")
    tensors = layout(precision)
    require(DIGESTS[precision] == digest, "wrong image revision or conversion rule")
    return dict(
        schema_version="0.1", model_id=MODEL, revision=REVISION, context=CONTEXT,
        converter="siant-bf16-v1", architecture=CONFIG, precision=precision,
        alignment=32, byte_order="little", batch_size=1, kv_dtype="f32",
        source_files={k: dict(bytes=v[0], sha256=v[1]) for k, v in SOURCES.items()},
        tokenizer=dict(file="tokenizer.json", sha256=SOURCES["tokenizer.json"][1],
                       implementation="tokenizers==0.21.4", add_bos=False, add_special_tokens=False),
        quantization="none" if precision == "f32" else "row-symmetric-rne-f32-v1",
        image=dict(file="weights.bin", bytes=WEIGHTS[precision], sha256=digest),
        aliases={"lm_head.weight": EMBED}, tensors=tensors,
        storage=dict(weights_bytes=WEIGHTS[precision], kv_bytes=2*30*3*CONTEXT*64*4,
                     rope_bytes=CONTEXT*64*4, logits_bytes=49152*4,
                     minimum_bytes_excluding_scratch=minimum_bytes(precision)))


def balanced_manifest(precision, digest):
    """An explicit second conversion. The original checkpoint and its digests stay immutable."""
    require(type(precision) is str and precision in BALANCE, "unsupported balanced format")
    expected = BALANCE[precision]
    require(digest == expected["image_sha256"], "unknown balanced image")
    doc = manifest(precision, DIGESTS[precision])
    doc["image"]["sha256"] = digest
    doc.update(converter=BALANCE_CONVERTER,
               channel_balance=dict(corpus_sha256=BALANCE_CORPUS, powers_sha256=expected["powers_sha256"],
                                    source_f32_sha256=DIGESTS["f32"], version=1))
    return doc


def row_manifest(precision, digest):
    require(precision == "w4a8" and digest == ROW_IMAGE, "different row-fitted image")
    doc = manifest(precision, DIGESTS[precision])
    doc["image"]["sha256"] = digest
    doc.update(converter=ROW_CONVERTER, quantization="row-symmetric-rne-fitted-w4-v1",
               row_fit=dict(version=1, corpus_sha256=BALANCE_CORPUS, steps_sha256=ROW_STEPS,
                            source_f32_sha256=DIGESTS["f32"]))
    return doc


def load_manifest(path, verify_image=True):
    """Validate the canonical layout; never follow an arbitrary path from a manifest."""
    path = Path(path)
    with checked_open(path, limit=1024*1024) as f:
        data = read_json(f.read(1024*1024+1))
    spec = data.get("image")
    require(isinstance(spec, dict), "missing image descriptor")
    converter = data.get("converter")
    require(type(converter) is str, "missing converter")
    builder = {BALANCE_CONVERTER: balanced_manifest, ROW_CONVERTER: row_manifest}.get(converter, manifest)
    expected = builder(data.get("precision"), spec.get("sha256"))
    for key, value in expected.items():
        require(key in data and canonical(data[key]) == canonical(value), f"invalid manifest.{key}")
    require(data.keys() == expected.keys(), "unexpected manifest field")
    if verify_image:
        digest = file_digest(path.parent/"weights.bin", spec["bytes"])
        require(digest == spec["sha256"], "image checksum mismatch")
        verify_source(path.parent/"tokenizer.json")
    return expected
