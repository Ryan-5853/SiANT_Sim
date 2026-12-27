"""Independent transport budgets for the reviewed four-node SmolLM2 configuration.

Read the two earlier archives by content (7 HAL positions, 512 C positions).
Their producers never saw any of the continuation reports checked here.
"""
from pathlib import Path
import re

import resume_reference as ref

LONG = "cd1e65be5197acda6064539d8b8b9e6f22de3ac10e727573b08f64a1960f5d7f"
ROUTES = "ef02a03db0277724f8e5ab55e2572285cc0ab228ba13815036a51ebccfa7b3a0"
# Four MCU and four controller endpoints, REPORT in epoch 0 and RESET in 1.
OPENING = ("4dcbf0aaf4dd096c6af4d06c4b08222ed6731bd823adad0d964ddbc2024c913d",
           "4d444c7fd741fe9ebd4d39be036132641ae2c9145e01d546f6ac6d1362aa584f")
TRANSFERS = ("dma_commits", "dma_segments", "load_bytes", "store_bytes")
TOTALS = ("frames", "request_bytes", "reply_bytes", *TRANSFERS)
require = ref.need


def check_sha(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)
            and len(set(value)) > 1, "invalid SHA-256")


def equal(a, b, tag):
    # Avoid Python's True == 1 and 1.0 == 1 in all nested fields.
    if ref.encode(a) != ref.encode(b):
        raise ValueError(f"{tag} differs")


def read_document(path: Path, sha=None):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2 << 20, "not a regular report")
    raw = ref.exact_file(path, path.stat().st_size)
    if sha is not None:
        require(ref.digest(raw) == sha, f"archive changed: {path}")
    return ref.decode(raw)


# One-position plan signatures (stream norms, two 64 KiB windows per node).
# Keys: fp32 and paired. Values: async loads, opcode 0x21, synchronous loads,
# and increment of each of the 8 window generations. Retain these as
# regressions alongside independent byte/commit bounds, not as an oracle
# for numerical or firmware results.
PLANS = {
    (False, True): (2220, 2368, 2021, (1030, 726, 726, 575, 726, 574, 574, 454)),
    (False, False): (2580, 2608, 2678, (1867, 1411, 1411, 1081, 218, 218, 218, 218)),
    (True, True): (8208, 8840, 1872, (1736, 1433, 1433, 1282, 1479, 1327, 1327, 1207)),
    (True, False): (7968, 8840, 2649, (3213, 2758, 2758, 2428, 211, 211, 211, 211)),
}


def opcode_budget(precision, schedule, count, extra):
    require(precision in ("f32", "w4a8", "w8a8") and schedule in ("paired", "pipeline"), "unknown plan")
    paired = schedule == "paired"
    async_load, op21, load, windows = PLANS[precision == "f32", paired]
    writes = 1144 if paired else 1384
    base = {"04": async_load, "21": op21, "23": 60, "24": 30, "26": 61, "28": 30, "29": 180,
            "ATT_END": 270, "ATT_STEP": 270, "FLUSH": writes, "LOAD": load, "LOAD_ASYNC": async_load,
            "PREFETCH": load+async_load, "RESERVE": writes, "STORE": writes}
    if precision != "f32":
        base.update({"2a": 484 if paired else 844, "2b": op21+1})
    if precision == "w4a8":
        base["2e"] = 1920 if paired else 2160
    ops = {k: n*count for k, n in base.items()}
    # Every additional attention block per position loads K and V for
    # 90 KV heads, each shared by 3 queries. Paired splits the two banks.
    ops["ATT_STEP"] += 270*extra
    ops["LOAD"] += 180*extra
    ops["PREFETCH"] += 180*extra
    delta = (30, 30, 30, 0)*2 if paired else (60, 60, 60, 0, 0, 0, 0, 0)
    return ops, [v*count+d*extra for v, d in zip(windows, delta, strict=True)]


def limits(runs, name, schedule):
    """Pin independent 7-position HAL totals and a separate host's 512-position history."""
    long = runs/"dc076eb/long"
    joined = read_document(long/"summary.json", LONG)
    routes = read_document(runs/"ca7983f/hal-feedback/routes.json", ROUTES)
    fname = f"{name}-{schedule}.json"
    old = read_document(long/fname, joined["inputs"][fname])["host"]
    full = ref.index(long/"full512.json", name)
    short, = (k for k in routes["cases"] if k["name"] == name)
    route, = (k for k in short["schedules"] if k["schedule"] == schedule)
    require(short["positions"] == 7 and old["positions"] == 512 and
            short["image_sha256"] == full["image_sha256"] == old["image_sha256"] and
            old["checkpoints_sha256"] == full["checkpoints_sha256"] and
            joined["reference_sha256"] == ref.INDEX, "archives disagree")
    expected = [dict(row, checkpoints=333, batches=old["steps"][i]["batches"])
                for i, row in enumerate(full["steps"])]
    equal(old["steps"], expected, "Full vs prior C firmware")
    return full, old, route["hal_nodes"], routes["hal_images"]


def quotient(n, d):
    value, remainder = divmod(n, d)
    require(n >= 0 and not remainder, "history is not divisible into positions")
    return value


