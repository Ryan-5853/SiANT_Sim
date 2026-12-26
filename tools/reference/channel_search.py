#!/usr/bin/env python3
"""Offline selection of power-of-two channel balances. Never fits on the reporting corpus."""
import argparse
import hashlib
import json
import math
from pathlib import Path

import torch
import torch.nn.functional as nnf

from smollm2_quality import Framework
from siant_image import REVISION, read_json, require

ROOT = Path(__file__).resolve().parents[2]
GROUPS = ("qkv", "ffn", "out", "down")
CANDIDATES = (None, .0, .2, .4, .5, .6, .7, .8, 1.)


def batch(framework, sentences):
    encoded = [framework.encode(row) for row in sentences]
    require(all(2 <= len(seq) <= 128 for seq in encoded), "bad calibration sentence")
    lengths = [len(seq)-1 for seq in encoded]
    x = torch.zeros((len(encoded), max(lengths)), dtype=torch.long)
    labels = torch.full_like(x, -1)
    for i, seq in enumerate(encoded):
        x[i, :lengths[i]] = torch.tensor(seq[:-1])
        labels[i, :lengths[i]] = torch.tensor(seq[1:])
    # Strict causality: right padding never precedes a scored token.
    return x, labels, labels >= 0


def groups(layer):
    a, m = layer.self_attn, layer.mlp
    return {
        "qkv": (layer.input_layernorm, [a.q_proj, a.k_proj, a.v_proj]),
        "ffn": (layer.post_attention_layernorm, [m.gate_proj, m.up_proj]),
        "out": (a.v_proj, [a.o_proj]),
        "down": (m.up_proj, [m.down_proj]),
    }


def forward(model, batch):
    x, y, valid = batch
    return model(x, use_cache=False, return_dict=True).logits[valid]


def statistics(framework, data):
    """Gather valid activation and weight peaks before any fake quantization."""
    stats, handles = {}, []
    valid = data[2]
    for i, layer in enumerate(framework.model.model.layers):
        for key, (_, targets) in groups(layer).items():
            w = torch.stack([mod.weight.abs().amax(dim=0) for mod in targets]).amax(dim=0)
            def observe(mod, args, name=f"{i}.{key}", weights=w, shared=key == "out"):
                activation = args[0][valid].abs().amax(dim=0)
                def reduce(x):
                    # A single KV channel drives all three query heads in one group.
                    return x.reshape(3, 3, 64).amax(dim=1).reshape(192) if shared else x
                stats[name] = reduce(activation), reduce(weights)
            handles.append(targets[0].register_forward_pre_hook(observe))
    forward(framework.model, data)
    for h in handles:
        h.remove()
    require(len(stats) == 120, "incomplete calibration")
    return stats


def powers(stats, alphas):
    exponents = {}
    for name, (a, w) in stats.items():
        alpha = alphas[name.split(".")[1]]
        if alpha is None:
            e = torch.zeros_like(a)
        else:
            require(alpha in CANDIDATES, "invalid candidate")
            active = (a > 0) & (w > 0)
            # Centering by an integer leaves all ratios unchanged and keeps the
            # exponent range close to zero. Rounding is ties-to-even.
            score = alpha*a.clamp_min(1e-12).log2()-(1-alpha)*w.clamp_min(1e-12).log2()
            e = torch.where(active, score.round(), 0)
            e = torch.where(active, (e-e.median()).clamp(-12, 12), 0)
        exponents[name] = e.to(torch.int16)
    return exponents


def compensate(model, exponents):
    for i, layer in enumerate(model.model.layers):
        for key, (origin, targets) in groups(layer).items():
            factor = torch.exp2(exponents[f"{i}.{key}"].float())
            origin.weight.div_(factor if origin.weight.ndim == 1 else factor[:, None])
            if key == "out":
                factor = factor.reshape(3, 1, 64).expand(-1, 3, -1).reshape(576)
            for mod in targets:
                mod.weight.mul_(factor[None, :])


def quantize_rows(w, limit):
    scales = w.abs().amax(dim=-1, keepdim=True)/limit
    scales[scales == 0] = 1
    return torch.round(w/scales).clamp(-limit, limit), scales


