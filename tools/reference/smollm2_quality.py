#!/usr/bin/env python3
"""Cross-check converted weights, F32 checkpoints and fixed-prefix quantization quality."""
import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np
import torch
import transformers
from safetensors.torch import load_file
from tokenizers import Tokenizer
from transformers.models.llama.modeling_llama import apply_rotary_pos_emb

from smollm2_cpu import Image, Sequence, checkpoint_report
from siant_image import (CONTEXT, EMBED, REVISION, SOURCES, WEIGHTS, read_json, require,
                         shapes, verify_source)


class Framework:
    """Eager Hugging Face attention from the original tensors. No custom model code."""

    def __init__(self, source):
        for file in SOURCES:
            verify_source(source/file)
        self.tokenizer = Tokenizer.from_file(str(source/"tokenizer.json"))
        cfg = transformers.LlamaConfig(**read_json((source/"config.json").read_bytes()))
        cfg._attn_implementation = "eager"
        model = transformers.LlamaForCausalLM(cfg).eval().float()
        state = load_file(str(source/"model.safetensors"), device="cpu")
        state["lm_head.weight"] = state[EMBED]
        model.load_state_dict(state, strict=True)
        require(model.get_input_embeddings().weight is model.get_output_embeddings().weight,
                "framework weight sharing")
        self.model = model
        self.points = [{} for _ in range(30)]
        self.rotary = None

        def remember_rotary(_module, _args, value):
            self.rotary = value

        def remember(table, field, *, before=False):
            def callback(_module, inputs, output=None):
                arr = inputs[0] if before else output
                table[field] = arr[0] if isinstance(arr, tuple) else arr
            return callback

        model.model.rotary_emb.register_forward_hook(remember_rotary)
        for layer, saved in zip(model.model.layers, self.points, strict=True):
            for field in ("q", "k", "v"):
                getattr(layer.self_attn, field+"_proj").register_forward_hook(remember(saved, field))
            layer.self_attn.o_proj.register_forward_pre_hook(remember(saved, "heads", before=True))
            layer.post_attention_layernorm.register_forward_pre_hook(remember(saved, "h", before=True))
            layer.register_forward_hook(remember(saved, "x"))

    def encode(self, text):
        ids = self.tokenizer.encode(text, add_special_tokens=False).ids
        require(self.tokenizer.decode(ids, skip_special_tokens=False) == text, "tokenizer round trip")
        return ids

    def forward(self, ids):
        with torch.inference_mode():
            out = self.model(torch.tensor([ids]), use_cache=False, return_dict=True)
        return out.logits[0].numpy()

    def checkpoints(self, ids):
        logits = self.forward(ids)
        cos, sin = self.rotary
        layers = []
        for index, p in enumerate(self.points):
            q, k = [p[key].reshape(1, len(ids), -1, 64).transpose(1, 2) for key in ("q", "k")]
            qr, kr = apply_rotary_pos_emb(q, k, cos, sin)
            row = {key: p[key][0].numpy() for key in ("q", "v", "heads", "h", "x")}
            row["q_rope"], row["k"] = [x.transpose(1, 2).reshape(len(ids), -1).numpy() for x in (qr, kr)]
            layers.append(row)
        for pos, token in enumerate(ids):
            yield dict(position=pos, input_id=token, past_after=pos+1, logits=logits[pos],
                       layers=[dict(layer=i, **{k: t[pos] for k, t in row.items()})
                               for i, row in enumerate(layers)])


def weight_check(framework, image, *, fitted=None):
    """Re-derive every row with torch from the source BF16, including rounded scales."""
    state = framework.model.state_dict()
    total = scales = 0
    for key, shape in shapes():
        weight, actual = state[key], image.tensors[key]
        require(list(weight.shape) == shape, f"source shape {key}")
        total += weight.numel()
        if actual.dtype == np.float32:
            require(np.array_equal(weight.numpy(), actual), f"F32 value {key}")
            continue
        limit = 7 if image.precision == "w4a8" and key != EMBED else 127
        for j in range(0, len(weight), 1024):
            block = weight[j:j+1024]
            if fitted is not None and limit == 7:
                scale = fitted[key][j:j+1024]
            else:
                scale = block.abs().amax(dim=1)/limit
                scale[scale == 0] = 1
            codes = torch.round(block/scale[:, None]).clamp(-limit, limit).to(torch.int8)
            require(np.array_equal(scale.numpy(), image.tensors[key+".scale"][j:j+1024]), f"scale {key}")
            require(np.array_equal(codes.numpy(), actual[j:j+1024]), f"quantized codes {key}")
            scales += scale.numel()
    return dict(matched=True, values=total, scales=scales)


def f32_check(framework, image, ids):
    reference = Sequence(image)
    steps = []
    for hf in framework.checkpoints(ids):
        strict = reference.step(hf["input_id"])
        rec = checkpoint_report(hf, strict, image, atol=1e-4, rtol=1e-3)
        steps.append(rec)
    return dict(input_ids=ids, framework="transformers-eager-f32-full-prefix",
                compared_to="ordered-binary32", steps=steps, atol=1e-4, rtol=1e-3,
                elements=sum(s["elements"] for s in steps),
                max_abs_error=max(max(s["max_abs_by_field"].values()) for s in steps),
                numeric_valid=all(s["numeric_valid"] for s in steps),
                first_mismatch=next((s["first_mismatch"] for s in steps if s["first_mismatch"]), None))


