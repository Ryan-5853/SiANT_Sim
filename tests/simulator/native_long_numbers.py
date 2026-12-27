#!/usr/bin/env python3
"""D5 numerical edge cases and optional direct witnesses from raw Llama layers."""
import argparse
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/reference"))
sys.path.insert(0, str(ROOT/"tools/models"))
from siant_image import EMBED, SOURCES, require, verify_source


def refused(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError("expected rejection")


def synthetic():
    import smollm2_long as audit

    step = dict(input_id=1, position=0, layers=[dict(producer_batch=i) for i in range(30)])
    values = np.zeros(147072, dtype="<f4")
    copy = values.copy()
    copy[0] = -0.0
    copy[1] = np.float32(0.0001)
    copy[2] = np.nextafter(copy[1], np.float32(np.inf))
    copy[-1] = -0.001
    check = audit.Audit("uncached")
    mask = check.add(values, copy, step)
    row = check.steps[0]
    require(np.flatnonzero(mask).tolist() == [2, 147071] and row["differing_binary32"] == 4 and
            row["first"]["index"] == 2 and row["first"]["field"] == "q" and
            row["worst"]["field"] == "logits" and row["worst"]["index"] == 49151,
            "one ULP on either side of tolerance, signed zero or last logit")
    require(row["ordered"]["top1"] == 0 and row["ordered"]["top2"] == 1 and
            row["ordered"]["gap"] == 0, "ambiguous tie handling")
    refused(lambda: audit.separation(row["first"]))
    require(check.witness["gap"] > 0, "missing disjoint intervals")
    cached = audit.Audit("cached")
    refused(lambda: cached.add(values, copy, step))
    cached.add(values, copy[:97920], step)
    require(cached.steps[0]["native"] is None and
            "logits" not in cached.steps[0]["outside_by_field"], "invented logits")
    for bad in (float("nan"), float("inf"), -float("inf")):
        copy[42] = bad
        refused(lambda: audit.Audit("uncached").add(values, copy, step))
    # Decode a monotone synthetic vector using only the firmware's head order.
    ramp = np.arange(147072, dtype="<f4")
    encoded = np.frombuffer(audit.firmware_bytes(ramp), dtype="<f4")
    for layer in (0, 29):
        start = 3264*layer+1152
        for head in range(3):
            for kv in range(2):
                a, b = start+128*head+64*kv, start+192*kv+64*head
                require(np.array_equal(encoded[a:a+64], ramp[b:b+64]), "KV order")
    print("synthetic tolerance, tie, signed-zero, omitted score, nonfinite and KV controls passed")


def archived(path, position, layer, field, index, expected):
    """Stream original bytes. Do not use the simulator's reader or its reference parser."""
    digest = sha256()
    value = None
    with path.open("rb") as stream:
        for p, line in enumerate(stream):
            digest.update(line)
            if p != position:
                continue
            text = line.removeprefix(b'{"steps":[').decode("utf-8")
            row, _ = json.JSONDecoder().raw_decode(text)
            require(row["position"] == p and row["layers"][layer]["layer"] == layer, "archive position")
            value = struct.unpack("<f", struct.pack("<f", row["layers"][layer][field][index]))[0]
    require(digest.hexdigest() == expected and value is not None, "archive checksum")
    return value


def witness(ordered, observed, target):
    a, b = Fraction(ordered), Fraction(observed)
    gap = abs(a-b)-Fraction(1, 5000)-(abs(a)+abs(b))/1000
    require(gap == target and gap > 0, "witness mismatch")
    print(ordered, observed, "exact interval separation", gap)


def raw_model(source, runs):
    # Independent of Framework.checkpoints and Audit. Read the two residual
    # coordinates directly, and let Transformers generate without any ID replay.
    import torch
    import transformers
    from safetensors.torch import load_file

    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    require(torch.__version__ == "2.8.0+cpu" and transformers.__version__ == "4.52.4", "framework version")
    for name in SOURCES:
        verify_source(source/name)
    cfg = transformers.LlamaConfig(**json.loads((source/"config.json").read_bytes()))
    cfg._attn_implementation = "eager"
    model = transformers.LlamaForCausalLM(cfg).eval().float()
    state = load_file(str(source/"model.safetensors"), device="cpu")
    state["lm_head.weight"] = state[EMBED]
    model.load_state_dict(state, strict=True)
    del state
    prompt = [504,3575,282,4649,314]
    captured = []
    offset = 0

    def residual(_module, inputs):
        nonlocal offset
        rows = inputs[0][0]
        if offset <= 37 < offset+len(rows):
            captured.append(float(rows[37-offset, 199]))
        offset += len(rows)

    handle = model.model.layers[28].post_attention_layernorm.register_forward_pre_hook(residual)
    cfg = transformers.GenerationConfig(
        max_new_tokens=508, do_sample=False, num_beams=1, use_cache=True, eos_token_id=0,
        bos_token_id=0, pad_token_id=0, repetition_penalty=1.0, no_repeat_ngram_size=0,
        output_logits=True, return_dict_in_generate=True)
    with torch.inference_mode():
        tokens = torch.tensor([prompt])
        generated = model.generate(input_ids=tokens, attention_mask=torch.ones_like(tokens), generation_config=cfg)
        ids = generated.sequences[:, :-1]
        require(offset == 512 and len(captured) == 1 and sha256(torch.cat(generated.logits).numpy()).hexdigest()
                == "92cd1521038088ce38857499f7856fc480c3a4982c95c2ad22a39bbc0af8b226", "cached scores")
        offset = 0
        logits = model(ids, use_cache=False, return_dict=True).logits[0, 4:].numpy()
        require(offset == 512 and len(captured) == 2 and sha256(logits).hexdigest() ==
                "e100cc1eb65c991a47d50b6904db9efbcc525fa1df1a952fda57daa52da9ebcf", "uncached scores")
    handle.remove()
    ordered = archived(runs/"53155b3/greedy/canonical-f32/full/validation.json", 37, 28, "h", 199,
                       "287115790e54351485044145e9fcc526bd31b12bbe4e75b7dfa3081548be8a18")
    witness(ordered, captured[0], Fraction(31730349, 83886080000))
    witness(ordered, captured[1], Fraction(43368699, 83886080000))
    torch.set_num_threads(2)
    last = []

    def residual_x(_module, _args, returned):
        last.append(float(returned[0][0, 0, 240]))

    handle = model.model.layers[29].register_forward_hook(residual_x)
    with torch.inference_mode():
        model(torch.tensor([prompt+[7042,30]]), use_cache=False, return_dict=True)
    handle.remove()
    ordered = archived(runs/"d4273f8/canonical/f32-forced/run/validation.json", 0, 29, "x", 240,
                       "6854a1b54a6f460283c4b338d2f7e109d7dc1958ccc2dd459cde492a110431c0")
    witness(ordered, last[0], Fraction(75891, 20971520000))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    if bool(args.source) != bool(args.runs):
        parser.error("supply both --source and --runs or neither")
    synthetic()
    if args.runs:
        raw_model(args.source, args.runs)


if __name__ == "__main__":
    main()
