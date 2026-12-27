#!/usr/bin/env python3
"""Review W4A8 first-position M7 receipts against the Full and C packet logs.

Only a single prefill position is covered by each M7 instance. The archive
contains receipts and raw checkpoints, not model weights. With --weights
each image load and the successful/short last slice are also checked in full.
"""
from argparse import ArgumentParser
from copy import deepcopy
from bisect import bisect_right
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import sys
from zlib import crc32

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from firmware_512 import require
from check_packed_host import read
from packed_host import FIRST

MANIFEST = "4384a57bfd7955007a5fec88e6e9ccb1a7694e61f47cd8d6b55cfc7dce375fe1"
IMAGE = "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c"
F32 = "c3b1863def65ebc67567f4c50d19c22a7b2bd9d8b1797f0ed165f4354ef3e84c"
AXI, W, EXTENT = 0x24000000, 0x01000000, 82354944


def digest(raw):
    return sha256(raw).hexdigest()


def frame(text, size, kind, node, count, seq):
    raw = bytes.fromhex(text)
    head = struct.pack("<5sBHII", b"SA\0\1"+bytes([kind]), node, count, 1, seq)
    require(len(raw) == size and raw.startswith(head)
            and crc32(raw[:-4]) == int.from_bytes(raw[-4:],"little"), "frame or CRC")
    return raw[16:-4]


