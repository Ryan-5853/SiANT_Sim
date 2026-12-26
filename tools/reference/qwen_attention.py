#!/usr/bin/env python3
"""Build isolated, CPU-only Qwen3.5 attention fixtures from pinned public weights."""
import argparse
from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"models"))
from siant_image import checked_open, file_digest, read_json, require

MODEL = "Qwen/Qwen3.5-0.8B"
REV = "2fc06364715b967f1860aea9cf38778875588b17"
WEIGHT = "model.safetensors-00001-of-00001.safetensors"
INDEX = "model.safetensors.index.json"
PINS = {
    "config.json": (2907, "b90b86f35c8e6925ef74ee04d0e758f0a845c83a42089ad82bbaa948de9b4204"),
    "tokenizer.json": (12807982, "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42"),
    INDEX: (50900, "d8a08838a613b025eb7952ed9db11696213e57e76a375661ef5c12f9dd5dcf4e"),
    WEIGHT: (1746942600, "04b1c301231dd422b8860db31311ab2721511346a32cb1e079c4c4e5f1fe4696"),
}
MODULE_DIGEST = "159e92f43efef4d8a7ec57c2ec1906387ef9e8d6c5e12878de957aa802ccc751"
PREFIX = "model.language_model."
PROMPT = "A small gear turns the larger wheel."
TOKENS = [32, 2526, 14034, 10263, 279, 7875, 12899, 13]


def verify(root):
    for name, (size, sha) in PINS.items():
        require(file_digest(root/name, size) == sha, f"source revision mismatch: {name}")


def fetch(dst):
    """Explicit fetch only. Fixed filenames, fixed revision and only passive data files."""
    require(not os.path.lexists(dst), "choose a new source directory")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dst.parent) as staging:
        root = Path(staging)/"source"
        root.mkdir()
        for name, (size, _) in PINS.items():
            url = f"https://huggingface.co/{MODEL}/resolve/{REV}/{name}"
            with urllib.request.urlopen(url, timeout=180) as inp, (root/name).open("xb") as out:
                require(urllib.parse.urlsplit(inp.geturl()).scheme == "https", "insecure redirect")
                remaining = size
                while remaining:
                    chunk = inp.read(min(1 << 20, remaining))
                    require(chunk, "truncated asset")
                    out.write(chunk)
                    remaining -= len(chunk)
                require(not inp.read(1), "oversized asset")
        verify(root)
        root.rename(dst)


def publish(out, tensors):
    table, h = [], hashlib.sha256()
    with out.open("xb") as f:
        for key, value in tensors.items():
            array = value.detach().contiguous().cpu().numpy().astype("<f4", copy=False)
            raw = array.tobytes()
            table.append(dict(name=key, shape=list(array.shape), dtype="f32", offset=f.tell(), bytes=len(raw)))
            f.write(raw)
            h.update(raw)
    return table, dict(file=out.name, sha256=h.hexdigest(), bytes=out.stat().st_size)


