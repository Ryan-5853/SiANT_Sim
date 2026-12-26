#!/usr/bin/env python3
"""Verify all offline W4 scales against source activations before evaluating either reporting split."""
import argparse
import hashlib
import json
from pathlib import Path

import torch

from channel_quality import predict
from row_search import ROOT, TRIALS, Framework, batch, collect, projections, select, setup
from siant_image import (BALANCE_CORPUS, DIGESTS, REVISION, ROW_CONVERTER, ROW_IMAGE, ROW_STEPS,
                         checked_open, read_json, require)
from smollm2_cpu import Image
from smollm2_quality import quality, weight_check


def frozen(search):
    with checked_open(search/"search.json", limit=1 << 20) as fp:
        raw = fp.read()
    doc = read_json(raw)
    require(hashlib.sha256(raw).hexdigest() == "484a98aa40cc233d5ca3be5564c4343979d9dc7eadba64f1c41ff00fbdaf49b2"
            and doc["revision"] == REVISION and doc["corpus_sha256"] == BALANCE_CORPUS, "wrong scale study")
    best = min(doc["trials"], key=lambda record: record["kl"])
    params = best["power"], best["minimum_numerator"], best["iterations"]
    require(best == doc["best"] and best["table_sha256"] == ROW_STEPS and
            len(doc["trials"]) == len(TRIALS) and params == (1, 16, 3), "wrong scale selection")
    return params


@torch.inference_mode()
def verify(framework, image, search, calibration):
    params = frozen(search)
    observations = collect(framework.model, batch(framework, calibration))
    weights = framework.model.state_dict()
    table = {}
    with checked_open(search/"steps.f32", limit=1 << 20) as fd:
        steps = fd.read()
    require(hashlib.sha256(steps).hexdigest() == ROW_STEPS, "different scale table")
    index = 0
    for key, _ in projections():
        _, scale = select(weights[key], observations[key], params)
        table[key] = scale.flatten()
        count = 4*scale.numel()
        require(steps[index:index+count] == scale.numpy().astype("<f4", copy=False).tobytes(),
                "could not reproduce "+key)
        index += count
    require(index == len(steps), "trailing calibration bytes")
    return dict(steps_sha256=ROW_STEPS, scale_count=index//4, official_source=weight_check(
        framework, image, fitted=table), power=params[0], minimum_numerator=params[1], iterations=params[2])


def run(source, canonical, fitted, output):
    require(not output.exists(), "select a new file")
    images = {"baseline": Image(canonical/"w4a8/manifest.json"), "fitted": Image(fitted/"w4a8/manifest.json")}
    original, candidate = images.values()
    require(original.spec["image"]["sha256"] == DIGESTS["w4a8"] and
            candidate.spec["converter"] == ROW_CONVERTER and candidate.spec["image"]["sha256"] == ROW_IMAGE and
            candidate.spec["tensors"] == original.spec["tensors"], "different model or layout")
    framework = Framework(source)
    raw = (ROOT/"configs/models/channel-balance.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == BALANCE_CORPUS, "changed calibration")
    corpus = read_json(raw)
    proof = verify(framework, candidate, fitted/"search", corpus["calibration"])
    fixed = (ROOT/"configs/models/smollm2-corpus.json").read_bytes()
    first = read_json(fixed)
    all_text = first["samples"]+corpus["calibration"]+corpus["selection"]+corpus["holdout"]
    require(len({tuple(framework.encode(t)) for t in all_text}) == len(all_text), "overlapping data")
    prompt = first["prompt_ids"]
    doc = dict(schema_version=1, kind="smollm2-row-comparison", revision=REVISION, precision="w4a8",
               measured_hardware=False, prompt_ids=prompt, proof=proof, splits=[], greedy={},
               baseline_sha256=DIGESTS["w4a8"], alternative_sha256=ROW_IMAGE,
               weight_bytes=candidate.spec["image"]["bytes"])
    print(json.dumps(proof), flush=True)
    for label, image in images.items():
        ids = predict(image, prompt, first["max_new_tokens"])
        doc["greedy"][label] = dict(ids=ids, text=framework.tokenizer.decode(ids, skip_special_tokens=False))
    for name, content, data in (("samples", fixed, first), ("holdout", raw, corpus)):
        seq = [framework.encode(t) for t in data[name]]
        entry = dict(corpus=data["id"], split=name, sha256=hashlib.sha256(content).hexdigest(),
                     sentences=len(seq), token_ids=seq)
        for label, image in images.items():
            result = quality(framework, image, seq)
            print(name, label, {k: v for k, v in result.items() if k != "rows"}, flush=True)
            entry[label] = result
        require(entry["baseline"]["reference_perplexity"] == entry["fitted"]["reference_perplexity"],
                "different reference")
        doc["splits"].append(entry)
    with output.open("x", encoding="utf-8") as fp:
        json.dump(doc, fp, indent=2, allow_nan=False)
        fp.write("\n")
    print(doc["greedy"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for opt in ("source", "canonical", "fitted", "output"):
        p.add_argument("--"+opt, type=Path, required=True)
    setup()
    run(**vars(p.parse_args()))