def first_transfer(arm, fail, src, weights):
    for node, dev in enumerate(arm["observations"]["hal19"]["nodes"]):
        record = arm["common"]["first_weight"][node]
        window, seq, gen = node+4, (1 if node else 5), (1 if node else 3)
        ops = frame(record["request"],116,1,node,3,seq)
        ack = frame(record["reply"],52,129,node,1,seq)
        # One activation row, one packed projection shard, then QUANTIZE.
        x, dtcm = W+2*65088, 2 << 24
        require(struct.unpack("<24I",ops) == (
                    16,x,node,seq,2304,0,0,0, 16,W,window,gen,41472,0,0,0,
                    0x022a,dtcm+800,x,dtcm+2336,1,576,0,0)
                and ack == struct.pack("<HH7I",0,65535,3,0,0,0,0,0,0)
                and [record[k] for k in ("window","seq","generation","local","bytes")]
                == [window,seq,gen,W,41472], "first packed frame or success reply")
        entries = dev["first_weight_segments"]
        require(len(entries) == 11 and dev["node_id"] == node, "wrong MDMA count or node")
        start = src+node*41472
        for i, entry in enumerate(entries):
            offset = i*4096
            n = 4096 if i<10 else 512
            require(entry["local"] == AXI+offset and entry["ospi"] == 65536*window+offset
                    and entry["size"] == n, "segment geometry")
            if weights is not None:
                require(digest(weights[start+offset:start+offset+n]) == entry["sha256"], "segment bytes")
    expected = struct.pack("<HH7I",14,1,1,4,0,0,0,0,0)
    require(frame(fail["reply"],52,255,0,1,5) == expected and fail["retry"] == fail["reply"]
            and fail["request"] == arm["common"]["first_weight"][0]["request"]
            and [fail[k] for k in ("code","index","completed","detail")] == [14,1,1,4], "short/replay reply")
    before, after = fail["before"], fail["after"]
    require(fail["last_before"] == fail["last_after"] == 0x6b and fail["lease_released"] is True
            and fail["segments"] == [4096]*10+[511] and fail["stale_probe"] == 1 and fail["valid_bytes"] == 0
            and fail["validity_sha256"] == digest(bytes(41472//8)), "invalid rollback evidence")
    require(after["peer"] == dict(before, load_bytes=before["load_bytes"]+41471,
                                  dma_segments=before["dma_segments"]+11)
            and after["peer"]["dma_commits"] == 7 and after["state"][:3] == [8,7,1]
            and fail["rx"]["bytes"] == 116 and fail["rx"]["received"] == fail["rx"]["cursor"], "short side effects")
    if weights is not None:
        require(digest(weights[src:src+41471]) == fail["prefix_sha256"]
                and weights[src+41471] != 0x6b, "wrong short tail")


def geometry(rows, manifest, weights):
    # Reconstruct each individual image tensor, in address order. The first
    # embedding and its scale must each have exactly one additional read.
    tensors = sorted(manifest["tensors"], key=lambda t:t["offset"])
    starts = [t["offset"] for t in tensors]
    require(len(tensors) == 483 and starts[0] == 0
            and all(t["offset"]+t["bytes"] == e for t,e in zip(tensors,starts[1:]+[EXTENT],strict=True)),
            "model geometry")
    reads, generations = defaultdict(list), set()
    data = sizes = 0
    for node, seq, win, gen, op, address, logical, physical, count, stamp in rows:
        require(0 <= node < 4 and 1 <= seq <= [910,606,606,455][node]
                and win in (node,node+4) and gen > 0 and (win,gen) not in generations
                and op in (16,20) and 0 < count <= 65536 and AXI <= physical <= AXI+262144-count
                and physical-AXI == logical-W and 0 <= address <= 106697216-count
                and bytes.fromhex(stamp).hex() == stamp and len(stamp) == 64, "invalid DMA receipt")
        generations.add((win,gen))
        sizes += count
        if address >= EXTENT:
            continue
        i = bisect_right(starts,address)-1
        t = tensors[i]
        require(address+count <= starts[i]+t["bytes"], "read spans two objects")
        if weights is not None:
            require(digest(weights[address:address+count]) == stamp, "weight mismatch")
        reads[t["name"]].append((address,count,node,op,logical))
        data += count
    require(len(rows) == 3521 and sizes == 84879172 and data == EXTENT+580 and
            len(reads) == 483 and sum(map(len,reads.values())) == 2343, "image coverage")
    shapes = {"q_proj": (144,), "o_proj": (144,), "gate_proj": (226,226,226,90),
              "up_proj": (226,226,226,90), "down_proj": (42,42,60)}
    total, starts_by_node, projects = 0,[0]*4,{}
    for t in tensors:
        name = t["name"]
        chunks = sorted(reads[name])
        base = t["offset"]
        if name in ("model.embed_tokens.weight", "model.embed_tokens.weight.scale"):
            width = 576 if name.endswith(".weight") else 4
            extra = [r for r in chunks if r[:2] == (base+504*width,width)]
            require(len(extra) == 1 and extra[0][2] == 0, "prompt read")
            chunks.remove(extra[0])
        at = base
        for start,n,*_ in chunks:
            require(start == at, "image gap or overlapping receipt")
            at += n
        require(at == base+t["bytes"], "incomplete tensor read")
        op = name.split(".")[-2]
        if op not in shapes or t["dtype"] != "i4":
            continue
        width = t["shape"][-1]//2
        parts = shapes[op]
        full_rows = sum(parts)
        first_node = 2 if op == "up_proj" else 0
        ordered = sorted(chunks)
        require(len(ordered)*full_rows == len(parts)*t["shape"][0], "projection count")
        for j, (addr,n,node,opcode,local) in enumerate(ordered):
            shard, block = divmod(j,len(parts))
            require(node == first_node+shard and opcode == (20 if block else 16)
                    and local == W+65088*(block%2)
                    and addr == base+width*(full_rows*shard+sum(parts[:block]))
                    and n == width*parts[block] <= 65088, "node assignment or tile")
            starts_by_node[node] += 1
            total += n
        projects[name] = [base,at,len(ordered)]
    require(total == 49766400 and starts_by_node == [270]*4 and len(projects) == 150, "projections")
    return projects


def check_route(root, stamp, rx, manifest, weights, full, host):
    require(not root.is_symlink() and {x.name for x in root.iterdir()} ==
            {"checkpoints.bin","summary.json","evidence.json"}, "M7 inputs")
    brief = read(root/"summary.json", stamp)
    item = read(root/"evidence.json", brief["evidence_sha256"])
    sample = root/"checkpoints.bin"
    require(brief["ok"] is True and sample.is_file() and not sample.is_symlink()
            and sample.stat().st_size == 588288, "raw readback")
    return validate(sample.read_bytes(), brief, item, rx, manifest, weights, full, host)


def validate(raw, brief, item, rx, manifest, weights, full, host):
    summary = item["result"]
    arm = summary["arm"]
    common = arm["common"]
    live = arm["observations"]
    require(digest(raw) == brief["checkpoints_sha256"] == item["checkpoints_sha256"] == F32
            and item["image_sha256"] == brief["image_sha256"] == IMAGE
            and common == summary["c"]["common"] and brief["step"] == common["step"]
            and item["rx"] == brief["rx"] == rx == live["uart_rx_stream"]
            and brief["elf_sha256"] == item["elf_sha256"] == live["hal19"]["elf_sha256"],
            "identity or reference mismatch")
    for report in (item,brief):
        require(report["positions"] == 1 and report["generated_ids"] == [] and report["input_ids"] == [504]
                and report["hardware_verified"] is report["flashed"] is report["deployable"] is False
                and report["hardware_speedup"] is report["stack_worst_case"] is None
                and report["physical_protocol"] is report["measured_bandwidth"] is None
                and report["host_release_allowed"] is report["irq_stacking"] is False
                and report["controller"] == "OCTOSPI1" and report["nodes"] == 4
                and report["experimental"] is report["opt_in_only"] is True
                and report["program_counter_handoff"] is False and report["node_identity"] == "simulated_roster"
                and report["norm_policy"] == "stream" and report["schedule"] == "paired", "experiment scope")
    require(common["work_requests_sha256"] == brief["work_requests_sha256"] == FIRST[0]
            and common["work_replies_sha256"] == brief["work_replies_sha256"] == FIRST[1]
            and common["checkpoints"] == 333 and common["checkpoint_bytes"] == len(raw)
            and common["workload_batches"] == 8386 and live["arm_workload_batches"] == 2577
            and live["arm_commits"] == live["dma_commits"] == 4665
            and live["arm_segments"] == live["dma_segments"] == 23707, "workload")
    step = common["step"]
    require(all(math.isfinite(x) for x, in struct.iter_unpack("<f",raw)), "non-finite M7 result")
    scores = struct.unpack_from("<49152f",raw,97920*4)
    best = sorted(range(len(scores)),key=scores.__getitem__, reverse=True)[:2]
    for rank, token in enumerate(best,1):
        require(token == step[f"top{rank}"] and
                struct.pack("<f",scores[token]).hex() == step[f"top{rank}_f32le"], "rank")
    kv = b"".join(raw[i+4608:i+6144] for i in range(0,97920*4,13056))
    require(len(kv) == 46080 and digest(kv) == full["kv_sha256"]
            and digest(raw[97920*4:]) == step["logits_sha256"] == full["logits_sha256"]
            and full["sha256"] == F32 and full["top1"] == best[0] and full["input_id"] == 504
            and full["request_sha256"] == FIRST[0] and full["reply_sha256"] == FIRST[1]
            and full["frames"] == common["workload_batches"] and full["mcu_frames"] == live["arm_workload_batches"]
            and full["uart_bytes"]+832 == live["uart_received"]+52*live["uart_replies"]
            and all(live[k] == full[k] for k in ("load_bytes","store_bytes","dma_segments","dma_commits")),
            "M7 and Full differ")
    require(all(host["host"]["steps"][0][k] == v for k,v in step.items())
            and host["traffic"]["steps"][0]["kv_sha256"] == digest(kv)
            and host["traffic"]["steps"][0]["by_endpoint"] == common["workload_by_endpoint"], "host C telemetry")
    require(len(live["hal19"]["nodes"]) == 4 and brief["deepest_stores"] == [1916]*4, "deeper stack")
    for idx, node in enumerate(live["hal19"]["nodes"]):
        boot = node["boot"]
        require(boot["input_words"] == [idx,0,1,2,3] and boot["starts"] == 1 and
                boot["outcome"] == 8 and node["uart_rx_stream"] == rx and
                node["memory"]["store_trace"]["deepest_store"] == 1916, "entry, UART or stack")
    projects = geometry(live["loads"], manifest, weights)
    require(projects == item["coverage"]["ranges"] and
            {k:v for k,v in item["coverage"].items() if k != "ranges"} == brief["coverage"], "reported coverage")
    first_transfer(arm, summary["fault"], projects["model.layers.0.self_attn.q_proj.weight"][0], weights)
    return common, live["loads"], summary["fault"]


def controls(root, stamp, manifest, weights, full, host):
    """Exercise the receipt checks after digest verification, without editing files."""
    brief = read(root/"summary.json", stamp)
    item = read(root/"evidence.json", brief["evidence_sha256"])
    sample = (root/"checkpoints.bin").read_bytes()
    rx = brief["rx"]
    cases = 0

    def deny(raw=sample, doc=item, meta=brief, sim=full, c=host):
        nonlocal cases
        try:
            validate(raw, meta, doc, rx, manifest, weights, sim, c)
        except ValueError:
            cases += 1
            return
        raise AssertionError("M7 control accepted")

    def corrupt(path, value):
        copy = deepcopy(item)
        parent = copy
        for k in path[:-1]:
            parent = parent[k]
        require(parent[path[-1]] != value, "ineffective control")
        parent[path[-1]] = value
        deny(doc=copy)

    deny(raw=sample[:-1])
    deny(raw=bytes([sample[0]^1])+sample[1:])
    deny(meta=dict(brief, generated_ids=[3427]))
    deny(meta=dict(brief, hardware_verified=True))
    deny(meta=dict(brief, rx=2-rx))
    deny(sim=dict(full, kv_sha256=""))
    changed = deepcopy(host)
    changed["traffic"]["steps"][0]["by_endpoint"]["0"] = 0
    deny(c=changed)
    for k,v in (("measured_bandwidth",52000000),("host_release_allowed",True),
                ("physical_protocol","synthetic"),("stack_worst_case",1916),
                ("program_counter_handoff",True),("hardware_speedup",1.02)):
        corrupt([k],v)

    arm = ["result","arm"]
    obs = arm+["observations"]
    first = arm+["common","first_weight"]
    group = item["result"]["arm"]
    for k in ("request","reply"):
        # A well-framed but semantically wrong record must fail too.
        raw = bytearray.fromhex(group["common"]["first_weight"][1][k])
        raw[16] ^= 1
        p = first+[1,k]
        corrupt(p,raw.hex())
        raw[-4:] = crc32(raw[:-4]).to_bytes(4,"little")
        corrupt(p,raw.hex())
    corrupt(first+[3,"generation"],2)
    corrupt(obs+["hal19","nodes",1,"first_weight_segments",10,"size"],511)
    corrupt(obs+["hal19","nodes",0,"boot","starts"],2)
    corrupt(obs+["hal19","nodes",2,"uart_rx_stream"],2-rx)
    corrupt(obs+["dma_commits"],4666)
    loads = group["observations"]["loads"]
    duplicate = deepcopy(loads)
    duplicate[2] = duplicate[1]
    corrupt(obs+["loads"],duplicate)
    corrupt(obs+["loads",0,5],loads[0][5]+1)
    corrupt(obs+["loads",0,7],loads[0][7]+4)
    tile = next(i for i,r in enumerate(loads) if r[8]==65088 and r[4]==20)
    corrupt(obs+["loads",tile,4],16)
    corrupt(["coverage","ranges","model.layers.0.self_attn.q_proj.weight",2],0)
    for k,v in (("lease_released",False),("retry",""),("segments",[4096]*10+[512]),
                ("valid_bytes",1),("validity_sha256",""),("last_after",0),("stale_probe",0)):
        corrupt(["result","fault",k],v)
    corrupt(["result","fault","after","peer","dma_commits"],8)
    if weights is not None:
        corrupt(obs+["loads",tile,9],"0"*64)
        corrupt(["result","fault","prefix_sha256"],"0"*64)
        corrupt(obs+["hal19","nodes",3,"first_weight_segments",10,"sha256"],"0"*64)
    return cases


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("directory","full","host","manifest"):
        parser.add_argument("--"+key, required=True, type=Path)
    for key in ("rx0","rx2","full","host"):
        parser.add_argument("--"+key+"-sha256", required=True)
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--weights",type=Path,help="Optional original converted image")
    args = parser.parse_args()
    manifest = read(args.manifest,MANIFEST)
    weights = None
    if args.weights:
        require(args.weights.is_file() and not args.weights.is_symlink()
                and args.weights.stat().st_size == EXTENT, "invalid weight file")
        weights = args.weights.read_bytes()
        require(digest(weights) == IMAGE, "wrong image")
    full = read(args.full,args.full_sha256)
    host = read(args.host,args.host_sha256)
    require(len(full["steps"]) == len(host["host"]["steps"]) == 512, "expected complete peers")
    a,b = [check_route(args.directory/f"rx{rx}", pin, rx, manifest, weights, full["steps"][0], host)
           for rx,pin in ((0,args.rx0_sha256),(2,args.rx2_sha256))]
    require(a == b, "RX0 and RX2 workloads, receipts or fault results differ")
    negative = sum(controls(args.directory/f"rx{rx}",pin,manifest,weights,full["steps"][0],host)
                   for rx,pin in ((0,args.rx0_sha256),(2,args.rx2_sha256))) if args.negative else 0
    print(json.dumps(dict(negative=negative, m7_positions=1, m7_selections=0, routes=[0,2], weights_checked=weights is not None,
                          m7_workload=a[0]["workload_batches"], m7_loaded=len(a[1]),
                          short_replay=a[2]["code"], hardware_verified=False, digest=F32)))


if __name__ == "__main__":
    main()
