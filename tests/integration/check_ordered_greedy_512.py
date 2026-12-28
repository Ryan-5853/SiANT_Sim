#!/usr/bin/env python3
"""Recompute both canonical quantized greedy histories without archived tensor dumps."""
import argparse
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]/"tools/reference")]
import quality_audit_assets as assets
import replay_reference
import resume_accounting as accounts
import resume_reference as ref
import smollm2_cpu as cpu

need, digest = ref.need, ref.digest
equal = accounts.equal
ORACLE = "e6f61459d6810e1dc14c7f661f90659e0e21ee8074942874662174bb14ea79e9"
ATTENTION = "5893210bed0bc94fb3e25a680c1afca3bf99fcc5a2ba4f1d382345d2a86eaba4"
WAVES = {
    "w8a8": "7b80afbe123759d9b25f6c942f5248ecd16d142af44e29cf82051a9574f62c04",
    "w4a8": "f8a2fe809b76639da56aec43685b6d078ac0772e5f748f36aa8130c45a4e2601",
}
KV_BYTES = ref.LAYERS * 2 * ref.HV * ref.LANE
PICKS = (0, 4, 5, 127, 128, 255, 256, 383, 384, 511)


def pack(point):
    """Validate binary32 shapes before the firmware-order serializer sees them."""
    for layer in point["layers"]:
        for field, width in cpu.FIELDS.items():
            x = layer[field]
            need(x.shape == (width,) and x.dtype == np.float32, f"invalid layer {field}")
    scores = point["logits"]
    need(scores.shape == (ref.VOCAB,) and scores.dtype == np.float32, "invalid logits")
    raw = b"".join(x.astype("<f4", copy=False).tobytes() for x in replay_reference.fields(point))
    need(len(raw) == ref.ROW and np.isfinite(np.frombuffer(raw, "<f4")).all(), "invalid checkpoint")
    body = np.frombuffer(raw, np.uint8, count=ref.ROW-ref.LOGITS).reshape(ref.LAYERS, ref.BLOCK)
    kv = body[:, 2*ref.WIDE:2*ref.WIDE+2*ref.HV*ref.LANE].tobytes()
    return raw, kv


def cache_hashes(cache, count):
    # Reconstruct the two Full matrices from the oracle's retained history.
    need(len(cache) == ref.LAYERS and all(len(layer) == count for layer in cache), "cache length")
    hashes = [sha256(), sha256()]
    for layer in cache:
        values = np.asarray(layer)
        need(values.shape == (count, 2, ref.HV*ref.D) and values.dtype == np.float32, "cache layout")
        for i, h in enumerate(hashes):
            matrix = values[:, i].reshape(count, ref.HV, ref.D).transpose(1, 0, 2)
            h.update(matrix.astype("<f4", copy=False).tobytes())
    return [h.hexdigest() for h in hashes]


