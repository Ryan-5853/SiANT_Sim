#!/usr/bin/env python3
"""Independent five-token F32 greedy replay against the compact Full and Host archives."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_ordered_greedy_512 as ordered
from check_ordered_greedy_512 import accounts, assets, cpu, digest, equal, match, need, ref

GENERATOR = "6bbabdc44e5557c66dd860aa267ad02d7efbfc663ef9df83141e6c433dda1cef"
NAME = "canonical-f32"
IMAGE = assets.WEIGHTS["f32"]
SCHEDULES = ("paired", "pipeline")
# Canonical Full KV matrices and continuous Host C residuals, acquired independently
# of this CPU run. See docs/progress/ordered-f32-512.md for the archived byte order.
ANCHORS = {
    "kv_sha256": "4920fb8c885f79f2a716b7347e4f9ebaeb2fd3ffc20dd25784ae7a507294b7b2",
    "kv_steps_sha256": "9b6a5bb351975a544e48a6277f0afc041e6548865f80ad7c45c297371c69ee84",
    "residuals_sha256": "92f0dfd6a4f0e472efdfa5b9d30a71d99573521de4bfa4ab697db62575bc1977",
}


def archives(runs):
    long = runs/"dc076eb/long"
    full = ref.index(long/"full512.json", NAME)
    match(full, dict(image_sha256=IMAGE, norm_policy="resident", schedule="pipeline",
                     replayed_ids=[]), "Full")
    review = accounts.read_document(long/"summary.json", accounts.LONG)
    match(review, dict(reference_sha256=ref.INDEX, complete=True), "Host summary")
    pins = {"Full": ref.INDEX, "Host": accounts.LONG, "attention": ordered.ATTENTION}
    hosts = {}
    for schedule in SCHEDULES:
        filename = f"{NAME}-{schedule}.json"
        pins[schedule] = review["inputs"][filename]
        report = accounts.read_document(long/filename, pins[schedule])
        match(report, dict(transport="host", norm_policy="stream", hardware_verified=False), filename)
        match(report["config"], dict(prompt_ids=ref.PROMPT, precision="f32", image_sha256=IMAGE,
                                     schedule=schedule, eos_id=0, max_new_tokens=508), filename)
        hosts[schedule] = report["host"]
        match(hosts[schedule], dict(ok=True, schedule=schedule, precision="f32", image_sha256=IMAGE,
                                    stop_reason="max_new_tokens"), filename)
    attention = runs/"3c78dcc/attention"
    info = accounts.read_document(attention/"summary.json", pins["attention"])
    match(info, dict(full_sha256=ref.INDEX, complete=True), "attention summary")
    pins["metadata"] = info["cases"][NAME]["metadata_sha256"]
    meta = accounts.read_document(attention/"vectors"/NAME/"metadata.json", pins["metadata"])
    match(meta, dict(name=NAME, byte_order="little", dtype="f32", order="C"), "KV metadata")
    match(meta["shapes"], {k: [ref.LAYERS, ref.HV, ref.LIMIT, ref.D] for k in ref.MATRICES}, "KV")
    match(meta["source"], dict(full512_sha256=ref.INDEX, precision="f32", image_sha256=IMAGE,
                              checkpoints_sha256=full["checkpoints_sha256"],
                              logits_sha256=full["logits_sha256"],
                              validation_sha256=full["validation_sha256"]), "KV source")
    return full, hosts, meta, pins


def residuals_hash(layers):
    need(len(layers) == ref.LAYERS, "residual layer count")
    return digest(b"".join(bytes.fromhex(layer[k]) for layer in layers for k in ("h", "x")))


def compare(result, full, hosts, meta):
    equal(sorted(hosts), list(SCHEDULES), "Host schedules")
    equal(result["positions"], ref.LIMIT, "positions")
    rows = result["steps"]
    need(len(rows) == len(result["kv_steps"]) == ref.LIMIT, "CPU step count")
    common = {k: result[k] for k in ("input_ids", "generated_ids", "positions", "checkpoint_bytes",
                                     "checkpoints_sha256")}
    for source, archive in (("Full", full), *hosts.items()):
        need(len(archive["steps"]) == ref.LIMIT, source+" step count")
        for p, row in enumerate(rows):
            match(archive["steps"][p], row, f"{source} position {p}")
        match(archive, common, source)
    match(full, {k: result[k] for k in ("elements", "fed_back_tokens", "last_selection_fed_back",
                                        "last_generated_id", "logits_bytes", "logits_sha256",
                                        "negative_zero_count", "negative_zero_locations")}, "Full")
    for field, filename in zip(("keys_sha256", "values_sha256"), ref.MATRICES, strict=True):
        match(meta["sha256"], {filename: result[field]}, "Full KV")
    steps = digest(b"".join(bytes.fromhex(v) for v in result["kv_steps"]))
    equal(steps, result["kv_steps_sha256"], "KV row order")
    residuals = residuals_hash(result["residual_sha256"])
    match(dict(kv_sha256=result["kv_sha256"], kv_steps_sha256=steps, residuals_sha256=residuals),
          ANCHORS, "independent F32 archive")
    return residuals


def summarize(result, pins, residuals):
    report = {k: v for k, v in result.items() if k not in ("steps", "kv_steps", "input_ids", "generated_ids")}
    for key in ("input_ids", "generated_ids"):
        report[key+"_sha256"] = digest(assets.canonical(result[key]))
    report.update(schema="siant-ordered-f32-512-1", precision="f32", prompt_ids=ref.PROMPT,
                  selections=len(result["generated_ids"]), kv_bytes=ref.LIMIT*ordered.KV_BYTES,
                  oracle_sha256=ordered.ORACLE, generator_sha256=GENERATOR, image_sha256=IMAGE,
                  model_manifest_sha256=assets.MANIFESTS["f32"], archives_sha256=pins,
                  residuals_sha256=residuals, hardware_verified=False, native_comparison=False,
                  matched=["Full/pipeline/resident", "Host/paired/stream", "Host/pipeline/stream",
                           "Full/KV-matrices", "Full/KV-position-order", "Host/residuals"],
                  samples=[dict(result["steps"][i], kv_sha256=result["kv_steps"][i]) for i in ordered.PICKS])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--models", type=Path, required=True, help="canonical 93efa2f097d5 directory")
    parser.add_argument("--runs", type=Path, required=True, help="root of dc076eb and 3c78dcc archives")
    args = parser.parse_args()
    path = args.models/"f32/manifest.json"
    assets.locked(Path(ordered.__file__), GENERATOR)
    assets.locked(Path(cpu.__file__), ordered.ORACLE)
    assets.locked(path, assets.MANIFESTS["f32"])
    model = cpu.Image(path)
    need(model.precision == "f32" and model.spec["image"]["sha256"] == IMAGE, "model identity")
    result = ordered.generate(cpu.Sequence(model), progress=True)
    full, hosts, metadata, pins = archives(args.runs)
    residuals = compare(result, full, hosts, metadata)
    print(assets.canonical(summarize(result, pins, residuals)).decode())


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, IndexError) as exc:
        sys.exit(f"ordered F32 rejected: {exc}")
