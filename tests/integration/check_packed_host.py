#!/usr/bin/env python3
"""Independent joins between the packed C run, both Full runs and the old host.

Use the published hashes. Negative controls change observations *after*
loading and exercise the cross-checks without recomputing trust from them.
"""
from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from packed_host import BASELINE, FIRST, KV_BYTES, ROUTES
from firmware_512 import require, file_hash, PROMPT, MODEL, WEIGHTS, CANON, PINS

LINKS = (52000000, 64000000)
SOURCES = {"siant_image": "tools/models/siant_image.py", "fw_replay": "tests/firmware/replay.py",
           "firmware_feedback": "tests/integration/firmware_feedback.py",
           "runner": "tests/integration/packed_host.py", "feedback": "tests/integration/firmware_512.py"}


def read(path, digest):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size < 4 << 20,
            f"invalid size or type {path.name}")
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == digest, f"incorrect SHA-256 {path.name}")
    return json.loads(raw)


def same(a, b):
    return json.dumps(a, allow_nan=False, sort_keys=True) == json.dumps(b, allow_nan=False, sort_keys=True)


def check_row(current, tx, old, sim, i):
    require(current["position"] == i == tx["position"] == sim["position"], "different position")
    require(same(current, dict(old, batches=tx["frames"]))
            and all(sim[k] == current[k] for k in ("input_id","top1","sha256","logits_sha256")),
            f"numerical record {i}")
    require(tx["frames"] == sim["frames"] == old["batches"]-1200 == 8386+270*(i//128)
            and tx["requests_sha256"] == sim["request_sha256"]
            and tx["replies_sha256"] == sim["reply_sha256"]
            and tx["kv_sha256"] == sim["kv_sha256"], f"workload hashes {i}")
    counts = tx["by_endpoint"]
    require(set(counts) == {str(k) for k in ROUTES} and
            all(type(v) is int and v > 0 for v in counts.values()), "endpoint counts")
    mcu = sum(counts[str(k)] for k in range(4))
    peer = sum(counts[str(k+128)] for k in range(4))
    require(mcu == tx["mcu_frames"] == sim["mcu_frames"] and mcu+peer == tx["frames"]
            and tx["mcu_request_bytes"] + 52*mcu == sim["uart_bytes"]
            and tx["mcu_request_bytes"] == 20*mcu+32*sim["mcu_records"]
            and tx["records"] == sim["mcu_records"]+peer
            and tx["request_bytes"] == sim["request_bytes"] == tx["mcu_request_bytes"]+52*peer
            and tx["reply_bytes"] == sim["reply_bytes"] == 52*(mcu+peer)
            and mcu+15 <= sim["mcu_records"] <= 16*mcu
            and tx["peak"] == sim["record_peak"] == 16, f"v0.1 accounting {i}")


def join(result, original, simulations, *, count=512):
    require(count in (7,512) and set(simulations) == set(LINKS), "expected both rates")
    schema = "siant-packed-host-512-v1" if count == 512 else "siant-packed-host-smoke7-v1"
    require(result["schema"] == schema and result["transport"] == "host" and
            result["timed"] is result["deployable"] is result["hardware_verified"] is False
            and result["converter"] == CANON and result["norm_policy"] == "stream"
            and result["baseline_sha256"] == BASELINE, "wrong C scope")
    meta = dict(model="smollm2", precision="w4a8", schedule="paired", prompt_ids=list(PROMPT),
                eos_id=0, max_new_tokens=count-4, image_sha256=PINS[CANON, "w4a8"])
    require(same(meta, result["config"]), "run configuration")
    host = result["host"]
    traffic = result["traffic"]
    work = traffic["work"]
    steps = traffic["steps"]
    raw = original["host"]
    require(host["ok"] is True and host["hardware_verified"] is host["deployable"] is False
            and host["positions"] == len(host["steps"]) == len(steps) == count
            and host["model_id"] == MODEL and host["stop_reason"] == "max_new_tokens"
            and host["sampling"] == "host_greedy_cluster_ddr_f32le"
            and host["generated_ids"] == raw["generated_ids"][:count-4]
            and host["input_ids"] == list(PROMPT) + host["generated_ids"][:-1]
            and host["input_ids"] == raw["input_ids"][:count], "selection history")
    require(all(host[k] == raw[k] for k in ("layout_sha256","model_id","precision","image_sha256",
            "schedule","nodes","ddr_bytes","windows","objects","logits_address","vocab","seed_bytes"))
            and host["seed_bytes"] == WEIGHTS["w4a8"]+131072 and host["nodes"] == 4
            and host["windows"] == 8 and host["ddr_bytes"] == 106697216, "layout")
    require(host["checkpoint_bytes"] == 588288*count and host["checkpoints"] == count*333
            and traffic["kv_bytes"] == KV_BYTES*count and result["saved_work_frames"] == 1200*count
            and (steps[0]["requests_sha256"],steps[0]["replies_sha256"]) == FIRST, "stored coverage")
    for k in ("frames","request_bytes","reply_bytes","records","mcu_frames","mcu_request_bytes"):
        require(work[k] == sum(step[k] for step in steps), "total "+k)
    frames = work["frames"]
    routes = {str(k): sum(step["by_endpoint"][str(k)] for step in steps) for k in ROUTES}
    require(frames == host["workload_batches"] == host["frames"]-16 == sum(routes.values())
            and routes == work["by_endpoint"] == host["workload_by_endpoint"]
            and host["commands"]-host["frames"]-host["checkpoints"] ==
                raw["commands"]-raw["frames"]-raw["checkpoints"]
            and host["mcu_bytes"]["received"] == work["mcu_request_bytes"] + 8*52
            and host["mcu_bytes"]["replies"] == work["mcu_frames"]+8
            and work["peak"] == 16, "frame totals including startup")
    sent = host["mcu_bytes"]["by_node"]
    require(len(sent) == 4 and sum(sent) == host["mcu_bytes"]["received"]
            and sum(n//2048 for n in sent) == host["mcu_bytes"]["wraps"], "MCU receive rings")
    for link, full in simulations.items():
        require(full["header"]["data_Bps"] == link and full["layout_sha256"] == host["layout_sha256"]
                and len(full["steps"]) == 512, "different timing case")
        sim = full["steps"][:count]
        for i, (current, tx, old, record) in enumerate(zip(host["steps"], steps, raw["steps"][:count], sim, strict=True)):
            check_row(current, tx, old, record, i)
        for k in ("dma_commits","dma_segments","load_bytes","store_bytes"):
            require(host[k] == sum(step[k] for step in sim), f"different {k}")
        require(host["prefetch_bytes"] == host["load_bytes"] and host["flush_bytes"] == host["store_bytes"],
                "fabric imbalance")
        if count == 512:
            require(full["checkpoints_sha256"] == host["checkpoints_sha256"] == raw["checkpoints_sha256"]
                    and full["kv_sha256"] == traffic["kv_sha256"]
                    and full["request_sha256"] == work["requests_sha256"]
                    and full["reply_sha256"] == work["replies_sha256"], "ordered digests")
            require(host["dma_segments"] == raw["dma_segments"] and
                    host["dma_commits"] == raw["dma_commits"]-720*count and
                    host["load_bytes"] == raw["load_bytes"] and host["store_bytes"] == raw["store_bytes"]
                    and work["mcu_frames"] == raw["mcu_bytes"]["replies"]-8-480*count
                    and raw["mcu_bytes"]["received"]-host["mcu_bytes"]["received"] == (96128-52*480)*count,
                    "unexpected change to the original C workload")
    return dict(positions=count, compared=count*147072, selections=count-4,
                checked_endpoints=len(routes), work_frames=frames, kv_bytes=traffic["kv_bytes"],
                saved_batches=result["saved_work_frames"], saved_uart_bytes=96128*count,
                checkpoints_sha256=host["checkpoints_sha256"], requests_sha256=work["requests_sha256"],
                replies_sha256=work["replies_sha256"], hardware_verified=False)


def controls(result, old, simulations):
    def corrupt(path, value):
        changed = deepcopy(result)
        node = changed
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = value
        try:
            join(changed, old, simulations)
        except ValueError:
            return
        raise AssertionError(f"unexpected acceptance at {path}")
    for key in ("hardware_verified","timed","deployable"):
        corrupt((key,), True)
    for key in ("frames", "checkpoints", "dma_segments", "prefetch_bytes", "store_bytes"):
        corrupt(("host",key), 0)
    for k in ("load_bytes","dma_commits"):
        corrupt(("host",k), old["host"][k]+1)
    corrupt(("host","generated_ids",507), -1)
    corrupt(("host","steps",127,"input_id"), -1)
    corrupt(("host","steps",128,"top1_f32le"), "00")
    corrupt(("host","steps",255,"top2"), -1)
    corrupt(("host","steps",384,"position"), 383)
    corrupt(("host","steps",511,"logits_sha256"), "")
    for i, k in enumerate(("kv_sha256", "requests_sha256", "replies_sha256", "peak",
                           "request_bytes", "reply_bytes", "records", "mcu_request_bytes")):
        corrupt(("traffic","steps",i*64,k), 0)
    corrupt(("traffic","steps",511,"by_endpoint","128"), 0)
    corrupt(("traffic","work","frames"), old["host"]["frames"])
    for key in ("kv_sha256", "kv_bytes"):
        corrupt(("traffic",key), "")
    corrupt(("traffic","work","requests_sha256"), "0"*64)
    corrupt(("host","checkpoints_sha256"), "0"*64)
    for rate in LINKS:
        changed = deepcopy(simulations)
        changed[rate]["steps"][511]["request_sha256"] = "0"*64
        try:
            join(result, old, changed)
        except ValueError:
            continue
        raise AssertionError("unbound rate")


def source_files(result):
    for key, name in SOURCES.items():
        path = HERE.parents[1]/name
        require(result["provenance"][key+"_sha256"] == file_hash(path), "changed source "+name)


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("full", "host", "baseline"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--host-sha256", required=True)
    parser.add_argument("--index-sha256", required=True)
    parser.add_argument("--negative", action="store_true")
    args = parser.parse_args()
    index = read(args.full/"index.json", args.index_sha256)
    require(index["positions"] == 512 and index["mode"] == "Full" and
            index["source_sha256"] == BASELINE and index["image_sha256"] == PINS[CANON, "w4a8"] and
            index["schema"] == "siant-packed-w4-full-1" and index["hardware_verified"] is False,
            "invalid Full archive index")
    cases = {k: read(args.full/f"{k}.json", index["result_sha256"][str(k)]) for k in LINKS}
    result, old = read(args.host, args.host_sha256), read(args.baseline, BASELINE)
    source_files(result)
    stats = join(result, old, cases)
    if args.negative:
        controls(result, old, cases)
    print(json.dumps(stats, sort_keys=True))


if __name__ == "__main__":
    main()
