"""Prove both four-node schedules with C firmware, comparing every physical response and result byte."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tools/models"))
from siant_image import BALANCE, DIGESTS, MODEL, ROW_IMAGE, read_json, require


KINDS = ("f32", "w8a8", "w4a8")
REAL_IDS = [504, 3575, 282, 4649, 314, 7042, 30]
TINY_IDS = [2, 5, 7, 1, 9]

# Independent regression anchors for a single numerical position on the locked lab-4
# pipeline. These counters refer to functional transfers, without timing or retries.
STATS = {
    # (work, seeds, reads, writes, segments, commits)
    "smollm2": ((24963, 538191104, 541506816, 1468416, 136859, 12001),
                (14218, 135570176, 138884164, 1468416, 37804, 6642),
                (14218, 82486016, 85800004, 1468416, 24964, 6642)),
    "tiny": ((2925, 83072, 478720, 24320, 1327, 1327),
             (3540, 23936, 182580, 24320, 1632, 1632),
             (3540, 14720, 136500, 24320, 1632, 1632)),
}
# The first W8 position contains no reductions over earlier KV. Keep a byte anchor
# on the Linux reference build in addition to schedule-to-schedule comparison.
LAB_W8 = "8f89582ce139de75533af48f4266e92c67c89bad9b9cd8f61fbab573135dc062"
LAB_ROW_FIT = "12d097a945273a97e1d23ede27b1720dc82c0ab82d59e5a196e474aa5ac3345f"
LAB_BALANCED = {
    "w8a8": "1b29ff3dd12a263ff68565a2555354b08fe04c61e67505bdb1a605ca3c26f895",
    "w4a8": "f6209a7d54afeb7b527198a1ec9a4ea5a1896186ecb787aa65e182ecd3de5496",
}
FIELDS = ("workload_batches", "seed_bytes", "load_bytes", "store_bytes", "dma_segments", "dma_commits")
TOTALS = ("frames", "commands", *FIELDS, "checkpoints", "checkpoint_bytes", "positions")


def run(executable, args, *, timeout=600):
    result = subprocess.run([sys.executable, "-B", executable, *args], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    require(result.returncode == 0, f"{executable.name}: {result.stderr[-1200:]} {result.stdout[-1400:]}")
    return result.stdout.encode("utf-8")


def verify(meta, result, model, precision, schedule, ids, strict, *, balanced=False, row_fit=False):
    real = model == "smollm2"
    require(result["ok"] is True and result["hardware_verified"] is False and
            result["nodes"] == 4 and result["windows"] == 8, "not the four-node C interpreter")
    require(meta["input_ids"] == ids and meta["schedule"] == schedule and meta["norm_policy"] == "stream"
            and meta["numeric"] is True and meta["timed"] is False, "unexpected trace plan")
    require(meta["precision"] == result["precision"] == precision and
            meta["model_id"] == result["model_id"] == (MODEL if real else model), "model mismatch")
    expected = DIGESTS[precision] if real else None
    if real and row_fit:
        require(precision == "w4a8" and not balanced, "only W4 uses a fitted row table")
        expected = ROW_IMAGE
    elif real and balanced:
        require(precision in BALANCE, "no balanced image for this precision")
        expected = BALANCE[precision]["image_sha256"]
    require(meta["image_sha256"] == expected, "different weight image")
    require(result["positions"] == len(ids) and result["checkpoints"] == len(ids)*(333 if real else 19)
            and result["checkpoint_bytes"] == len(ids)*(588288 if real else 1792), "incomplete checkpoints")
    require(result["workload_batches"] == result["frames"]-16 and
            result["commands"] > result["frames"]+result["checkpoints"], "incomplete cold start")
    for key in ("commands", "workload_batches", "seed_bytes", "checkpoint_bytes", "layout_sha256", "replay_sha256"):
        require(meta[key] == result[key], "producer/consumer mismatch: "+key)
    counts = result["workload_by_endpoint"]
    routes = {str(first+i) for i in range(4) for first in (0, 128)}
    require(set(counts) == routes and min(counts.values()) > 0 and
            sum(counts.values()) == result["workload_batches"], "missing route")
    require(result["load_bytes"] == result["prefetch_bytes"] > 0 and
            result["store_bytes"] == result["flush_bytes"] > 0 and
            result["dma_segments"] >= result["dma_commits"] > 0, "unbalanced DMA/Fabric")
    base = STATS["smollm2" if real else "tiny"][KINDS.index(precision)]
    require(result["seed_bytes"] == base[1], "seeds changed")
    if schedule == "pipeline" and (not real or len(ids) == 1):
        require(tuple(result[k] for k in FIELDS) == base, "pipeline resource accounting drift")
    if real and len(ids) == 1 and strict:
        if row_fit:
            require(result["checkpoints_sha256"] == LAB_ROW_FIT, "locked fitted result changed")
        elif balanced:
            require(result["checkpoints_sha256"] == LAB_BALANCED[precision], "locked balanced result changed")
        elif precision == "w8a8":
            require(result["checkpoints_sha256"] == LAB_W8, "locked Linux W8A8 result bytes changed")


def case(args, model, precision, schedule, *, audit=None, balanced=False, row_fit=False):
    real = model == "smollm2"
    ids = REAL_IDS[:args.positions] if real else TINY_IDS
    with tempfile.TemporaryDirectory(prefix="siant-replay-", dir=args.scratch) as scratch:
        dst = Path(scratch)/"capture"
        export = ["--model", model, "--precision", precision, "--schedule", schedule,
                  "--ids", ",".join(map(str, ids)), "--output", dst]
        if real:
            export.extend(["--manifest", args.images/precision/"manifest.json"])
        run(args.exporter, export)
        data = (dst/"metadata.json").read_bytes()
        meta = read_json(data)
        result = read_json(run(ROOT/"tests/firmware/replay.py", [args.driver, dst, "--progress", "0"]))
        require(result["metadata_sha256"] == hashlib.sha256(data).hexdigest(), "metadata changed")
        verify(meta, result, model, precision, schedule, ids, args.strict, balanced=balanced, row_fit=row_fit)
        if audit:
            audit(dst, result, schedule)
        result.update(schedule=schedule, input_ids=ids, image_sha256=meta["image_sha256"])
        print(model, precision, schedule, result["frames"], result["checkpoints_sha256"], flush=True)
        return result


def suite(args):
    cases = []
    require(args.images or not args.real_only, "--real-only needs --images")
    models = [] if args.real_only else ["tiny-dense", "tiny-zero"]
    if args.images:
        models.append("smollm2")
    for model in models:
        for precision in KINDS:
            pipe, pair = (case(args, model, precision, s) for s in ("pipeline", "paired"))
            for field in ("checkpoints_sha256", "checkpoint_bytes", "seed_bytes", "checkpoints"):
                require(pipe[field] == pair[field], "schedule changed "+field)
            require(pair["workload_batches"] < pipe["workload_batches"], "paired work did not decrease")
            require(pair["replay_sha256"] != pipe["replay_sha256"], "same replay for two schedules")
            cases.extend((pipe, pair))
    totals = {s: {k: sum(c[k] for c in cases if c["schedule"] == s) for k in TOTALS}
              for s in ("pipeline", "paired")}
    report = dict(kind="four-node-c-replay", schema_version=1, hardware_verified=False, timed=False,
                  numeric=True, all_matched=True, totals=totals, cases=cases)
    if args.output:
        with args.output.open("x", encoding="utf-8") as fp:
            json.dump(report, fp, indent=2, allow_nan=False)
            fp.write("\n")
    print(json.dumps(totals))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--driver", type=Path, required=True, help="trusted build of libsiant-fw-replay.so")
    p.add_argument("--exporter", type=Path, required=True, help="trusted build of siant-export-replay")
    p.add_argument("--images", type=Path, help="add SmolLM2 using locked f32/w8a8/w4a8 images")
    p.add_argument("--positions", type=int, default=1, choices=range(1, 8), help="SmolLM2 forced length")
    p.add_argument("--strict", action="store_true", help="also check the Ubuntu reference W8 hash at position 0")
    p.add_argument("--real-only", action="store_true", help="skip Tiny cases")
    p.add_argument("--output", type=Path, help="save JSON evidence in a fresh file")
    p.add_argument("--scratch", type=Path, help="parent for one transient capture (up to 1.2 GiB)")
    suite(p.parse_args())
