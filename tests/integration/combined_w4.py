#!/usr/bin/env python3
"""Reproduce a pre-specified SmolLM2 W4A8 channel/row comparison. CPU only."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
import torch
import tokenizers
import transformers

sys.path.insert(0, str(Path(__file__).resolve().parent))
import combined_w4_plan as plan
from combined_w4_plan import lock, canonical, need
import smollm2_quality_audit as audit
import check_quality_audit as checks
import channel_search
import row_search
import siant_image as image
from smollm2_cpu import Image, unpack4
from smollm2_quality import weight_check
from channel_convert import factors, transformed
from row_convert import encode
from smollm2 import encode_rows


def original(models, name):
    path = models / lock.IMAGES[name] / "manifest.json"
    lock.locked(path, lock.MANIFESTS[name])
    model = Image(path)
    need(model.spec["image"]["sha256"] == lock.WEIGHTS[name], "changed original")
    return model


def frozen_powers(models, framework, calibration):
    def read(name):
        return json.loads(lock.locked(models / name, lock.TABLES[name]))
    table = read(plan.POWERS)
    checks.channel_shape(table)
    search = read(lock.CHANNEL + "/search/search.json")
    channel = search["results"]["w4a8"]
    best = min(channel["trials"], key=lambda trial: trial["kl"])
    row = read(lock.ROW + "/search/search.json")
    for source in (search, table, row):
        need(source["corpus_sha256"] == lock.CORPORA["channel-balance.json"] and
             source["revision"] == lock.REVISION, "calibration corpus or revision")
    need(len(channel["trials"]) == 48 and table["precision"] == "w4a8" and
         channel["balance_sha256"] == lock.TABLES[plan.POWERS] and best["predictions"] == 129 and
         channel["selected"] == best["alphas"] == table["alphas"] == plan.ALPHAS, "historical channel selection")
    fit = min(row["trials"], key=lambda trial: trial["kl"])
    need(len(row["trials"]) == 17 and row["best"] == fit and fit["predictions"] == 129 and
         (fit["power"], fit["minimum_numerator"], fit["iterations"]) == plan.PARAMS and
         fit["table_sha256"] == lock.TABLES[plan.STEPS], "historical row selection")
    measured = channel_search.statistics(framework, calibration)
    rebuilt = channel_search.powers(measured, plan.ALPHAS)
    need(table["powers"] == {k: v.tolist() for k, v in rebuilt.items()}, "calibration power mismatch")
    return table["powers"]


def masked(powers, groups):
    return {k: v if k.split(".")[1] in groups else [0]*len(v) for k, v in powers.items()}


def fit_and_pack(base, model, calibration, powers, path):
    """Measure compensated inputs anew. Independently encode the source F32 image using NumPy."""
    moments = row_search.collect(model, calibration)
    state = model.state_dict()
    exponents = factors(powers)
    layout = iter(image.layout("w4a8"))
    table, fitted = bytearray(), {}
    with path.open("xb") as file:
        def emit(key, data):
            entry = next(layout)
            need((entry["name"], entry["offset"], entry["bytes"]) == (key, file.tell(), len(data)), "layout")
            file.write(data)
            file.write(bytes(entry["allocated_bytes"] - len(data)))

        for key, shape in image.shapes():
            values = transformed(key, base.tensors[key], exponents)
            need(np.array_equal(values.view("u4"), state[key].numpy().view("u4")), "compensation: " + key)
            if len(shape) == 1:
                emit(key, values.tobytes())
                continue
            if key == image.EMBED:
                codes, scales = encode_rows(values, 8)
            else:
                _, steps = row_search.select(state[key], moments[key], plan.PARAMS)
                fitted[key] = steps[:, 0]
                codes, scales = encode(values, fitted[key].numpy())
                table.extend(scales)
            emit(key, codes)
            emit(key + ".scale", scales)
        need(next(layout, None) is None and file.tell() == image.WEIGHTS["w4a8"] and
             len(table) == row_search.ROWS*4 and len(fitted) == 210, "incomplete W4A8 image")
    return fitted, bytes(table)


class OfflinePacked:
    """Research data only. Use the frozen ordered arithmetic on the actual packed bytes."""
    precision = "w4a8"
    embed, linear, norm = Image.embed, Image.linear, Image.norm

    def __init__(self, path):
        data = np.memmap(path, mode="r", dtype="u1")
        self.tensors = {}
        for record in image.layout(self.precision):
            first = record["offset"]
            last = first + record["bytes"]
            need(not data[last:first+record["allocated_bytes"]].any(), "nonzero padding")
            raw = data[first:last]
            shape = record["shape"]
            if record["dtype"] == "i4":
                tensor = unpack4(raw.reshape(shape[0], -1), shape[1])
            else:
                dtype = {"i8": "i1", "f32": "<f4"}[record["dtype"]]
                tensor = raw.view(dtype).reshape(shape)
            self.tensors[record["name"]] = tensor


def admission(folder, row, proof):
    # Only probe the unchanged production manifest check. Never invoke an engine directly.
    spec = {k: v for k, v in row.spec.items() if k not in ("row_fit", "image", "quantization", "converter")}
    spec.update(converter="research-combined-w4-v1", quantization="research-symmetric-w4-v1",
                combined_fit=proof, image=dict(file="weights.bin", bytes=image.WEIGHTS["w4a8"],
                                               sha256=proof["weight_sha256"]))
    path = folder / "manifest.json"
    path.write_bytes(canonical(spec) + b"\n")
    try:
        image.load_manifest(path)
    except ValueError as error:
        need(str(error) == "wrong image revision or conversion rule", "unexpected production rejection")
        return str(error)
    raise ValueError("production admission policy changed, review experiment")


def build(models, folder, framework, extra):
    """Only calibration enters the new fitting computation."""
    base, row = original(models, "f32"), original(models, "row4")
    baseline = lock.locked(models / plan.STEPS, lock.TABLES[plan.STEPS])
    torch.set_num_threads(4)
    calibration = channel_search.batch(framework, extra["calibration"])
    need(int(calibration[2].sum()) == 306, "calibration size")
    frozen = frozen_powers(models, framework, calibration)
    teacher = channel_search.forward(framework.model, calibration)
    saved = {k: v.clone() for k, v in framework.model.state_dict().items()}
    candidates, proofs = {}, {}
    for name, groups in plan.GROUPS.items():
        channel_search.reset(framework.model, saved)
        powers = masked(frozen, groups)
        channel_search.compensate(framework.model, {k: torch.tensor(v) for k, v in powers.items()})
        unquantized = channel_search.forward(framework.model, calibration)
        need(unquantized.numpy().tobytes() == teacher.numpy().tobytes(), "F32 compensation changed logits")
        dest = folder / name
        dest.mkdir()
        path = dest / "weights.bin"
        fitted, table = fit_and_pack(base, framework.model, calibration, powers, path)
        digest = image.file_digest(path, image.WEIGHTS["w4a8"])
        proof = dict(weight_sha256=digest, weight_bytes=path.stat().st_size, fitted_rows=len(table)//4,
                     scales_sha256=sha256(table).hexdigest(), powers_sha256=sha256(canonical(powers)).hexdigest(),
                     original_f32_equal=True, groups=groups)
        if name == "row":
            need(table == baseline and digest == lock.WEIGHTS["row4"], "baseline image or scales changed")
            candidate = row
            proof["loader"] = "frozen row4"
        else:
            need(digest not in lock.WEIGHTS.values(), "new candidate duplicated an existing image")
            proof["loader"] = admission(dest, row, proof)
            candidate = OfflinePacked(path)
        proof["source"] = weight_check(framework, candidate, fitted=fitted)
        candidates[name], proofs[name] = candidate, proof
        print("packed", name, digest, flush=True)
    channel_search.reset(framework.model, saved)
    torch.set_num_threads(2)
    return candidates, proofs


def log_probabilities(scores):
    shifted = scores.astype(np.float64)
    shifted -= shifted.max(axis=1, keepdims=True)
    return shifted - np.log(np.exp(shifted).sum(axis=1, keepdims=True))


def measure(sequences, names, candidates, framework, plain):
    rows = []
    for ids in sequences:
        x, y = ids[:-1], ids[1:]
        teacher = plain(input_ids=torch.tensor([x]), use_cache=False, return_dict=True).logits[0].numpy()
        need(teacher.tobytes() == framework.forward(x).tobytes(), "native teacher or hook mismatch")
        reference = log_probabilities(teacher)
        scores = {plan.TEACHER: audit.describe(teacher, y)}
        for name in names:
            values = audit.student(candidates[name], x)
            score = audit.describe(values, y)
            kl = (np.exp(reference)*(reference-log_probabilities(values))).sum(axis=1)
            for step, value in zip(score["steps"], kl, strict=True):
                step["kl"] = float(value)
            scores[name] = score
        rows.append(scores)
    return dict(rows=rows, summary=plan.summarize(rows, sequences, names))


def write(path, result):
    raw = canonical(result) + b"\n"
    with path.open("xb") as output:
        output.write(raw)
    digest = sha256(raw).hexdigest()
    print(path.name, len(raw), digest, flush=True)
    return digest


@torch.inference_mode()
def run(models, output):
    need(sys.byteorder == "little" and (torch.__version__, transformers.__version__, np.__version__,
         tokenizers.__version__) == ("2.8.0+cpu", "4.52.4", "1.26.4", "0.21.4"), "frozen CPU environment")
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    output.mkdir()
    framework, plain = audit.teachers(models / lock.SOURCE)
    ids, extra = audit.split_ids(framework)
    disjoint = plan.overlap(ids)
    need(disjoint["equal_inputs"] == 0, "selection and holdout reuse inputs")
    with TemporaryDirectory(dir=output) as temp:
        candidates, proofs = build(models, Path(temp), framework, extra)
        selection = measure(ids["selection"], plan.GROUPS, candidates, framework, plain)
        winner = plan.selected({k: selection["summary"][k] for k in plan.GROUPS})
        names = plan.reporting(winner)
        decision = dict(schema="combined-w4-selection-v1", plan=plan.PLAN, sources=plan.sources(),
                        token_ids=ids, overlap=disjoint, proofs=proofs, selection=selection,
                        selected=winner, evaluation=names)
        digest = write(output / "selection.json", decision)
        print("chosen", winner, "before scoring samples and holdout", flush=True)
        splits = {}
        for split in ("samples", "holdout"):
            splits[split] = measure(ids[split], names, candidates, framework, plain)
            print(split, splits[split]["summary"], flush=True)
        need(plan.sources() == decision["sources"], "source changed during evaluation")
        write(output / "quality.json", dict(schema="combined-w4-report-v1", selection_sha256=digest,
                                            measured_hardware=False, splits=splits))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="new directory for two JSON reports")
    args = parser.parse_args()
    run(args.models, args.output)