def generate(seq, count=ref.LIMIT, progress=False):
    """This function takes no archived IDs, samples, digests or model outputs."""
    need(len(ref.PROMPT) <= count <= ref.LIMIT, "context length")
    rows, decisions, kv_rows, negative = [], [], [], []
    combined, logits, history = sha256(), sha256(), sha256()
    residuals = [{field: sha256() for field in ("h", "x")} for _ in range(ref.LAYERS)]
    for p in range(count):
        token = ref.PROMPT[p] if p < len(ref.PROMPT) else decisions[-1]
        point = seq.step(token)
        need((point["position"], point["input_id"], point["past_after"]) == (p, token, p+1),
             f"sequence at {p}")
        raw, kv = pack(point)
        scores = raw[-ref.LOGITS:]
        first, second = ref.score(scores)
        choice = int(np.argmax(point["logits"]))
        need(choice == first, f"argmax at {p}")
        if p >= len(ref.PROMPT)-1:
            need(choice != 0, f"unexpected EOS at {p}")
            decisions.append(choice)
        rows.append(dict(position=p, phase="prefill" if p < len(ref.PROMPT) else "decode",
                         input_id=token, bytes=len(raw), sha256=digest(raw), logits_sha256=digest(scores),
                         top1=first, top2=second, top1_f32le=scores[first*4:first*4+4].hex(),
                         top2_f32le=scores[second*4:second*4+4].hex()))
        kv_rows.append(digest(kv))
        combined.update(raw)
        logits.update(scores)
        history.update(kv)
        for layer, h in zip(point["layers"], residuals, strict=True):
            for field in h:
                h[field].update(layer[field].astype("<f4", copy=False).tobytes())
        for offset in np.flatnonzero(np.frombuffer(raw, "<u4") == 0x80000000):
            negative.append([p, int(offset)])
        if progress and (p+1) % 128 == 0:
            print(f"{p+1}/{count} ordered positions computed", file=sys.stderr, flush=True)
    keys, values = cache_hashes(seq.cache, count)
    return dict(steps=rows, generated_ids=decisions, input_ids=[r["input_id"] for r in rows],
                positions=count, fed_back_tokens=count-len(ref.PROMPT), last_selection_fed_back=False,
                last_generated_id=decisions[-1], checkpoint_bytes=count*ref.ROW,
                checkpoints_sha256=combined.hexdigest(), elements=count*ref.ROW//4,
                logits_bytes=count*ref.LOGITS, logits_sha256=logits.hexdigest(),
                negative_zero_count=len(negative), negative_zero_locations=negative,
                kv_steps=kv_rows, kv_sha256=history.hexdigest(), keys_sha256=keys, values_sha256=values,
                kv_steps_sha256=digest(b"".join(bytes.fromhex(v) for v in kv_rows)),
                residual_sha256=[{k: h.hexdigest() for k, h in layer.items()} for layer in residuals])


def match(record, fields, what):
    for k, expected in fields.items():
        need(k in record, f"{what} missing {k}")
        equal(record[k], expected, f"{what} {k}")


def compare_steps(result, full, hosts, wave):
    count = result["positions"]
    need(len(full["steps"]) == len(result["steps"]) == len(wave["steps"]) ==
         len(result["kv_steps"]) == count and all(len(h["steps"]) == count for h in hosts.values()),
         "step count")
    for p, row in enumerate(result["steps"]):
        match(full["steps"][p], row, f"Full position {p}")
        for schedule, h in hosts.items():
            match(h["steps"][p], row, f"Host {schedule} position {p}")
        fields = {k: row[k] for k in ("position", "input_id", "top1", "sha256", "logits_sha256")}
        match(wave["steps"][p], dict(fields, kv_sha256=result["kv_steps"][p], kv_write_bytes=KV_BYTES),
              f"wave position {p}")


def compare(result, full, hosts, wave, metadata):
    equal(sorted(hosts), ["paired", "pipeline"], "Host schedules")
    equal(result["positions"], ref.LIMIT, "positions")
    compare_steps(result, full, hosts, wave)
    common = {k: result[k] for k in ("input_ids", "generated_ids", "positions", "checkpoint_bytes",
                                     "checkpoints_sha256")}
    match(full, common, "Full")
    match(full, {k: result[k] for k in ("elements", "fed_back_tokens", "last_selection_fed_back",
                                        "last_generated_id", "logits_bytes", "logits_sha256",
                                        "negative_zero_count", "negative_zero_locations")}, "Full")
    for schedule, h in hosts.items():
        match(h, common, "Host "+schedule)
    match(wave, {k: result[k] for k in ("checkpoints_sha256", "kv_sha256")}, "wave")
    for field, filename in zip(("keys_sha256", "values_sha256"), ref.MATRICES, strict=True):
        match(metadata["sha256"], {filename: result[field]}, "Full KV")


