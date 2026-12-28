#!/usr/bin/env python3
"""Replay frozen SmolLM2 quality scores. Keep only hashes and reduction statistics."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import torch
import transformers
import tokenizers
from safetensors.torch import load_file
from transformers.models.llama import modeling_llama as llama

sys.path.insert(0, str(Path(__file__).resolve().parent))
import quality_audit_assets as lock
from quality_audit_assets import ROOT, PROMPT, VOCAB, need

sys.path.insert(0, str(ROOT/"tools/reference"))
import channel_quality
import row_quality
from smollm2_cpu import Image, Sequence
from smollm2_quality import Framework, f32_check, greedy, weight_check
from siant_image import EMBED, SOURCES


def teachers(source):
    # Framework verifies all six original source files. The second model has no
    # hooks or converted image dependencies. Compare all returned logit bytes.
    observed = Framework(source)
    cfg = llama.LlamaConfig.from_json_file(str(source/"config.json"))
    cfg._attn_implementation = "eager"
    native = llama.LlamaForCausalLM(cfg).eval().float()
    state = load_file(str(source/"model.safetensors"), device="cpu")
    state["lm_head.weight"] = state[EMBED]
    native.load_state_dict(state, strict=True)
    need(native.get_input_embeddings().weight is native.get_output_embeddings().weight and
         native.config._attn_implementation == observed.model.config._attn_implementation == "eager",
         "expected shared weights and native eager")
    return observed, native


def load_images(models):
    images = {}
    for name, path in lock.IMAGES.items():
        filename = models/path/"manifest.json"
        lock.locked(filename, lock.MANIFESTS[name], 8 << 20)
        image = Image(filename)
        need(image.spec["image"]["sha256"] == lock.WEIGHTS[name], "unexpected image "+name)
        images[name] = image
    return images


def split_ids(framework):
    fixed, extra = [json.loads(lock.locked(ROOT/"configs/models"/p, h)) for p, h in lock.CORPORA.items()]
    need(fixed["automatic_bos"] is extra["automatic_bos"] is False and
         fixed["prompt_ids"] == framework.encode(fixed["prompt"]) == PROMPT, "automatic prefix")
    texts = dict(samples=fixed["samples"], **{k: extra[k] for k in ("calibration", "selection", "holdout")})
    ids = {k: [framework.encode(s) for s in group] for k, group in texts.items()}
    rows = [tuple(r) for group in ids.values() for r in group]
    need(len(set(rows)) == len(rows) == 68, "overlapping tokenized sentences")
    need(all(2 <= len(r) <= 128 for r in rows), "sentence length")
    for split, size, positions in (("samples", 8, 74), ("holdout", 24, 284),
                                   ("selection", 12, 129), ("calibration", 24, 306)):
        need(len(ids[split]) == size and sum(len(x)-1 for x in ids[split]) == positions,
             "changed split "+split)
    return ids, extra


def proofs(models, framework, images, extra, old):
    for path, digest in lock.TABLES.items():
        lock.locked(models/path, digest)
    original = old["canonical"]
    checked = {}
    for key, label in (("f32", "f32"), ("w8", "w8a8"), ("w4", "w4a8")):
        checked[key] = weight_check(framework, images[key])
        need(checked[key] == original["results"][label]["weights"], "source weight mismatch")
    strict = f32_check(framework, images["f32"], PROMPT+[7042, 30])
    need(strict == original["source_check"] and strict["numeric_valid"] is False,
         "fixed native F32 control changed")
    need(greedy(framework.forward, PROMPT, 4) == original["reference_greedy"], "native greedy changed")
    for key in ("channel8", "channel4"):
        fmt = images[key].precision
        checked[key] = channel_quality.prove(framework, models/lock.CHANNEL/"search"/(fmt+".json"),
                                            images[key], extra, PROMPT+[7042, 30])
        need(checked[key] == old[key]["proof"], "channel proof")
    # The legacy fitted-row search and its quality report used four intra-op
    # threads. Retain that contract only for its original scale and score replay.
    torch.set_num_threads(4)
    checked["row4"] = row_quality.verify(framework, images["row4"], models/lock.ROW/"search",
                                         extra["calibration"])
    need(checked["row4"] == old["row4"]["proof"], "row scale proof")
    torch.set_num_threads(2)
    choices = {k: channel_quality.predict(image, PROMPT, 4) for k, image in images.items()}
    return checked, choices, strict


def describe(scores, labels):
    need(scores.shape == (len(labels), VOCAB) and scores.dtype == np.float32 and
         np.isfinite(scores).all(), "finite F32 logits required")
    scaled = scores.astype(np.float64)
    scaled -= scaled.max(axis=1)[:, None]
    nll = np.log(np.exp(scaled).sum(axis=1)) - scaled[np.arange(len(labels)), labels]
    return dict(logits_sha256=sha256(scores.tobytes()).hexdigest(),
                steps=[dict(label=label, top1=int(row.argmax()), nll=float(loss),
                            logits_sha256=sha256(row.tobytes()).hexdigest())
                       for row, label, loss in zip(scores, labels, nll, strict=True)],
                nll_sum=float(nll.sum()))


def deviations(reference, candidate):
    a, b = reference.astype(np.float64), candidate.astype(np.float64)
    err = np.abs(a-b)
    norms = np.sqrt((a*a).sum(axis=1))*np.sqrt((b*b).sum(axis=1))
    need(np.all(norms > 0), "zero score vector")
    cos = (a*b).sum(axis=1)/norms
    return dict(abs_sum=float(err.sum()), max_abs_error=float(err.max()),
                cosine_sum=float(cos.sum()), cosine=cos.tolist())


def student(image, inputs):
    seq = Sequence(image)
    logits = np.empty((len(inputs), VOCAB), dtype="<f4")
    for p, token in enumerate(inputs):
        step = seq.step(token)
        need((step["position"], step["past_after"], step["input_id"]) == (p, p+1, token),
             "sentence cache or input changed")
        logits[p] = step["logits"]
    return logits


@torch.inference_mode()
def measure(ids, framework, plain, images):
    inputs, labels = ids[:-1], ids[1:]
    teachers, scores = {}, {}
    for key, n in (("teacher2", 2), ("teacher4", 4)):
        torch.set_num_threads(n)
        observed = framework.forward(inputs)
        raw = plain(input_ids=torch.tensor([inputs]), use_cache=False, return_dict=True).logits[0].numpy()
        need(torch.get_num_threads() == n and raw.tobytes() == observed.tobytes(), "teacher mismatch")
        teachers[key] = raw
        scores[key] = describe(raw, labels)
    torch.set_num_threads(2)
    for key, image in images.items():
        values = student(image, inputs)
        score = describe(values, labels)
        score["teacher2"] = deviations(teachers["teacher2"], values)
        if key in ("w4", "row4"):
            score["teacher4"] = deviations(teachers["teacher4"], values)
        scores[key] = score
    delta = teachers["teacher2"].astype(np.float64)-teachers["teacher4"]
    return dict(scores=scores, teacher_max_abs=float(np.max(np.abs(delta))),
                teacher_unequal=int(np.count_nonzero(teachers["teacher2"].view("u4") !=
                                                     teachers["teacher4"].view("u4"))))


def main():
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--models", required=True, type=Path)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    need(not args.output.exists() and not args.output.is_symlink(), "output must be new")
    need(sys.byteorder == "little" and (torch.__version__, transformers.__version__, np.__version__,
         tokenizers.__version__) == ("2.8.0+cpu", "4.52.4", "1.26.4", "0.21.4"), "expected frozen CPU environment")
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    old = lock.old_reports(args.models)
    framework, native = teachers(args.models/lock.SOURCE)
    ids, extra = split_ids(framework)
    images = load_images(args.models)
    print("Checking original tensors, calibration tables, native control and greedy IDs", flush=True)
    verified, choices, strict = proofs(args.models, framework, images, extra, old)
    result = dict(schema="siant-quality-replay-v1", revision=lock.REVISION, measured_hardware=False,
                  numeric_valid=strict["numeric_valid"], source_check=strict, old_sha256=lock.REPORTS,
                  weight_sha256=lock.WEIGHTS, manifest_sha256=lock.MANIFESTS, table_sha256=lock.TABLES,
                  corpus_sha256=lock.CORPORA, source_files={k: v[1] for k, v in SOURCES.items()},
                  sources=lock.sources(), weight_checks=verified, greedy=choices, token_ids=ids,
                  runtime=dict(torch=torch.__version__, transformers=transformers.__version__,
                               numpy=np.__version__, tokenizers=tokenizers.__version__,
                               interop_threads=torch.get_num_interop_threads(), attention="eager",
                               intra_op_threads=2, legacy_intra_op=lock.THREADS),
                  observations={})
    for name in ("samples", "holdout"):
        rows = []
        for i, tokens in enumerate(ids[name]):
            rows.append(measure(tokens, framework, native, images))
            print(name, i+1, "of", len(ids[name]), "predictions", len(tokens)-1, flush=True)
        result["observations"][name] = rows
    data = lock.canonical(result)+b"\n"
    with args.output.open("xb") as out:
        out.write(data)
    print(args.output.name, len(data), sha256(data).hexdigest(), flush=True)


if __name__ == "__main__":
    main()
