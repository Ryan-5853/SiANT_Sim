#!/usr/bin/env python3
"""Compare the frozen F32 archives to unmodified eager arithmetic from the first token."""
from argparse import ArgumentParser
from collections import Counter
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
from safetensors.torch import load_file
import torch
import transformers
from transformers.models.llama import modeling_llama as llama

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/reference"))
import smollm2_long as ref
from siant_image import EMBED, SOURCES, verify_source, require

FORCED = "d4273f8/contexts/canonical-f32/full"
PROMPT = list(ref.FIXED[:5])
NAMES = ("short", "greedy", "forced", "forced_uncached")
FILES = (ref.SHORT, ref.LONG, FORCED, FORCED)
LENGTHS = (7, 512, 512, 512)
LAYERS = 30


def tensor(value, shape):
    require(value.device.type == "cpu" and value.dtype == torch.float32 and
            tuple(value.shape) == shape, "expected CPU binary32 tensor of known shape")
    return value.detach().numpy()


@contextmanager
def observe(model, rows, chunks, ids):
    """Copy actual Q, rotated Q/K and block values into the existing D5 field order."""
    fields = {}
    start = 0
    hidden = rows[:, :ref.HIDDEN].reshape(-1, LAYERS, ref.WIDTH)
    for name, width in ref.FIELDS.items():
        fields[name] = hidden[:, :, start:start+width]
        start += width
    handles, lengths, tokens = [], [], []
    counts = Counter()
    original = llama.apply_rotary_pos_emb
    rotations = 0

    def record(i, name, value):
        pos = counts[i, name]
        width = ref.FIELDS[name]
        n = lengths[-1]
        require(pos+n == len(tokens), "missing or repeated field")
        fields[name][pos:pos+n, i] = tensor(value, (1, n, width))[0]
        counts[i, name] += n

    def inputs(module, args):
        batch = args[0]
        require(batch.ndim == 2 and batch.shape[0] == 1, "not batch one")
        lengths.append(batch.shape[1])
        tokens.extend(batch[0].tolist())

    def rotary(q, k, *args, **kwargs):
        nonlocal rotations
        result = original(q, k, *args, **kwargs)
        layer = rotations % LAYERS
        rotations += 1
        for name, value in (("q", q), ("q_rope", result[0]), ("k", result[1])):
            expected = (1, ref.FIELDS[name]//64, lengths[-1], 64)
            require(tuple(value.shape) == expected, "unexpected attention head shape")
            record(layer, name, value.transpose(1, 2).flatten(2))
        return result

    try:
        llama.apply_rotary_pos_emb = rotary
        handles.append(model.model.embed_tokens.register_forward_pre_hook(inputs))
        for i, block in enumerate(model.model.layers):
            handles.extend([
                block.self_attn.v_proj.register_forward_hook(
                    lambda m, a, v, i=i: record(i, "v", v)),
                block.self_attn.o_proj.register_forward_pre_hook(
                    lambda m, a, i=i: record(i, "heads", a[0])),
                block.post_attention_layernorm.register_forward_pre_hook(
                    lambda m, a, i=i: record(i, "h", a[0])),
                block.register_forward_hook(
                    lambda m, a, v, i=i: record(i, "x", v[0] if isinstance(v, tuple) else v))
            ])
        yield
        require(lengths == chunks and tokens == ids and rotations == len(chunks)*LAYERS,
                "unexpected observed chunks, tokens or rotary calls")
        require(len(counts) == LAYERS*len(fields) and set(counts.values()) == {len(ids)},
                "incomplete hidden trace")
    finally:
        for handle in handles:
            handle.remove()
        llama.apply_rotary_pos_emb = original


@torch.inference_mode()
def forward(model, seed, length, cached, greedy, rows=None):
    """No ordered activations or suffix IDs enter the greedy forward."""
    ids = list(seed)
    require((not greedy and len(ids) == length) or
            (greedy and cached and ids == PROMPT and length == 512), "input contract")
    chunks = [1]*length if cached else [length]
    cache = None
    logits, hidden, kv = sha256(), sha256(), sha256()
    selected = []
    watcher = observe(model, rows, chunks, ids) if rows is not None else nullcontext()
    pos = 0
    with watcher:
        for n in chunks:
            values = torch.tensor([ids[pos:pos+n]], dtype=torch.long)
            out = model(input_ids=values, past_key_values=cache, use_cache=cached,
                        output_hidden_states=True, return_dict=True)
            scores = tensor(out.logits, (1, n, ref.VOCAB))[0]
            require(np.isfinite(scores).all() and len(out.hidden_states) == 31, "invalid forward")
            logits.update(scores)
            for value in out.hidden_states:
                hidden.update(tensor(value, (1, n, 576)).tobytes())
            if rows is not None:
                rows[pos:pos+n, ref.HIDDEN:] = scores
            pos += n
            cache = out.past_key_values
            if cached:
                require(len(cache) == LAYERS and all(cache.get_seq_length(i) == pos
                        for i in range(LAYERS)), "cache length does not track absolute position")
            else:
                require(cache is None, "unexpected cache")
            if greedy and pos >= len(PROMPT):
                choice = int(scores[0].argmax())
                selected.append(choice)
                if pos < length:
                    require(choice != 0, "early EOS before the end of the archived history")
                    ids.append(choice)
    if cached:
        for layer in range(LAYERS):
            for value in cache[layer]:
                kv.update(tensor(value, (1, 3, length, 64)).tobytes())
    return dict(input_ids=ids, generated_ids=selected, logits_sha256=logits.hexdigest(),
                hidden_states_sha256=hidden.hexdigest(), kv_sha256=kv.hexdigest() if cached else None)


def checkpoints(model, seed, length, cached, greedy):
    # The first pass has neither module hooks nor a rotary wrapper.
    plain = forward(model, seed, length, cached, greedy)
    rows = np.full((length, ref.SIZE), np.nan, dtype="<f4")
    observed = forward(model, seed, length, cached, greedy, rows)
    require(plain == observed and np.isfinite(rows).all(), "observation changed a model output")
    require(sha256(rows[:, ref.HIDDEN:].tobytes()).hexdigest() == observed["logits_sha256"],
            "unobserved and stored logits differ")
    return rows, dict(plain=plain, observed=observed, use_cache=cached,
                      chunk_size=1 if cached else length, calls=length if cached else 1)


def outside_point(position, offset, ordered, native, step):
    layer, name, index = ref.locate(int(offset))
    a, b = float(ordered[offset]), float(native[offset])
    allowed = ref.ATOL + ref.RTOL*abs(a)
    err = abs(a-b)
    require(err > allowed, "expected an exception")
    item = dict(position=position, layer=layer, field=name, index=index, ordered=a, native=b,
                allowed=allowed, absolute_error=err, ratio=err/allowed)
    if layer is not None:
        item["layer_producer_batch"] = step["layers"][layer]["producer_batch"]
    if name in ("q", "q_rope", "k", "v", "heads"):
        item.update(head=index//64, lane=index % 64)
    return item


def compare(runs, path, paths, cert):
    ids = cert["input_ids"]
    trace = ref.ordered_source(runs, path, ids)
    audits = {name: ref.Audit(name) for name in paths}
    exceptions = {name: [] for name in paths}
    for p, token in enumerate(ids):
        step = trace.at(p)
        ordered = ref.pack(step, p, token)
        for name, (rows, _) in paths.items():
            native = rows[p]
            bad = audits[name].add(ordered, native, step)
            exceptions[name].extend(outside_point(p, i, ordered, native, step)
                                    for i in np.flatnonzero(bad))
    results = {}
    for name, (_, control) in paths.items():
        record = audits[name].finish()
        points = exceptions[name]
        require(record["outside"] == len(points) and record["first"] == (points or [None])[0],
                "exception count or first coordinate changed")
        if name == "greedy":
            require([s["ordered"]["top1"] for s in record["steps"][4:]] == cert["generated_ids"],
                    "ordered history is not greedy")
        else:
            for key in ("selections", "selection_matches", "selection_logits_sha256",
                        "min_native_gap", "min_ordered_gap"):
                del record[key]
        for row in record["steps"]:
            for key in ("first", "max_abs", "worst"):
                del row[key]
        results[name] = dict(record, **control, exceptions=points, archive=path)
        print(name, record["outside"], "/", record["elements"],
              "outside,", record["top1_equal"], "equal top1", flush=True)
    return results


def evaluate(model, runs, indices):
    first = indices[0]
    path = FILES[first]
    length, raw, cert_sha = ref.ARCHIVES[path]
    paths = {}
    # Run the autonomous greedy path before reading the ordered token history.
    if path == ref.LONG:
        paths["greedy"] = checkpoints(model, PROMPT, length, True, True)
    cert = ref.checked(runs/path/"reference-check.json", cert_sha)
    ids = cert["input_ids"]
    require((path == ref.LONG and ids == PROMPT + cert["generated_ids"][:-1]) or
            (path != ref.LONG and ids[:7] == list(ref.FIXED) and cert["generated_ids"] == []),
            "unexpected frozen inputs")
    for i in indices:
        name = NAMES[i]
        if name not in paths:
            paths[name] = checkpoints(model, ids, length, name != "forced_uncached", False)
        control = paths[name][1]["plain"]
        require(control["input_ids"] == ids and control["generated_ids"] == cert["generated_ids"],
                "greedy sequence diverged: refusing a comparison across different histories")
    return compare(runs, path, paths, cert)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "runs", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    require(not args.output.exists() and not args.output.is_symlink(), "expected fresh output")
    require(sys.byteorder == "little" and torch.__version__ == "2.8.0+cpu" and
            transformers.__version__ == "4.52.4" and np.__version__ == "1.26.4",
            "use the frozen CPU environment")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True)
    for file in SOURCES:
        verify_source(args.source/file)
    cfg = llama.LlamaConfig.from_json_file(str(args.source/"config.json"))
    cfg._attn_implementation = "eager"
    model = llama.LlamaForCausalLM(cfg).eval().float()
    weights = load_file(str(args.source/"model.safetensors"), device="cpu")
    weights["lm_head.weight"] = weights[EMBED]
    model.load_state_dict(weights, strict=True)
    del weights
    require(model.get_input_embeddings().weight is model.get_output_embeddings().weight and
            model.config._attn_implementation == "eager", "shared weights or eager mode changed")

    results = {}
    for indices in ((0,), (1,), (2, 3)):
        print("Running", ", ".join(NAMES[i] for i in indices), flush=True)
        results.update(evaluate(model, args.runs, indices))
    require(results["short"]["steps"] == results["forced"]["steps"][:7] and
            results["short"]["steps"][:5] == results["greedy"]["steps"][:5],
            "identical histories differ before the branch")
    scripts = [Path(__file__).resolve(), ROOT/"tools/models/siant_image.py"]
    scripts.extend(ROOT/"tools/reference"/name for name in
                   ("smollm2_long.py", "smollm2_cpu.py", "smollm2_reductions.py", "smollm2_zero.py"))
    report = dict(schema="siant-sequential-native-v1", revision=ref.REVISION, image_sha256=ref.IMAGE,
                  sources={p.name: sha256(p.read_bytes()).hexdigest() for p in scripts},
                  files={name: sha256((args.source/name).read_bytes()).hexdigest() for name in SOURCES},
                  archives={k: ref.ARCHIVES[k] for k in FILES},
                  torch=torch.__version__, transformers=transformers.__version__, numpy=np.__version__,
                  cpu_threads=torch.get_num_threads(), interop_threads=torch.get_num_interop_threads(),
                  dtype="float32", attention="eager", reference="ordered-binary32",
                  atol=ref.ATOL, rtol=ref.RTOL, diagnostic_only=True, measured_hardware=False,
                  numeric_valid=all(v["numeric_valid"] for v in results.values()), routes=results)
    data = json.dumps(report, allow_nan=False, sort_keys=True, separators=(",", ":"))+"\n"
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(data)
    print(sha256(data.encode()).hexdigest(), args.output.name, "numeric_valid", report["numeric_valid"])


if __name__ == "__main__":
    main()