def traffic_row(frames, instructions, **extra):
    if not frames:
        return {}
    return dict(frames=frames, instructions=instructions, request_bytes=20*frames+32*instructions,
                reply_bytes=52*frames, **extra)


def startup():
    return {str(i+n): traffic_row(2, 2) for n in (0, 128) for i in range(4)}


def restoration(past):
    """30 layers per active node, two tensors and five single-instruction frames per block."""
    active = 60*((past+127)//128)
    size = 60*256*past
    mcu = traffic_row(2*active, 2*active, dma_commits=2*active,
                      dma_segments=120*((past+15)//16), load_bytes=size, store_bytes=size)
    controller = traffic_row(3*active, 3*active)
    return {str(i+offset): row if i < 3 else {}
            for offset, row in ((0, mcu), (128, controller)) for i in range(4)}


def decoding(old, nodes, past, count):
    """Only three of four nodes own KV heads. Separate fixed per-position work
    from 128-row attention blocks, 16-row MDMA pages, and 256-byte K/V rows.
    The 7-position baseline includes two startup frames per MCU. All positions
    in it fit one block and page, with sum(p)=21. For the control route use
    sum(floor(p/128))=768 over the earlier 512-position run.
    """
    positions = range(past, past+count)
    ends = sum(p//128 for p in positions)
    pages = sum(p//16 for p in positions)
    rows = sum(positions)
    paired = old["schedule"] == "paired"
    result = {}
    for i, node in enumerate(nodes):
        require(node["node"] == i, "node order")
        kv = 60 if i < 3 else 0
        extra = (1 if paired else 3)*(kv//2)*ends
        frames = quotient(node["frames"]-2, 7)*count+extra
        commands = quotient(node["received"]-20*node["frames"]-2*32, 7*32)*count+5*(kv//2)*ends
        reads = quotient(node["read_bytes"]-21*kv*256, 7)*count+rows*kv*256
        result[str(i)] = traffic_row(frames, commands,
                                     dma_commits=quotient(node["commits"], 7)*count+kv*ends,
                                     dma_segments=quotient(node["segments"], 7)*count+kv*pages,
                                     load_bytes=reads, store_bytes=quotient(node["write_bytes"], 7)*count)
        k = str(i+128)
        controls = quotient(old["workload_by_endpoint"][k]-kv*768, 512)*count+kv*ends
        result[k] = traffic_row(controls, controls)
    return result


def totals(rows):
    mcu = sum(rows[str(i)].get("frames", 0) for i in range(4))
    fields = {k: sum(row.get(k, 0) for row in rows.values()) for k in TOTALS}
    return dict(fields, by_endpoint=rows, mcu_frames=mcu, control_frames=fields["frames"]-mcu)


def confirmation(meta, old, short, past, count, *, steady=False):
    decode = decoding(old, short, past, count)
    phases = dict(startup=startup(), restore=restoration(past), decode=decode)
    generations, commits = [0]*8, [0]*4
    if steady:
        del phases["restore"]
        if past:
            # No RESET or staging in a later snapshot. Recompute the exact
            # generation of every window at the start of this interval.
            del phases["startup"]
            _, generations = opcode_budget(old["precision"], old["schedule"], past, sum(p//128 for p in range(past)))
            prior = decoding(old, short, 0, past)
            commits = [prior[str(i)]["dma_commits"] for i in range(4)]
    require(set(meta) == set(phases), "phase set")
    for label, expected in phases.items():
        current = meta[label]
        check_sha(current["request_sha256"])
        check_sha(current["replies_sha256"])
        counts = totals(expected)
        for field, value in counts.items():
            equal(current[field], value, label+" "+field)
        if label == "startup":
            equal(current["operations"], {"03": 8, "02": 8}, label)
            equal((current["request_sha256"], current["replies_sha256"]), OPENING, "startup wire")
        elif label == "restore":
            blocks = (past+127)//128
            generations = ([60*blocks]*3+[0])*2
            ops = {} if not blocks else dict.fromkeys(("PREFETCH", "LOAD", "RESERVE", "STORE", "FLUSH"), 180*blocks)
            equal(current["operations"], ops, label)
            if not blocks:
                require(current["request_sha256"] == current["replies_sha256"] == ref.digest(b""), "empty restore")
        else:
            extra = sum(p//128 for p in range(past, past+count))
            operations, increments = opcode_budget(old["precision"], old["schedule"], count, extra)
            equal(current["operations"], operations, "decode opcodes")
            generations = [v+inc for v, inc in zip(generations, increments, strict=True)]
            require(counts["frames"] == sum(j["batches"] for j in old["steps"][past:past+count]),
                    "old host step lengths")
        equal(current["generations_after"], generations, label+" window generations")
        require(set(current) == set(counts) | {"generations_after", "operations", "request_sha256", "replies_sha256"}
                and sum(current["operations"].values()) == sum(row.get("instructions", 0) for row in expected.values()),
                label+" incomplete instruction totals")
        for i in range(4):
            commits[i] += expected[str(i)].get("dma_commits", 0)
            require(generations[i]+generations[i+4] == commits[i], label+" commit totals")
    return phases


def observations(phases):
    moves = [totals(phase) for phase in phases.values()]
    out = {k: sum(row[k] for row in moves) for k in TRANSFERS}
    return dict(out, prefetch_bytes=out["load_bytes"], flush_bytes=out["store_bytes"])
