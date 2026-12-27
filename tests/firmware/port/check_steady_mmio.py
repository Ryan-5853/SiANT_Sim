#!/usr/bin/env python3
"""Compare complete paired HAL19 observations. No model, programs or external data are executed."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT/"tools/models"))
import siant_image as assets

require = assets.require
ELF = {0: "404ce214dba12d23e990e4dc9e9d7a7fa2754714bf48f00737ba2a501bdd9301",
       2: "43eef7afd33f30384674d753dc798b1056aa7d839bf076483f93b15e898bd152"}
WIDTHS = {"r1", "r2", "r4", "w1", "w2", "w4"}
FLAGS = dict(physical_protocol=None, external_access=False, deployable=False,
             hardware_verified=False, startup=False)


def encode(data):
    return (json.dumps(data, indent=2, sort_keys=True, allow_nan=False)+"\n").encode("ascii")


def sha(data):
    return sha256(data).hexdigest()


def same(a, b, message):
    # Python equality alone cannot distinguish 0 from False.
    require(encode(a) == encode(b), message)


def expect(data, expected, message):
    same({key: data[key] for key in expected}, expected, message)


def blob(path, n):
    with assets.checked_open(path, size=n) as f:
        value = f.read(n+1)
    require(len(value) == n, "short or growing snapshot")
    return value


def read(path):
    with assets.checked_open(path, limit=2 << 20) as f:
        value = f.read((2 << 20)+1)
    data = assets.read_json(value)
    require(value == encode(data), "noncanonical observation")
    return data


def check_header(root, mode):
    require(root.is_dir() and not root.is_symlink(), "missing run")
    origin = read(root/"origin.json")
    report = read(root/"report.json")
    cfg = origin["config"]
    n, interval, rx = cfg["positions"], cfg["interval"], cfg["rx"]
    require(type(n) is int and 1 <= n <= 512 and type(interval) is int and interval in (8, 16)
            and type(rx) is int and rx in ELF, "invalid run size or route")
    empty = {s: sha(b"") for s in ("keys.bin", "values.bin")}
    expect(cfg, dict(mmio=mode, mode="hal", norm_policy="stream", past=0, sha256=empty), "initial state")
    expect(report, dict(FLAGS, mmio=mode, mode="hal", rx=rx, schema="siant-fw-steady-v1", restores=0,
                        session_complete=True, full_context=n == 512, reference_compared=False, positions=n,
                        interval=interval), "invalid acceptance scope")
    expect(report, {k: v for k, v in origin.items() if k != "config"}, "origin differs from report")
    expect(report, {k: cfg[k] for k in ("schedule", "image_sha256", "name", "model", "precision", "norm_policy")},
           "configuration differs from report")
    header = report["header"]
    expect(header, dict(FLAGS, elf_sha256=ELF[rx], uart_rx_stream=rx, firmware="test_only",
                        node_id_source="test_wrap"), "unexpected firmware identity")
    files = report["runtime_files"]
    require(sha(encode(files)) == report["runtime_sha256"], "runtime inventory changed")
    expect(files, {"fixtures/config.json": sha(encode(cfg)), "fixtures/port.elf": ELF[rx],
                   "fixtures/steady_mmio.py": sha((HERE/"steady_mmio.py").read_bytes()),
                   "fixtures/firmware_feedback.py": sha((HERE/"steady_entry.py").read_bytes()),
                   "fixtures/weights.bin": report["image_sha256"], "fixtures/peer.so": header["hal19"]["peer_sha256"],
                   "fixtures/siant-fw-steady-plan": report["planner_sha256"],
                   "fixtures/keys.bin": sha(b""), "fixtures/values.bin": sha(b"")}, "unbound runtime")
    require(len(report["snapshots"]) == (n+interval-1)//interval, "missing intervals")
    return report, cfg


def inspect_nodes(cumulative, rx, previous):
    totals = []
    traces, stats = cumulative["mmio"], cumulative["observations"]
    require(len(traces) == len(stats["hal19"]["nodes"]) == 4, "incomplete node traces")
    expect(stats, dict(cpu="cortex-m7", mmio="synthetic", deployable=False, console="hal_usart3",
                       uart_rx_stream=rx), "wrong execution path")
    expect(stats["hal19"], dict(FLAGS, elf_sha256=ELF[rx], node_id_source="test_wrap"), "wrong CPU fixture")
    for j, (trace, node) in enumerate(zip(traces, stats["hal19"]["nodes"])):
        counts = trace["counts"]
        require({"r4", "w4", "w1"} <= counts.keys() <= WIDTHS and
                all(type(value) is int and value > 0 for value in counts.values()) and
                sum(counts.values()) == trace["accesses"] > previous[j], "bad access count or width")
        expect(node, dict(node_id=j, uart_rx_stream=rx, unset_node_rejected=True), "node identity")
        expect(node["bound"], dict(device_bits=19, read_address_bits=24, write_address_bits=24,
                                    window_base=list(range(0, 1 << 19, 65536)), window_bytes=65536,
                                    mdma_request=22), "unexpected aperture")
        require(node["uart_received"] == node["uart_replies"]*20 + 32*(2+node["hal_state"][11]) and
                node["diagnostic"][5] == node["hal_state"][11], "inconsistent execution count")
        for signature in (trace["guest_trace_sha256"], trace["page_state_sha256"], node["register_trace_sha256"]):
            require(len(signature) == 64 and bytes.fromhex(signature).hex() == signature, "invalid trace digest")
        totals.append(trace["accesses"])
    return totals


def pair(audit, pages):
    reports, cfgs = zip(*(check_header(root, mode) for root, mode in ((audit, "audit"), (pages, "pages"))))
    common_cfg = [{k: v for k, v in cfg.items() if k != "mmio"} for cfg in cfgs]
    same(*common_cfg, "unrelated configurations")
    first, second = reports
    # Only mode, its fixture digest, the runtime digest and the snapshot
    # digests can differ. Validate each separately before comparing payloads.
    for key in ("snapshots", "runtime_files", "runtime_sha256", "mmio"):
        require(key in first and key in second, "missing binding")
    same(*[{k: v for k, v in r.items() if k not in ("snapshots", "runtime_files", "runtime_sha256", "mmio")}
           for r in reports], "different session results")
    same(*[{k: v for k, v in r["runtime_files"].items() if k != "fixtures/config.json"} for r in reports],
         "different runtime bytes")
    n, interval = first["positions"], first["interval"]
    all_checks = sha256()
    totals = [0]*4
    initial = cfgs[0]["sha256"]
    for j, start in enumerate(range(0, n, interval)):
        end = min(start+interval, n)
        name = f"through-{end-1:03d}"
        records, checkpoint, final = [], None, None
        for root, r in zip((audit, pages), reports):
            directory = root/name
            require(directory.is_dir() and not directory.is_symlink(), "missing snapshot")
            part = read(directory/"report.json")
            same(r["snapshots"][j], dict(folder=name, count=end-start, past=start, report_sha256=sha(encode(part))),
                 "unbound snapshot")
            expect(part, dict(FLAGS, mmio=r["mmio"], runtime_sha256=r["runtime_sha256"], session_complete=False,
                              past=start, count=end-start, steps=r["steps"][start:end], initial_kv_sha256=initial,
                              schema="siant-fw-steady-snapshot-v1", restores=0, reference_compared=False),
                   "snapshot changed")
            raw = blob(directory/"checkpoints.bin", (end-start)*588288)
            require(sha(raw) == part["checkpoints_sha256"] and
                    (checkpoint is None or raw == checkpoint), "checkpoint bytes differ")
            for index, item in enumerate(part["steps"]):
                require(item["sha256"] == sha(raw[index*588288:(index+1)*588288]), "step SHA-256 mismatch")
            checkpoint = raw
            state_dir = directory/"next" if end < 512 else root/"terminal"
            require(state_dir.is_dir() and not state_dir.is_symlink(), "missing KV directory")
            state = {key: blob(state_dir/key, 90*end*256) for key in ("keys.bin", "values.bin")}
            require(final is None or state == final, "KV bytes differ")
            final = state
            same({k: sha(v) for k, v in state.items()}, part["final_kv_sha256"], "KV checksum mismatch")
            if end < 512:
                meta = read(state_dir/"metadata.json")
                require(sha(encode(meta)) == part["next_metadata_sha256"], "unbound next metadata")
                expect(meta, dict(past=end, sha256=part["final_kv_sha256"]), "wrong next metadata")
            else:
                require(part["next_metadata_sha256"] is None, "continuation after capacity")
            records.append({k: v for k, v in part.items() if k not in ("runtime_sha256", "mmio")})
        same(*records, f"observation mismatch after {end} positions")
        witness = records[0]["cumulative"]
        totals = inspect_nodes(witness, first["rx"], totals)
        initial = records[0]["final_kv_sha256"]
        all_checks.update(checkpoint)
        require(all_checks.hexdigest() == witness["checkpoints_sha256"], "cumulative checksum mismatch")
    same(witness, first["cumulative"], "incorrect final snapshot")
    require(all_checks.hexdigest() == first["checkpoints_sha256"] and initial == first["final_kv_sha256"],
            "bad final digest")
    return dict(FLAGS, schema="siant-steady-mmio-pair-v1", rx=first["rx"], positions=n,
                elf_sha256=first["header"]["elf_sha256"], checkpoints_sha256=all_checks.hexdigest(),
                compared_guest_accesses=sum(totals), nodes=witness["mmio"],
                report_sha256={r["mmio"]: sha(encode(r)) for r in reports},
                scope="aligned_observed_workload_only", numerical_reference_checked=False)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--pages", type=Path, required=True)
    opts = parser.parse_args()
    print(json.dumps(pair(opts.audit, opts.pages), sort_keys=True, allow_nan=False, indent=2))
