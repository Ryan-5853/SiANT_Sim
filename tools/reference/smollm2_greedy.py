#!/usr/bin/env python3
"""Free HF greedy generation and teacher predictions on each run's own prefixes."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/models"))
from siant_image import (BALANCE, CONFIG, CONTEXT, DIGESTS, REVISION, ROW_IMAGE,
                         SOURCES, read_json, require)

PROMPT = [504, 3575, 282, 4649, 314]
LIMIT = CONTEXT-len(PROMPT)+1
EOS = CONFIG["eos_token_id"]
IMAGES = {**{"canonical-"+p: h for p, h in DIGESTS.items()},
          **{"balanced-"+p: row["image_sha256"] for p, row in BALANCE.items()},
          "fitted-w4a8": ROW_IMAGE}


def validate_tokens(ids):
    require(type(ids) is list and 1 <= len(ids) <= LIMIT and
            all(type(i) is int and 0 <= i < CONFIG["vocab_size"] for i in ids), "invalid generated IDs")
    require(EOS not in ids[:-1] and (ids[-1] == EOS or len(ids) == LIMIT), "invalid stopping point")
    return "eos" if ids[-1] == EOS else "max_new_tokens"


def repetition(ids):
    """Shortest period covering at least three full copies at the end, plus any partial copy."""
    for size in range(1, len(ids)//3+1):
        if ids[-3*size:] == ids[-size:]*3:
            count = size*3
            while count < len(ids) and ids[-1-count] == ids[-1-count+size]:
                count += 1
            return dict(period=size, suffix_tokens=count)
    return dict(period=None, suffix_tokens=0)


def describe(ids):
    return dict(generated_ids=ids, generated_count=len(ids), stop_reason=validate_tokens(ids),
                distinct_ids=len(set(ids)), **repetition(ids))


def compare(ids, native, teacher):
    """After paths diverge, compare top-1 only under identical conditioning."""
    validate_tokens(ids)
    validate_tokens(native)
    require(len(teacher) == len(ids) and all(type(i) is int and 0 <= i < CONFIG["vocab_size"]
            for i in teacher), "teacher predictions must cover each generation step")
    common = 0
    for got, expected in zip(ids, native):
        if got != expected:
            break
        common += 1
    if common == min(len(ids), len(native)):
        require(len(ids) == len(native), "one free path ended before divergence")
        first = None
    else:
        first = dict(output_index=common, input_position=len(PROMPT)-1+common,
                     native=native[common], actual=ids[common])
    return dict(**describe(ids), common_prefix=common, first_difference=first,
                teacher_top1_matches=sum(a == b for a, b in zip(ids, teacher, strict=True)))


def compact(directory, key, corpus_sha):
    """Check the two compact reports, without claiming to recompute their raw activations."""
    raw = (directory/key/"context-report.json").read_bytes()
    reference = (directory/key/"full/reference-check.json").read_bytes()
    run, check = read_json(raw), read_json(reference)
    ids = run["generated_ids"]
    stop = validate_tokens(ids)
    validate_tokens(check["generated_ids"])
    inputs = PROMPT+ids[:-1]
    expected = dict(schema_version=1, revision=REVISION, image_sha256=IMAGES[key],
                    precision=key.split("-")[1], prompt_ids=PROMPT, max_new_tokens=LIMIT,
                    generated_ids=ids, numeric_valid=True, differing_binary32=0,
                    elements=len(inputs)*147072, measured_hardware=False)
    for name, doc in (("Full", run), ("reference", check)):
        for field, value in expected.items():
            require(doc[field] == value and type(doc[field]) is type(value), f"{key} {name} {field}")
    require(run["status"] == "OK" and run["sampling"] == "greedy" and type(run["eos_id"]) is int and
            run["eos_id"] == EOS and
            run["position_limit"] == CONTEXT and run["corpus_sha256"] == corpus_sha and
            run["stop_reason"] == stop and run["generated_count"] == len(ids) and
            run["past"] == len(inputs) and run["timing_identical"] is True and
            run["overflow_position_rejected"] == CONTEXT+1, f"{key} generation contract")
    require(check["reference"] == "siant-numpy-ordered-binary32-v1" and
            check["numeric_checked"] is True and check["forced_ids"] == [] and
            check["input_ids"] == inputs and run["validation_sha256"] == check["validation_sha256"] and
            run["reference_sha256"] == sha256(reference).hexdigest(), f"{key} reference binding")
    return ids, dict(context_sha256=sha256(raw).hexdigest(), reference_sha256=run["reference_sha256"],
                     image_sha256=IMAGES[key])


def score_rows(logits):
    import numpy as np

    values = np.ascontiguousarray(logits, dtype="<f4")
    require(values.ndim == 2 and values.shape[1] == CONFIG["vocab_size"] and
            1 <= len(values) <= LIMIT and np.isfinite(values).all(), "invalid teacher logits")
    # argmax resolves exact ties to the smaller ID. Partition only to obtain the gap.
    top = values.argmax(axis=1).tolist()
    best = np.partition(values, -2, axis=1)[:, -2:].astype("f8")
    margins = best[:, 1]-best[:, 0]
    index = int(margins.argmin())
    return dict(logits_sha256=sha256(values).hexdigest(), top1=top, min_gap=float(margins[index]),
                min_gap_index=index, exact_ties=int((margins == 0).sum()))


def run(source, archive):
    import torch
    import transformers
    from smollm2_quality import Framework

    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    raw = (ROOT/"configs/models/smollm2-corpus.json").read_bytes()
    corpus = read_json(raw)
    model = Framework(source)
    require(corpus["automatic_bos"] is False and
            model.encode(corpus["prompt"]) == corpus["prompt_ids"] == PROMPT, "fixed prompt")
    config = transformers.GenerationConfig(
        max_new_tokens=LIMIT, do_sample=False, num_beams=1, use_cache=True, eos_token_id=EOS,
        bos_token_id=CONFIG["bos_token_id"], pad_token_id=EOS, repetition_penalty=1.0, no_repeat_ngram_size=0,
        output_logits=True, return_dict_in_generate=True)
    # Compute a full free run before looking at any simulator-generated token.
    start = torch.tensor([PROMPT])
    with torch.inference_mode():
        result = model.model.generate(input_ids=start, attention_mask=torch.ones_like(start),
                                      generation_config=config)
    path = result.sequences[0].tolist()
    require(path[:len(PROMPT)] == PROMPT, "HF changed the prompt")
    native = path[len(PROMPT):]
    data = describe(native)
    cached = score_rows(torch.cat(result.logits, dim=0).numpy())
    require(cached["top1"] == native, "generated ID is not the unmodified top-1")
    del result

    def forecast(ids):
        # Token t is predicted at input position len(prompt)-1+t. Never feed back the last ID.
        return score_rows(model.forward(PROMPT+ids[:-1])[len(PROMPT)-1:])

    teacher = forecast(native)
    matches = sum(a == b for a, b in zip(native, teacher["top1"], strict=True))
    report = dict(schema_version=1, kind="smollm2-greedy-teacher", revision=REVISION,
                  weights_sha256=SOURCES["model.safetensors"][1], corpus_sha256=sha256(raw).hexdigest(),
                  torch=torch.__version__, transformers=transformers.__version__, cpu_threads=1,
                  prompt_ids=PROMPT, automatic_bos=False, max_new_tokens=LIMIT, eos_id=EOS,
                  use_cache=True, repetition_penalty=1.0, no_repeat_ngram_size=0, do_sample=False,
                  attention="eager", dtype="float32", measured_hardware=False,
                  native=dict(**data, cached=cached, uncached=teacher, cache_top1_matches=matches),
                  runs={})
    print("native", len(native), data["distinct_ids"], data["period"], data["suffix_tokens"],
          matches, cached["min_gap"], flush=True)
    if archive is not None:
        for key in IMAGES:
            ids, binding = compact(archive, key, report["corpus_sha256"])
            guesses = teacher if ids == native else forecast(ids)
            row = compare(ids, native, guesses["top1"])
            report["runs"][key] = dict(**binding, **row, teacher=guesses)
            print(key, row["common_prefix"], row["teacher_top1_matches"], flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--greedy", type=Path, help="six completed context_limit --greedy directories")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(not args.output.exists(), "output must be new")
    result = json.dumps(run(args.source, args.greedy), indent=2, allow_nan=False)+"\n"
    with args.output.open("x", encoding="utf-8") as file:
        file.write(result)


if __name__ == "__main__":
    main()