def run(root, dst, decoder=False):
    import safetensors
    from safetensors import safe_open
    import tokenizers
    import torch
    import transformers
    from transformers.models.qwen3_5 import modeling_qwen3_5 as q

    verify(root)
    require((torch.__version__, transformers.__version__, tokenizers.__version__, safetensors.__version__) ==
            ("2.8.0+cpu", "5.4.0", "0.22.2", "0.7.0"), "use qwen-requirements.txt on CPU")
    require(hashlib.sha256(Path(q.__file__).read_bytes()).hexdigest() == MODULE_DIGEST,
            "unexpected reference implementation")
    cfg = read_json((root/"config.json").read_bytes())["text_config"]
    index = read_json((root/INDEX).read_bytes())["weight_map"]
    require(cfg["layer_types"] == (["linear_attention"]*3+["full_attention"])*6,
            "unrecognized text architecture")
    # Instantiate only the first four original decoder layers. A reduced layer count
    # tells DynamicCache which layer owns the last recurrent state of this prefix.
    count = 24 if decoder else 4
    cfg.update(num_hidden_layers=count, layer_types=cfg["layer_types"][:count])
    config = q.Qwen3_5TextConfig(**cfg)
    config._attn_implementation = "eager"
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    tokenizer = tokenizers.Tokenizer.from_file(str(root/"tokenizer.json"))
    require(tokenizer.encode(PROMPT, add_special_tokens=False).ids == TOKENS and
            tokenizer.decode(TOKENS) == PROMPT, "token fixture mismatch")
    layers, tracks = [], {}
    with safe_open(root/WEIGHT, framework="pt", device="cpu") as weights:
        require(set(weights.keys()) == set(index) and all(v == WEIGHT for v in index.values()), "index mismatch")
        embed = weights.get_slice(PREFIX+"embed_tokens.weight")
        x0 = torch.cat([embed[t:t+1] for t in TOKENS], dim=0).float()[None]
        if decoder:
            require(config.tie_word_embeddings, "expected a tied language model head")
            final = q.Qwen3_5RMSNorm(config.hidden_size, eps=config.rms_norm_eps).float().eval()
            final.load_state_dict({"weight": weights.get_tensor(PREFIX+"norm.weight")})
            matrix = weights.get_tensor(PREFIX+"embed_tokens.weight").float()
            require(tuple(matrix.shape) == (248320, 1024), "unexpected embedding")
        for i in range(count):
            prefix = f"{PREFIX}layers.{i}."
            layer = q.Qwen3_5DecoderLayer(config, i).float().eval()
            layer.load_state_dict({k[len(prefix):]: weights.get_tensor(k) for k in weights.keys()
                                   if k.startswith(prefix)}, strict=True)
            layers.append(layer)
            if not decoder and i not in (0, 3):
                continue
            data = tracks[i] = defaultdict(list)
            linear = cfg["layer_types"][i] == "linear_attention"
            attn, proj = (layer.linear_attn, layer.linear_attn.out_proj) if linear else (
                layer.self_attn, layer.self_attn.o_proj)

            def inputs(mod, args, kwargs, data=data):
                data["hidden_states"].append(kwargs["hidden_states"][0].clone())

            def outputs(mod, args, result, data=data):
                data["expected_heads"].append(args[0][0].clone())
                data["expected"].append(result[0].clone())

            attn.register_forward_pre_hook(inputs, with_kwargs=True)
            proj.register_forward_hook(outputs)
            if decoder:
                def norm_io(mod, args, result, data=data):
                    data["expected_residual"].append(args[0][0].clone())
                    data["expected_post_norm"].append(result[0].clone())

                def product(mod, args, data=data):
                    data["expected_product"].append(args[0][0].clone())

                layer.post_attention_layernorm.register_forward_hook(norm_io)
                layer.mlp.down_proj.register_forward_pre_hook(product)

    rotary = q.Qwen3_5TextRotaryEmbedding(config)

    norm_outputs, logits = [], []

    def execute(x, start, cache):
        length = x.shape[1]
        ids = torch.arange(start, start+length).reshape(1, length)
        rope = rotary(x, ids)
        # The unpadded linear mixer sees all input. In incremental mode all full
        # attention keys in the cache and the current key are visible to this query.
        mask = None
        if length > 1:
            mask = torch.full((1, 1, length, length), torch.finfo(torch.float32).min).triu(1)
        for i, layer in enumerate(layers):
            if decoder:
                tracks[i]["input"].append(x[0].clone())
            full = cfg["layer_types"][i] == "full_attention"
            x = layer(x, position_embeddings=rope, attention_mask=mask if full else None,
                      position_ids=ids, past_key_values=cache)
            if decoder:
                tracks[i]["expected_output"].append(x[0].clone())
        if decoder:
            norm_outputs.append(final(x)[0])
            logits.append(torch.nn.functional.linear(norm_outputs[-1], matrix))
        return x

    with torch.inference_mode():
        batch = execute(x0, 0, None)
        cache = q.Qwen3_5DynamicCache(config)
        stepped = torch.cat([execute(x0[:, i:i+1], i, cache) for i in range(len(TOKENS))], dim=1)
    require(cache.get_seq_length() == len(TOKENS), "incomplete full attention cache")
    layers_delta = float((batch-stepped).abs().max())
    print(f"eager prefill vs cached recurrence, max difference after {count} decoder layers", layers_delta)
    require(math.isfinite(layers_delta), "nonfinite trace")
    dst.mkdir(parents=True)
    if decoder:
        tracks[24] = {"expected_norm": norm_outputs, "expected_logits": logits}
    for i, points in tracks.items():
        head = i == 24
        out = dst/("head" if head else f"layer-{i}")
        out.mkdir()
        kind = "lm_head" if head else cfg["layer_types"][i]
        if head:
            tensors = {"model.embed_tokens.weight": matrix, "model.norm.weight": final.weight}
        else:
            prefix = "" if decoder else ("linear_attn." if i == 0 else "self_attn.")
            tensors = {k: v for k, v in layers[i].state_dict().items() if k.startswith(prefix)}
        differences = {}
        for key, values in points.items():
            require(len(values) == 1+len(TOKENS), "missing attention hook")
            eager, recurrent = values[0], torch.cat(values[1:], dim=0)
            width = {"expected_heads": 2048, "expected_product": 3584, "expected_logits": 248320}.get(key, 1024)
            require(eager.shape == recurrent.shape == (len(TOKENS), width),
                    f"unexpected shape {key}")
            require(torch.isfinite(eager).all() and torch.isfinite(recurrent).all(), "nonfinite checkpoint")
            differences[key] = dict(max_abs_error=float((eager-recurrent).abs().max()),
                                    outside_tolerance=int((~torch.isclose(eager, recurrent, atol=1e-4,
                                                                           rtol=1e-3)).sum()))
            tensors[key] = eager
        table, image = publish(out/("head.bin" if head else "layer.bin" if decoder else "attention.bin"), tensors)
        oracle = dict(torch=torch.__version__, transformers=transformers.__version__,
                      safetensors=safetensors.__version__, tokenizers=tokenizers.__version__,
                      source_sha256=PINS[WEIGHT][1], implementation_sha256=MODULE_DIGEST, prompt=PROMPT,
                      token_ids=TOKENS, mode="cpu-eager-f32-prefix", reference="full causal prefix",
                      hidden_states="after input_layernorm", expected_heads="before output projection",
                      expected="after output projection, before residual", cache_delta=differences,
                      measured_hardware=False, deployed=False)
        oracle["decoder_cache_max_abs" if decoder else "four_layer_cache_max_abs"] = layers_delta
        if head:
            oracle.update(greedy=logits[0].argmax(dim=1).tolist(),
                          greedy_cached=torch.cat(logits[1:]).argmax(dim=1).tolist())
            print("forced-prefix top1", oracle["greedy"], oracle["greedy_cached"])
        doc = dict(schema_version="0.1", model_id=MODEL, revision=REV, layer_index=i,
                   layer_type=kind, positions=len(TOKENS), byte_order="little",
                   image=image, tensors=table, oracle=oracle)
        (out/"manifest.json").write_text(json.dumps(doc, indent=2, allow_nan=False)+"\n", encoding="utf-8")
        print(i, image, differences, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("fetch").add_argument("--output", required=True, type=Path)
    generate = actions.add_parser("export")
    generate.add_argument("--source", required=True, type=Path)
    generate.add_argument("--output", required=True, type=Path)
    generate.add_argument("--decoder", action="store_true", help="all text layers with tied vocabulary head")
    args = parser.parse_args()
    if args.action == "fetch":
        fetch(args.output)
    else:
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        require(not os.path.lexists(args.output), "choose a new output directory")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=args.output.parent) as staging:
            result = Path(staging)/"result"
            run(args.source, result, args.decoder)
            result.rename(args.output)