def greedy(call, prompt, count):
    out = []
    for _ in range(count):
        choice = int(np.argmax(call(prompt+out)[-1]))
        out.append(choice)
        if choice == 0:
            break
    return out


def probability_metrics(rows, labels):
    x = rows.astype(np.float64)
    x -= x.max(axis=1, keepdims=True)
    logz = np.log(np.exp(x).sum(axis=1))
    return float(np.sum(logz-x[np.arange(len(labels)), labels]))


def quality(framework, image, sequences):
    n = equal = 0
    ref_nll = cand_nll = cosine = error_sum = max_error = 0.0
    data = []
    for ids in sequences:
        require(2 <= len(ids) <= CONTEXT, "invalid corpus row")
        ref = framework.forward(ids[:-1])
        seq = Sequence(image)
        predicted = np.stack([seq.step(token)["logits"] for token in ids[:-1]])
        ref_nll += probability_metrics(ref, ids[1:])
        cand_nll += probability_metrics(predicted, ids[1:])
        a, b = ref.astype(np.float64), predicted.astype(np.float64)
        err = np.abs(a-b)
        denom = np.linalg.norm(a, axis=1)*np.linalg.norm(b, axis=1)
        require(np.all(denom > 0), "zero logits vector")
        cosine += float(np.sum(np.sum(a*b, axis=1)/denom))
        max_error = max(max_error, float(err.max()))
        error_sum += float(err.sum())
        n += len(ref)
        same = int(np.sum(a.argmax(axis=1) == b.argmax(axis=1)))
        equal += same
        data.append(dict(predictions=len(ref), top1_equal=same, max_abs_error=float(err.max())))
    ref_ppl = math.exp(ref_nll/n)
    cand_ppl = math.exp(cand_nll/n)
    return dict(reference="transformers-eager-f32", predictions=n, top1_equal=equal,
                top1_agreement=equal/n, mean_cosine=cosine/n, max_abs_error=max_error,
                mean_abs_error=error_sum/(n*49152), reference_perplexity=ref_ppl,
                perplexity=cand_ppl, perplexity_delta=cand_ppl-ref_ppl, rows=data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, default=Path(__file__).resolve().parents[2]/
                        "configs/models/smollm2-corpus.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(not args.output.exists(), "output must be new")
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    framework = Framework(args.source)
    data = args.corpus.read_bytes()
    corpus = read_json(data)
    prompt = framework.encode(corpus["prompt"])
    require(corpus["automatic_bos"] is False and prompt == corpus["prompt_ids"], "prompt mismatch")
    ids = prompt+corpus["forced_ids"]
    sequences = [framework.encode(text) for text in corpus["samples"]]
    require(bool(sequences), "empty corpus")
    count = corpus["max_new_tokens"]
    out = dict(schema_version=1, revision=REVISION, torch=torch.__version__, numpy=np.__version__,
               transformers=transformers.__version__, corpus=corpus["id"], input_sequences=sequences,
               corpus_sha256=hashlib.sha256(data).hexdigest(), automatic_bos=False,
               prompt_ids=prompt, forced_ids=corpus["forced_ids"], max_new_tokens=count,
               reference_greedy=greedy(framework.forward, prompt, count), measured_hardware=False,
               results={})
    for precision in WEIGHTS:
        image = Image(args.images/precision/"manifest.json")
        require(image.precision == precision, "image directory mismatch")
        require(image.spec["converter"] == "siant-bf16-v1",
                "canonical images required here; use channel_quality.py for balanced variants")
        row = dict(image_sha256=image.spec["image"]["sha256"], weights=weight_check(framework, image))
        if precision == "f32":
            out["source_check"] = f32_check(framework, image, ids)
            print(json.dumps({k: v for k, v in out["source_check"].items() if k != "steps"}), flush=True)
        session = Sequence(image)
        for t in prompt:
            logits = session.step(t)["logits"]
        row["greedy"] = []
        for i in range(count):
            choice = int(np.argmax(logits))
            row["greedy"].append(choice)
            if choice == 0 or i == count-1:
                break
            logits = session.step(choice)["logits"]
        row["generated_text"] = framework.tokenizer.decode(row["greedy"], skip_special_tokens=False)
        row["quality"] = quality(framework, image, sequences)
        out["results"][precision] = row
        print(precision, row["greedy"], row["weights"],
              {k: v for k, v in row["quality"].items() if k != "rows"}, flush=True)
        del session, image
    out["greedy_matches_source"] = out["reference_greedy"] == out["results"]["f32"]["greedy"]
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(out, file, indent=2, allow_nan=False, ensure_ascii=False)
        file.write("\n")
    return 0 if out["source_check"]["numeric_valid"] and out["greedy_matches_source"] else 4


if __name__ == "__main__":
    sys.exit(main())
