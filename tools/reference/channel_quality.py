#!/usr/bin/env python3
"""Evaluate a frozen SmolLM2 channel balance against original weights on disjoint held-out text."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import torch

from channel_search import compensate, reset
from smollm2_cpu import Image, Sequence
from smollm2_quality import Framework, quality, weight_check
from siant_image import (BALANCE, BALANCE_CONVERTER, BALANCE_CORPUS, DIGESTS, REVISION,
                         checked_open, read_json, require)

ROOT = Path(__file__).resolve().parents[2]


def predict(image, prompt, length):
    runner = Sequence(image)
    for token in prompt:
        out = runner.step(token)
    labels = []
    for i in range(length):
        best = int(np.argmax(out["logits"]))
        labels.append(best)
        if best == 0 or i+1 == length:
            break
        out = runner.step(best)
    return labels


@torch.inference_mode()
def prove(framework, path, modified, calibration, prompt):
    fmt = modified.precision
    with checked_open(path, limit=1 << 20) as fp:
        powers = fp.read()
    require(hashlib.sha256(powers).hexdigest() == BALANCE[fmt]["powers_sha256"], "wrong channel table")
    frozen = read_json(powers)
    require(frozen["corpus_sha256"] == BALANCE_CORPUS and frozen["precision"] == fmt, "balance provenance")
    saved = {k: v.clone() for k, v in framework.model.state_dict().items()}
    expected = framework.forward(prompt)
    compensate(framework.model, {k: torch.tensor(v) for k, v in frozen["powers"].items()})
    require(np.array_equal(expected.view("u4"), framework.forward(prompt).view("u4")), "F32 output changed")
    check = weight_check(framework, modified)
    reset(framework.model, saved)
    return dict(official_source=check, unquantized_binary32_equal=True,
                powers_sha256=BALANCE[fmt]["powers_sha256"], alphas=frozen["alphas"],
                calibration_rows=len(calibration["calibration"]), selection_rows=len(calibration["selection"]))


def run(source, canonical, balanced, powers, precision, output):
    require(not output.exists(), "select a new output")
    original = Image(canonical/precision/"manifest.json")
    alternative = Image(balanced/precision/"manifest.json")
    require(original.spec["image"]["sha256"] == DIGESTS[precision]
            and alternative.spec["converter"] == BALANCE_CONVERTER
            and alternative.spec["image"]["bytes"] == original.spec["image"]["bytes"], "unmatched pair")
    framework = Framework(source)
    fixed = (ROOT/"configs/models/smollm2-corpus.json").read_bytes()
    additional = (ROOT/"configs/models/channel-balance.json").read_bytes()
    require(hashlib.sha256(additional).hexdigest() == BALANCE_CORPUS, "wrong corpus")
    a, b = read_json(fixed), read_json(additional)
    samples = a["samples"]+b["calibration"]+b["selection"]+b["holdout"]
    tokenized = {tuple(framework.encode(s)) for s in samples}
    require(len(tokenized) == len(samples), "corpus split overlap")
    prompt = a["prompt_ids"]
    check = prove(framework, powers/(precision+".json"), alternative, b, prompt+a["forced_ids"])
    report = dict(schema_version=1, kind="smollm2-channel-comparison", revision=REVISION, precision=precision,
                  measured_hardware=False, prompt_ids=prompt, proof=check, splits=[], greedy={},
                  baseline_sha256=original.spec["image"]["sha256"],
                  alternative_sha256=alternative.spec["image"]["sha256"],
                  weight_bytes=alternative.spec["image"]["bytes"])
    for label, item in (("baseline", original), ("balanced", alternative)):
        ids = predict(item, prompt, a["max_new_tokens"])
        report["greedy"][label] = dict(ids=ids, text=framework.tokenizer.decode(ids, skip_special_tokens=False))
    for key, content, corpus in (("samples", fixed, a), ("holdout", additional, b)):
        sequences = [framework.encode(t) for t in corpus[key]]
        result = dict(corpus=corpus["id"], split=key, sha256=hashlib.sha256(content).hexdigest(),
                      sentences=len(sequences), token_ids=sequences)
        for label, image in (("baseline", original), ("balanced", alternative)):
            stats = quality(framework, image, sequences)
            print(precision, key, label, {k: v for k, v in stats.items() if k != "rows"}, flush=True)
            result[label] = stats
        require(result["balanced"]["reference_perplexity"] == result["baseline"]["reference_perplexity"],
                "different reference logits")
        report["splits"].append(result)
    with output.open("x", encoding="utf-8") as fp:
        json.dump(report, fp, indent=2, allow_nan=False)
        fp.write("\n")
    print(report["greedy"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("source", "canonical", "balanced", "powers", "output"):
        p.add_argument("--"+opt, type=Path, required=True)
    p.add_argument("--precision", choices=tuple(BALANCE), required=True)
    args = p.parse_args()
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    run(**vars(args))
