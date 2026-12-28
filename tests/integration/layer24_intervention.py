#!/usr/bin/env python3
"""A controlled one-position, one-edge probe of the first RMSNorm in layer 24."""
from argparse import ArgumentParser
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_sequential_native as archive
import quality_audit_assets as assets
import sequential_native as seq
from sequential_native import np, torch, transformers, ref, require

HISTORY = "3eadc8d5a80125450fe7b7085412517f45c01ae9c7b715924c34118a27dbc5d8"
LAYER = 24
POSITIONS = (37, 38, 50, 51)
LENGTH = max(POSITIONS)+1
NORM = "model.layers.24.input_layernorm.weight"
MODES = ("native", "A", "B", "C", "restored")
WIDTH = ref.WIDTH
LATE = np.concatenate([ref.SLOTS[k].reshape(30, -1)[LAYER:].ravel() for k in ("h", "x")])


def sha(raw):
    return sha256(raw).hexdigest()


def exact(a, b, label):
    require(a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes(), label)


def rms(a):
    return float(np.sqrt(np.mean(a.astype(np.float64)**2)))


def error(a, b):
    return rms(a.astype(np.float64)-b.astype(np.float64))


def field(row, layer, name):
    return row[ref.SLOTS[name].reshape(30, -1)[layer]]


def mask(row, target):
    require(row.shape == target.shape == (ref.SIZE,) and row.dtype == target.dtype == np.float32 and
            np.isfinite(row).all() and np.isfinite(target).all(), "invalid F32 checkpoint")
    y = target.astype(np.float64)
    return np.abs(row.astype(np.float64)-y) > ref.ATOL+ref.RTOL*np.abs(y)


def difference(before, after):
    return dict(retained=int((before & after).sum()), removed=int((before & ~after).sum()),
                introduced=int((~before & after).sum()))


def summarize(row, target, original):
    outside = mask(row, target)
    late = outside[LATE]
    logits = slice(ref.HIDDEN, None)
    result = dict(checkpoint_sha256=sha(row), outside=int(outside.sum()),
                  late_residuals=dict(outside=int(late.sum()), **difference(original[LATE], late)),
                  other_late=int(outside[LAYER*WIDTH:ref.HIDDEN].sum()-late.sum()),
                  logits=dict(outside=int(outside[logits].sum()), rank=ref.rank(row[logits]),
                              **difference(original[logits], outside[logits])),
                  # Flat offsets in each field-major D5 row, not firmware layout.
                  late_offsets=(LAYER*WIDTH+np.flatnonzero(outside[LAYER*WIDTH:])).tolist())
    for name in ("h", "x"):
        slots = ref.SLOTS[name].reshape(30, -1)[LAYER:]
        result[name] = dict(outside=outside[slots].sum(axis=1).tolist(),
                            rms_error=[error(row[i], target[i]) for i in slots])
    return result


def load_native(source):
    for filename in seq.SOURCES:
        seq.verify_source(source/filename)
    cfg = seq.llama.LlamaConfig.from_json_file(str(source/"config.json"))
    cfg._attn_implementation = "eager"
    model = seq.llama.LlamaForCausalLM(cfg).eval().float()
    weights = seq.load_file(str(source/"model.safetensors"), device="cpu")
    weights["lm_head.weight"] = weights[seq.EMBED]
    model.load_state_dict(weights, strict=True)
    require(model.get_input_embeddings().weight is model.get_output_embeddings().weight and
            model.config._attn_implementation == "eager", "native model configuration")
    return model


def ordered_prefix(images, ids, steps):
    path = images/"f32/manifest.json"
    assets.locked(path, assets.MANIFESTS["f32"])
    model = ref.cpu.Image(path)
    history = ref.cpu.Sequence(model)
    target = {}
    for i, token in enumerate(ids):
        step = history.step(token)
        row = ref.pack(step, i, token)
        require(sha(row) == steps[i]["ordered_sha256"] and ref.rank(row[ref.HIDDEN:]) == steps[i]["ordered"],
                f"ordered prefix changed at {i}")
        if i in POSITIONS:
            target[i] = row
    return target, model


def cache_sha(cache, prefix):
    """Require every actual K/V vector to equal the observed immutable prefix."""
    n = len(prefix)
    require(len(cache) == 30, "cache depth")
    state = sha256()
    for layer in range(30):
        for name, tensor in zip(("k", "v"), cache[layer], strict=True):
            raw = seq.tensor(tensor, (1, 3, n, 64))
            expected = prefix[:, ref.SLOTS[name].reshape(30, -1)[layer]].reshape(n, 3, 64).transpose(1, 0, 2)
            exact(raw[0], expected, f"cache {layer} {name}")
            state.update(raw.tobytes())
    return state.hexdigest()