def fake(model, precision):
    """Proxy only. Exact ordered inference and asset conversion run separately."""
    require(precision in ("w8a8", "w4a8"), "unknown weight format")
    codes, step = quantize_rows(model.model.embed_tokens.weight, 127)
    model.model.embed_tokens.weight.copy_(codes*step)
    for name, mod in model.named_modules():
        if not isinstance(mod, torch.nn.Linear):
            continue
        if name == "lm_head":
            quant, weight_scale = codes, step
        else:
            quant, weight_scale = quantize_rows(mod.weight, 127 if precision == "w8a8" else 7)

        def replacement(x, q=quant, ws=weight_scale):
            act, scale = quantize_rows(x, 127)
            return nnf.linear(act, q)*ws[:, 0]*scale
        mod.forward = replacement


def reset(model, checkpoint):
    for mod in model.modules():
        if isinstance(mod, torch.nn.Linear) and "forward" in mod.__dict__:
            del mod.forward
    model.load_state_dict(checkpoint, strict=True)


def metrics(logits, reference, labels):
    ref = torch.log_softmax(reference.double(), dim=-1)
    values = torch.log_softmax(logits.double(), dim=-1)
    nll = nnf.nll_loss(values, labels, reduction="mean").item()
    return dict(kl=float((ref.exp()*(ref-values)).sum(dim=1).mean()),
                perplexity=math.exp(nll), predictions=len(labels),
                top1=int((logits.argmax(dim=1) == reference.argmax(dim=1)).sum()))


@torch.inference_mode()
def evaluate(source, datafile, dest):
    require(not dest.exists(), "new output directory required")
    corpus = read_json(datafile.read_bytes())
    require(corpus["automatic_bos"] is False and corpus["id"] == "siant-en-channel-balance-v1", "corpus version")
    samples = corpus["calibration"]+corpus["selection"]+corpus["holdout"]
    require(len(samples) == len(set(samples)), "duplicate sentence across splits")
    framework = Framework(source)
    model = framework.model
    saved = {k: v.detach().clone() for k, v in model.state_dict().items()}
    stats = statistics(framework, batch(framework, corpus["calibration"]))
    selection = batch(framework, corpus["selection"])
    labels = selection[1][selection[2]]
    teacher = forward(model, selection)
    dest.mkdir(parents=True)
    result = dict(schema_version=1, revision=REVISION, corpus=corpus["id"], measured_hardware=False,
                  corpus_sha256=hashlib.sha256(datafile.read_bytes()).hexdigest(),
                  criterion="minimum mean KL on selection split, one coordinate at a time",
                  backend="torch eager, fake quantized, CPU proxy", splits={k: len(corpus[k])
                  for k in ("calibration", "selection", "holdout")}, results={})
    for fmt in ("w8a8", "w4a8"):
        tested = {}
        trace = []
        def score(config):
            key = tuple(config[k] for k in GROUPS)
            if key not in tested:
                reset(model, saved)
                compensate(model, powers(stats, config))
                fake(model, fmt)
                measured = metrics(forward(model, selection), teacher, labels)
                trace.append(dict(alphas=dict(config), **measured))
                tested[key] = measured
            return tested[key]
        config = {k: None for k in GROUPS}
        print(fmt, "baseline", score(config), flush=True)
        starts = [{k: a for k in GROUPS} for a in CANDIDATES]
        starts += [dict(config, qkv=v, ffn=v) for v in CANDIDATES[1:]]
        config = min(starts, key=lambda c: score(c)["kl"])
        for _ in range(2):
            previous = config.copy()
            for group in GROUPS:
                series = [dict(config, **{group: a}) for a in CANDIDATES]
                config = min([config]+series, key=lambda c: score(c)["kl"])
                print(fmt, len(trace), config, score(config), flush=True)
            if config == previous:
                break
        reset(model, saved)
        frozen = powers(stats, config)
        compensate(model, frozen)
        original = forward(model, selection)
        require(torch.equal(original, teacher), "balance does not preserve unquantized teacher output")
        data = dict(precision=fmt, revision=REVISION, corpus_sha256=result["corpus_sha256"],
                    schema_version=1, alphas=config, powers={k: v.tolist() for k, v in frozen.items()})
        payload = (json.dumps(data, separators=(",", ":"), sort_keys=True)+"\n").encode("ascii")
        with (dest/(fmt+".json")).open("xb") as fp:
            fp.write(payload)
        result["results"][fmt] = dict(selected=config, proxy=score(config), trials=trace,
                                      balance_sha256=hashlib.sha256(payload).hexdigest(),
                                      unquantized_equal=True)
    (dest/"search.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n", encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--corpus", type=Path, default=ROOT/"configs/models/channel-balance.json")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    evaluate(args.source, args.corpus, args.output)
