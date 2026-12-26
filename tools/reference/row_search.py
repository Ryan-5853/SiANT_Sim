#!/usr/bin/env python3
"""Select W4 row clipping by next-token KL on a separate selection split. CPU, no downloads."""
import argparse
import hashlib
import json
from pathlib import Path

import torch
import torch.nn.functional as nnf

from channel_search import Framework, batch, forward, metrics, quantize_rows, reset
from siant_image import BALANCE_CORPUS, EMBED, REVISION, read_json, require, shapes

ROOT = Path(__file__).resolve().parents[2]
TRIALS = ((0, 32, 0),)+tuple((power, floor, passes)
         for power in (0, .5, 1, 1.5) for floor in (16, 8) for passes in (0, 3))
ROWS = 155520


def projections():
    return [(k, s) for k, s in shapes() if len(s) == 2 and k != EMBED]


def collect(model, data):
    """Mean squared input for every column. Ignore right padding and the withheld last tokens."""
    mask = data[2]
    moments, handles = {}, []
    for key, shape in projections():
        def observe(_module, args, name=key, width=shape[1]):
            x = args[0][mask]
            require(x.shape[1] == width and name not in moments, "unrecognized projection")
            moments[name] = x.square().mean(dim=0)
        handles.append(model.get_submodule(key.removesuffix(".weight")).register_forward_pre_hook(observe))
    try:
        forward(model, data)
    finally:
        for handle in handles:
            handle.remove()
    require(len(moments) == 210, "missing projection measurements")
    return moments


def select(w, moment, params):
    """Round to even, symmetric signed I4. Each row still has just one F32 scale."""
    power, floor, passes = params
    require(params in TRIALS and w.dtype == moment.dtype == torch.float32 and
            w.ndim == 2 and moment.shape == (w.shape[1],) and min(w.shape) > 0, "invalid search")
    require(torch.isfinite(w).all().item() and torch.isfinite(moment).all().item()
            and moment.min().item() >= 0, "invalid row or second moment")
    weight = moment.pow(power)[None, :]
    base = w.abs().amax(1, keepdim=True)/7
    zero = (w == 0).all(dim=1, keepdim=True)
    base[zero] = 1
    require((base > 0).all().item(), "scale underflow")
    best = base
    loss = torch.full_like(best, torch.inf)
    # Descending order keeps the largest clipping threshold on ties.
    for index in range(32, floor-1, -1):
        scale = base*(index/32)
        q = torch.round(w/scale).clamp(-7, 7)
        val = ((w-q*scale).square()*weight).sum(1, keepdim=True)
        best = torch.where(val < loss, scale, best)
        loss = torch.minimum(loss, val)
    require(torch.isfinite(loss).all().item(), "nonfinite reconstruction error")
    q = torch.round(w/best).clamp(-7, 7)
    for _ in range(passes):
        # Alternate a weighted least-squares scale solution and nearest representable codes.
        den = (q.square()*weight).sum(1, keepdim=True)
        num = (q*w*weight).sum(1, keepdim=True)
        best = torch.where(den > 0, num/den.clamp_min(torch.finfo(w.dtype).tiny), best)
        q = torch.round(w/best).clamp(-7, 7)
    require(torch.isfinite(best).all().item() and (best > 0).all().item()
            and (best[zero] == 1).all().item(), "invalid fitted row")
    return q, best


def trial(model, moments, params):
    """Independent calibration pass. Saved scales follow manifest order, without the tied embedding."""
    embed = model.model.embed_tokens
    table = bytearray()

    def set_linear(mod, q, step):
        def replacement(x):
            a, b = quantize_rows(x, 127)
            return nnf.linear(a, q)*step[:, 0]*b
        mod.forward = replacement

    q, s = quantize_rows(embed.weight, 127)
    embed.weight.copy_(q*s)
    set_linear(model.lm_head, q, s)
    for key, shape in projections():
        mod = model.get_submodule(key.removesuffix(".weight"))
        require(list(mod.weight.shape) == shape and mod.bias is None, "unsupported source")
        q, s = select(mod.weight, moments[key], params)
        table.extend(s.numpy().astype("<f4", copy=False).tobytes())
        set_linear(mod, q, s)
    require(len(table) == ROWS*4, "wrong row count")
    return bytes(table)


@torch.inference_mode()
def evaluate(source, output):
    require(not output.exists(), "select a new output directory")
    raw = (ROOT/"configs/models/channel-balance.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == BALANCE_CORPUS, "different calibration or evaluation split")
    data = read_json(raw)
    f = Framework(source)
    calibration = batch(f, data["calibration"])
    selection = batch(f, data["selection"])
    moments = collect(f.model, calibration)
    teacher = forward(f.model, selection)
    targets = selection[1][selection[2]]
    saved = {k: v.clone() for k, v in f.model.state_dict().items()}
    records, best = [], None
    for params in TRIALS:
        reset(f.model, saved)
        table = trial(f.model, moments, params)
        score = metrics(forward(f.model, selection), teacher, targets)
        record = dict(power=params[0], minimum_numerator=params[1], iterations=params[2], **score,
                      table_sha256=hashlib.sha256(table).hexdigest())
        records.append(record)
        print(json.dumps(record, allow_nan=False), flush=True)
        if best is None or score["kl"] < best["kl"]:
            best, selected = record, table
    report = dict(schema_version=1, kind="smollm2-w4-row-search", revision=REVISION, rows=ROWS,
                  corpus_sha256=BALANCE_CORPUS, calibration_positions=int(calibration[2].sum()),
                  selection_positions=len(targets), selection="minimum mean KL on selection",
                  measured_hardware=False, backend="torch eager CPU proxy", step_denominator=32,
                  trials=records, best=best)
    output.mkdir(parents=True)
    (output/"steps.f32").write_bytes(selected)
    (output/"search.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print("selected", best, flush=True)


def setup():
    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    setup()
    evaluate(args.source, args.output)