def vector(tensor):
    values = seq.tensor(tensor, (1, 1, 576))[0, 0].copy()
    require(np.isfinite(values).all(), "nonfinite block value")
    return values


@contextmanager
def intervene(block, mode, upstream, reference_x, ordered_norm):
    """A changes an operator output. B and C inject one input vector at different edges."""
    require(mode in MODES, "unknown condition")
    handles, saved = [], {}

    def once(name, value):
        require(name not in saved, "repeated "+name)
        saved[name] = vector(value)

    def inject(_, inputs):
        once("replaced", inputs[0])
        exact(saved["replaced"], upstream, "replacement input differs from native")
        return (torch.from_numpy(reference_x.copy()).view(1, 1, -1), *inputs[1:])

    def norm(_, inputs, value):
        once("norm_in", inputs[0])
        once("native_norm", value)
        if mode == "A":
            value = torch.from_numpy(ordered_norm(saved["norm_in"])).view(1, 1, -1)
        once("norm_out", value)
        return value

    def projection(_, inputs, value):
        once("projection", value)

    try:
        if mode in ("B", "C"):
            edge = block.input_layernorm if mode == "B" else block
            handles.append(edge.register_forward_pre_hook(inject))
        handles.append(block.input_layernorm.register_forward_hook(norm))
        handles.append(block.self_attn.o_proj.register_forward_hook(projection))
        yield saved
        require(set(saved) == {"norm_in", "native_norm", "norm_out", "projection"} |
                ({"replaced"} if mode in ("B", "C") else set()), "missing observation")
        exact(saved["norm_in"], reference_x if mode in ("B", "C") else upstream, "wrong norm input")
    finally:
        for handle in reversed(handles):
            handle.remove()


def native_step(model, token, cache):
    return model(input_ids=torch.tensor([[token]], dtype=torch.long), past_key_values=cache, use_cache=True,
                 output_hidden_states=True, return_dict=True)


def trial(model, mode, token, prefix, cache, x, y, ordered_norm):
    copied = deepcopy(cache)
    for a, b in zip(cache, copied, strict=True):
        require(all(v.data_ptr() != w.data_ptr() for v, w in zip(a, b, strict=True)), "aliased trial cache")
    row = np.full((1, ref.SIZE), np.nan, dtype="<f4")
    block = model.model.layers[LAYER]
    with intervene(block, mode, x, y, ordered_norm) as observed, seq.observe(model, row, [1], [token]):
        output = native_step(model, token, copied)
        row[0, ref.HIDDEN:] = seq.tensor(output.logits, (1, 1, ref.VOCAB))[0, 0]
    require(output.past_key_values is copied, "unexpected cache object")
    cache_digest = cache_sha(copied, np.concatenate((prefix, row)))
    # h24 is computed by a separate binary32 residual add.
    skip = y if mode == "C" else x
    exact(field(row[0], LAYER, "h"), skip+observed["projection"], "unexpected attention residual")
    return row[0], observed, cache_digest


