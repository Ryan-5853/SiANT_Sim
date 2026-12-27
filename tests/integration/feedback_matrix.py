"""Reconcile live C, Cortex-M7, posthoc and CPU evidence without running the models."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from check_feedback import SCHEMA, arm, host, live, verify_chain
from siant_image import (BALANCE, BALANCE_CONVERTER, DIGESTS, ROW_CONVERTER, ROW_IMAGE,
                         canonical, checked_open, read_json, require)


KINDS = {
    "tiny-zero": (None, dict.fromkeys(host.KINDS)),
    "tiny-dense": (None, dict.fromkeys(host.KINDS)),
    "canonical": ("siant-bf16-v1", DIGESTS),
    "balanced": (BALANCE_CONVERTER, {k: v["image_sha256"] for k, v in BALANCE.items()}),
    "fitted": (ROW_CONVERTER, {"w4a8": ROW_IMAGE}),
}
TOTALS = ("positions", "workload_batches", "mcu_frames", "dma_segments", "dma_commits",
          "checkpoint_bytes", "checkpoints", "uart_wraps", "received", "elements")


def same(actual, expected, msg):
    require(canonical(actual) == canonical(expected), msg)


def digest(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "bad SHA-256")


def check_host(r, config, real):
    verify_chain(config, r)
    for key in ("replies_sha256", "replay_sha256", "layout_sha256", "checkpoints_sha256"):
        digest(r[key])
    for key in (*host.TOTALS, "flush_bytes", "prefetch_bytes", "ddr_bytes", "objects", "logits_address"):
        require(type(r[key]) is int and r[key] > 0, key)
    require(r["nodes"] == 4 and r["windows"] == 8 and
            r["logits_address"] + 4*r["vocab"] <= r["ddr_bytes"] <= 1 << 30 and
            r["frames"] == r["workload_batches"] + 16 and r["commands"] > r["frames"] + r["checkpoints"] and
            r["load_bytes"] == r["prefetch_bytes"] and r["store_bytes"] == r["flush_bytes"] and
            r["dma_segments"] >= r["dma_commits"], "resource accounting differs")
    base = host.STATS["smollm2" if real else "tiny"][host.KINDS.index(config["precision"])]
    require(r["seed_bytes"] == base[1], "wrong cold start")
    by_ep = r["workload_by_endpoint"]
    require(set(by_ep) == {str(i+j) for i in (0, 128) for j in range(4)}
            and all(type(n) is int and n > 0 for n in by_ep.values())
            and sum(by_ep.values()) == r["workload_batches"], "bad endpoint totals")
    traffic = r["mcu_bytes"]
    sizes = traffic["by_node"]
    require(type(sizes) is list and len(sizes) == 4, "bad MCU count")
    for i, n in enumerate(sizes):
        frames = by_ep[str(i)] + 2
        require(type(n) is int and 52*frames <= n <= 532*frames and (n-20*frames) % 32 == 0,
                "impossible wire bytes")
    same(traffic, dict(by_node=sizes, received=sum(sizes), wraps=sum(n//2048 for n in sizes),
                       replies=sum(by_ep[str(i)] for i in range(4))+8), "MCU wire totals")


def check_oracles(row, real):
    r, ref, post = row["host"], row["reference"], row["posthoc"]
    for k in ("replies_sha256", "replay_sha256", "checkpoints_sha256"):
        require(r[k] == post[k], "posthoc mismatch at "+k)
    digest(post["metadata_sha256"])
    require(type(ref["elements"]) is int and ref["elements"]*4 == r["checkpoint_bytes"], "reference count")
    if real:
        require(ref["kind"] == "siant-numpy-ordered-binary32-v1" and
                ref["checkpoints_sha256"] == r["checkpoints_sha256"], "CPU reference changed")
        states = [{key: value for key, value in step.items() if key not in ("phase", "batches", "checkpoints")}
                  for step in r["steps"]]
        same(ref["states"], states, "per-position CPU state")
    else:
        require(ref["kind"] == "siant-tiny-cache-free" and ref["numeric_valid"] is True and
                ref["atol"] == 1e-4 and ref["rtol"] == 1e-3 and ref["first_mismatch"] is None
                and ref["max_abs_error"] >= 0, "Tiny reference changed")
        same(ref["predictions"], [s["top1"] for s in r["steps"]], "Tiny predictions")


def check_record(row, group, precision, schedule, images):
    real = not group.startswith("tiny-")
    model = "smollm2" if real else group
    converter, weights = KINDS[group]
    require(row["schema"] == SCHEMA and row["transport"] == "all" and row["converter"] == converter and
            row["hardware_verified"] is row["deployable"] is row["timed"] is False, "wrong run type")
    same(row["config"], dict(model=model, schedule=schedule, precision=precision, prompt_ids=live.PROMPTS[model],
                             max_new_tokens=3, eos_id=live.EOS[model], image_sha256=weights[precision]),
         "unexpected run profile")
    r = row["host"]
    check_host(r, row["config"], real)
    check_oracles(row, real)
    require(len(row["arm"]) == 3, "three M7 routes required")
    transports = set()
    for route, evidence in zip((None, 0, 2), row["arm"], strict=True):
        header, extra = evidence["image"], evidence["extra"]
        require(not extra.keys() & r.keys(), "overridden common fields")
        arm.compare(header, dict(r, **extra), r, route, r["mcu_bytes"])
        key = "direct" if route is None else f"rx{route}"
        same(header, images.setdefault(key, header), "M7 image changed for "+key)
        if route is not None:
            require(extra["console"] == "native_usart3", "bad UART model")
        transports.add(extra["transport_sha256"])
    require(len(transports) == 1, "UART changed M7 transfers")
    return dict(schedule=schedule, replay_sha256=r["replay_sha256"], replies_sha256=r["replies_sha256"],
                transport_sha256=transports.pop(), mcu_frames=r["mcu_bytes"]["replies"],
                received=r["mcu_bytes"]["received"], uart_wraps=r["mcu_bytes"]["wraps"],
                elements=row["reference"]["elements"], batches=[s["batches"] for s in r["steps"]],
                **{k: r[k] for k in ("positions", "workload_batches", "checkpoints", "checkpoint_bytes",
                                     "dma_segments", "dma_commits", "load_bytes", "store_bytes")})


def match_pair(name, records, stats):
    a, b = records
    fields = ("model_id", "precision", "image_sha256", "input_ids", "generated_ids", "stop_reason",
              "checkpoints_sha256", "seed_bytes", "positions", "checkpoints", "checkpoint_bytes", "vocab")
    for k in fields:
        same(a[k], b[k], name+" schedule changed "+k)
    states = [[{k: v for k, v in x.items() if k != "batches"} for x in r["steps"]] for r in (a, b)]
    same(states[0], states[1], name+" schedule changed steps")
    require(stats[1]["workload_batches"] < stats[0]["workload_batches"], "paired batch regression")
    return dict(name=name, steps=states[0], schedules=stats, **{k: a[k] for k in fields})


def collect(directory, tiny_only=False):
    cases, inputs, images = [], {}, {}
    for group, (_, weights) in KINDS.items():
        if tiny_only and not group.startswith("tiny-"):
            continue
        for precision in weights:
            base = f"{group}-{precision}"
            records, stats = [], []
            for schedule in ("pipeline", "paired"):
                filename = f"{base}-{schedule}.json"
                with checked_open(directory/filename, limit=1 << 20) as file:
                    data = file.read(1 << 20)
                inputs[filename] = sha256(data).hexdigest()
                row = read_json(data)
                stats.append(check_record(row, group, precision, schedule, images))
                records.append(row["host"])
            cases.append(match_pair(base, records, stats))
    require(len({h["sdk_sha256"] for h in images.values()}) == 1 and
            len({h["elf_sha256"] for h in images.values()}) == 3, "mixed SDK or duplicate builds")

    def total(group):
        data = [entry for case in cases if (case["image_sha256"] is None) == (group == "tiny")
                for entry in case["schedules"]]
        return dict(cases=len(data), routes=3*len(data), **{k: sum(row[k] for row in data) for k in TOTALS})

    return dict(schema="siant-feedback-matrix-v1", hardware_verified=False, timed=False, deployable=False,
                cases=cases, images=images, inputs=inputs, tiny=total("tiny"), smollm2=total("smollm2"))


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("directory", type=Path)
    p.add_argument("--tiny-only", action="store_true")
    p.add_argument("--output", type=Path, help="optional new report")
    args = p.parse_args()
    report = collect(args.directory, args.tiny_only)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(report, out, indent=2, allow_nan=False)
            out.write("\n")
    print(json.dumps({k: report[k] for k in ("tiny", "smollm2")}))


if __name__ == "__main__":
    main()