def verify(result, runs, precision):
    name = "canonical-"+precision
    image = assets.WEIGHTS[precision[:2]]
    long = runs/"dc076eb/long"
    full = ref.index(long/"full512.json", name)
    match(full, dict(image_sha256=image, norm_policy="resident", schedule="pipeline",
                     replayed_ids=[]), "Full")
    review = accounts.read_document(long/"summary.json", accounts.LONG)
    match(review, dict(reference_sha256=ref.INDEX, complete=True), "Host summary")
    pins = {"Full": ref.INDEX, "Host": accounts.LONG, "attention": ATTENTION, "wave": WAVES[precision]}
    hosts = {}
    for schedule in ("pipeline", "paired"):
        filename = f"{name}-{schedule}.json"
        pins[schedule] = review["inputs"][filename]
        payload = accounts.read_document(long/filename, pins[schedule])
        match(payload, dict(transport="host", norm_policy="stream", hardware_verified=False), filename)
        match(payload["config"], dict(prompt_ids=ref.PROMPT, image_sha256=image, precision=precision,
                                      eos_id=0, max_new_tokens=ref.LIMIT-len(ref.PROMPT)+1,
                                      schedule=schedule), filename)
        hosts[schedule] = payload["host"]
        match(hosts[schedule], dict(ok=True, schedule=schedule, precision=precision, image_sha256=image,
                                    stop_reason="max_new_tokens"), filename)
    wave = accounts.read_document(runs/"ba4c83e"/precision/"52000000.json", pins["wave"])
    match(wave["header"], dict(precision=precision, data_Bps=52000000, schedule="paired",
                               norm_policy="stream"), "wave")
    attention = runs/"3c78dcc/attention"
    info = accounts.read_document(attention/"summary.json", ATTENTION)
    match(info, dict(full_sha256=ref.INDEX, complete=True), "attention summary")
    pins["metadata"] = info["cases"][name]["metadata_sha256"]
    metadata = accounts.read_document(attention/"vectors"/name/"metadata.json", pins["metadata"])
    match(metadata, dict(name=name, byte_order="little", dtype="f32", order="C"), "KV metadata")
    match(metadata["shapes"], {k: [ref.LAYERS, ref.HV, ref.LIMIT, ref.D] for k in ref.MATRICES}, "KV")
    match(metadata["source"], dict(full512_sha256=ref.INDEX, precision=precision,
                                   image_sha256=image, checkpoints_sha256=full["checkpoints_sha256"],
                                   logits_sha256=full["logits_sha256"],
                                   validation_sha256=full["validation_sha256"]), "KV source")
    compare(result, full, hosts, wave, metadata)
    return pins


def summarize(result, precision, pins):
    report = {k: v for k, v in result.items() if k not in ("steps", "kv_steps", "input_ids", "generated_ids")}
    for key in ("input_ids", "generated_ids"):
        report[key+"_sha256"] = digest(assets.canonical(result[key]))
    report.update(schema="siant-ordered-greedy-512-1", precision=precision, positions=ref.LIMIT,
                  prompt_ids=ref.PROMPT, selections=len(result["generated_ids"]), kv_bytes=ref.LIMIT*KV_BYTES,
                  oracle_sha256=ORACLE, image_sha256=assets.WEIGHTS[precision[:2]],
                  model_manifest_sha256=assets.MANIFESTS[precision[:2]], archives_sha256=pins,
                  matched=["Full/pipeline/resident", "Host/paired/stream", "Host/pipeline/stream",
                           "Full/KV-matrices", "wave/paired/stream/numerical-only"],
                  hardware_verified=False, native_comparison=False,
                  samples=[dict(result["steps"][i], kv_sha256=result["kv_steps"][i]) for i in PICKS])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True, help="canonical 93efa2f097d5 directory")
    parser.add_argument("--runs", type=Path, required=True, help="root of the three small archive subsets")
    parser.add_argument("--precision", choices=WAVES, required=True)
    args = parser.parse_args()
    p = args.precision
    path = args.models/p/"manifest.json"
    assets.locked(Path(cpu.__file__), ORACLE)
    assets.locked(path, assets.MANIFESTS[p[:2]])
    model = cpu.Image(path)
    need(model.precision == p and model.spec["image"]["sha256"] == assets.WEIGHTS[p[:2]], "model identity")
    # Only consult the archives after the last independent decision.
    result = generate(cpu.Sequence(model), progress=True)
    pins = verify(result, args.runs, p)
    print(assets.canonical(summarize(result, p, pins)).decode())


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, IndexError) as exc:
        sys.exit(f"ordered greedy rejected: {exc}")