def probe(model, cpu, p, token, cache, native, target):
    original = native[p]
    before = mask(original, target)
    x, y = (field(row, LAYER-1, "x") for row in (original, target))
    ordered_norm = lambda vec: cpu.norm(NORM, vec)
    start = cache_sha(cache, native[:p])
    summaries, observed, rows = {}, {}, {}
    for mode in MODES:
        row, detail, final = trial(model, mode, token, native[:p], cache, x, y, ordered_norm)
        require(cache_sha(cache, native[:p]) == start, "trial contaminated the baseline KV history")
        exact(row[:LAYER*WIDTH], original[:LAYER*WIDTH], "an earlier layer changed")
        if mode in ("native", "restored"):
            exact(row, original, "native replay changed")
        record = summarize(row, target, before)
        record.update(cache_sha256=final, norm_input_sha256=sha(detail["norm_in"]),
                      norm_output_sha256=sha(detail["norm_out"]))
        summaries[mode], observed[mode], rows[mode] = record, detail, row
    require(summaries["native"] == summaries["restored"], "restored native result")
    n, a, b, c = (observed[k] for k in MODES[:-1])
    exact(a["native_norm"], n["norm_out"], "intervention A changed native inputs")
    exact(a["norm_out"], ordered_norm(x), "ordered RMSNorm at native input")
    exact(b["norm_out"], c["norm_out"], "B and C must have identical RMSNorm outputs")
    exact(b["projection"], c["projection"], "B and C must have identical attention projections")
    # Through the heads of layer 24. Its residual addition is the first permitted B/C difference.
    exact(rows["B"][:LAYER*WIDTH+2112], rows["C"][:LAYER*WIDTH+2112], "B/C attention input or output")
    d = ordered_norm(y)
    distances = dict(input=error(x, y), output=error(n["norm_out"], d),
                     native_input_local=error(n["norm_out"], a["norm_out"]),
                     ordered_input_local=error(b["norm_out"], d),
                     propagation_native=error(n["norm_out"], b["norm_out"]),
                     propagation_ordered=error(a["norm_out"], d),
                     input_rms=rms(x), reference_input_rms=rms(y),
                     skip_effect_h=error(field(rows["B"], LAYER, "h"), field(rows["C"], LAYER, "h")))
    return dict(position=p, input_id=token, prefix_cache_sha256=start, prefix_cache_unchanged=True,
                reference_sha256=sha(target), reference_rank=ref.rank(target[ref.HIDDEN:]),
                upstream_outside=int(before[:LAYER*WIDTH].sum()), rms=distances, conditions=summaries)


@torch.inference_mode()
def experiment(images, source, runs):
    require(sys.byteorder == "little" and torch.__version__ == "2.8.0+cpu" and
            transformers.__version__ == "4.52.4" and np.__version__ == "1.26.4", "frozen Linux environment")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    report = archive.load(runs/"d5-sequential-512/sequential.json", HISTORY)
    archive.verify(report)
    steps = report["routes"]["greedy"]["steps"][:LENGTH]
    ids = [row["input_id"] for row in steps]
    require([ids[i] for i in POSITIONS] == [198]*4, "unexpected token at probe")
    model = load_native(source)
    baseline, receipts = seq.checkpoints(model, ids, LENGTH, True, False)
    for p, row in enumerate(baseline):
        require(sha(row) == steps[p]["native_sha256"] and ref.rank(row[ref.HIDDEN:]) == steps[p]["native"],
                f"native prefix changed at {p}")
    print("native prefix matched", file=sys.stderr, flush=True)
    target, cpu = ordered_prefix(images, ids, steps)
    block = model.model.layers[LAYER]
    exact(block.input_layernorm.weight.detach().numpy(), cpu.tensors[NORM], "RMSNorm weight")
    require(block.input_layernorm.variance_epsilon == 1e-5, "RMSNorm epsilon")
    print("ordered prefix matched", file=sys.stderr, flush=True)
    cache, cases = None, []
    for p, token in enumerate(ids):
        if p in POSITIONS:
            item = probe(model, cpu, p, token, cache, baseline, target[p])
            require(item["conditions"]["native"]["outside"] == steps[p]["outside"], "native mask differs")
            cases.append(item)
        # The continuing cache only receives an unmodified native forward.
        output = native_step(model, token, cache)
        exact(seq.tensor(output.logits, (1, 1, ref.VOCAB))[0, 0], baseline[p, ref.HIDDEN:], "plain logits")
        cache = output.past_key_values
        if p in POSITIONS:
            require(cache_sha(cache, baseline[:p+1]) == cases[-1]["conditions"]["native"]["cache_sha256"],
                    "restored KV differs")
    require(cache_sha(cache, baseline) == receipts["plain"]["kv_sha256"], "whole-prefix KV")
    return dict(schema="siant-layer24-intervention-1", diagnostic_only=True, native_numeric_valid=False,
                hardware_verified=False, history_sha256=HISTORY, image_sha256=assets.WEIGHTS["f32"],
                original_weights_sha256=report["files"]["model.safetensors"],
                observer_sha256=report["sources"]["sequential_native.py"], layer=LAYER,
                atol=ref.ATOL, rtol=ref.RTOL, input_ids=ids, late_residual_elements=int(LATE.size),
                prefix=receipts["plain"], prefix_is_fixed=True, reference_injections=["B", "C"],
                prefix_ordered_rows_verified=LENGTH, prefix_native_rows_verified=LENGTH, cases=cases)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("images", "source", "runs"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    result = experiment(args.images, args.source, args.runs)
    print(assets.canonical(result).decode())


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, TypeError, RuntimeError, IndexError) as exc:
        sys.exit(f"layer 24 diagnostic failed: {exc}")
