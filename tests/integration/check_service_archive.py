#!/usr/bin/env python3
"""Independent service-start and recovery review for the H723ZE CPU models."""
from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
from heapq import nsmallest
import json
import math
from pathlib import Path
from struct import unpack, unpack_from
import sys
from zlib import crc32

# The preflight in cluster.cpp changed static links. Do not conflate a different
# executable with a different transcript, or erase its provenance for comparison.
BEFORE = "2dfd4ecbeaeefca6e6b61c44bcd78b0c6ad4a67da6a8fde0fb8cecb752a65291"
AFTER = "3129b45758ac37e805a5cd2df2b25942f1b19c63d14f95ebc7f21302ec2a6362"
BUILDS = {
    "make": ("db62553b56afab8441dfab26598e69eac16c88acd067720742dd7070ef540a43", BEFORE),
    "ninja": ("1359a064f7e5bd2aa4c9cb3740b88db7054f92ca5fc0e489443578db22b6625d", BEFORE),
    "ddr": ("f6c1c31055d11af9ab20d1341962d233907645133f94e542d09ef9da85ec87a4", AFTER),
}
CASES = ("rx0", "rx2", "recover-full")
SMOL = "8bde6c1d3f038924f543c3b8b28d8a5a11a698500410f88a81ced1427f5b7dad"
TINY = "f2edec30a325ba8e3853c3ebc4557bc47d8a8fba2845d842dc0ef9f353c22720"
IMAGE = "5c5ee0be21e19404313117e987455b335a98647994b9ec583daae8eb52a2958c"
HOST = "0dbe579b4090634bff235a0e66b9f60cc833bf407adae66ae5d2841115b4c9dd"
BOOT = "c9b8ed53347be36959bbcdd238ecdc5d5e5b648a615e01b0b2484435e15e918f"
SCOPE = dict(deployable=False, flashed=False, hardware_verified=False, host_release_allowed=False)
SCHEMA = "siant-service-review-v1"
CHAIN = "tests/firmware/port/test_chain19.py"
ENDPOINTS = [0, 128, 1, 129, 2, 130, 3, 131]


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(raw):
    return sha256(raw).hexdigest()


def encoded(data):
    return (json.dumps(data, allow_nan=False, sort_keys=True, indent=2)+"\n").encode()


def expect(data, **required):
    # Equality alone allows a bool to masquerade as 0 or 1, including in lists.
    need(encoded({k: data[k] for k in required}) == encoded(required),
         "wrong fields: "+", ".join(required))


def read(path, pin=None, limit=5 << 20):
    need(not path.is_symlink() and path.is_file() and path.stat().st_size <= limit, "bad input "+path.name)
    with path.open("rb") as stream:
        raw = stream.read(limit+1)
    need(len(raw) <= limit and (pin is None or digest(raw) == pin), "wrong digest "+path.name)
    return raw


def frame(text, kind, target, epoch, seq, count=1):
    raw = bytes.fromhex(text)
    need(len(raw) == 20+32*count and raw.hex() == text, "wire length")
    need(unpack_from("<HBBBBHII", raw) == (0x4153, 0, 1, kind, target, count, epoch, seq), "wire header")
    need(unpack_from("<I", raw, len(raw)-4)[0] == crc32(raw[:-4]), "wire CRC")
    return raw[16:-4]


def decision(raw, steps, prompt, inputs, generated, width, vocab):
    need(len(raw) == width*len(steps) and len(steps) == len(inputs), "readback length")
    ids = list(prompt)
    picks = []
    for i, step in enumerate(steps):
        buf = raw[width*i:width*(i+1)]
        values = unpack("<"+str(width//4)+"f", buf)
        need(all(map(math.isfinite, values)), "nonfinite checkpoints")
        logits = values[-vocab:]
        a, b = nsmallest(2, range(vocab), key=lambda k: (-logits[k], k))
        tail = buf[-4*vocab:]
        expect(step, position=i, input_id=ids[i], bytes=width, sha256=digest(buf), logits_sha256=digest(tail),
               phase="prefill" if i < len(prompt) else "decode", top1=a, top2=b,
               top1_f32le=tail[4*a:4*a+4].hex(), top2_f32le=tail[4*b:4*b+4].hex())
        if i+1 >= len(prompt):
            picks.append(a)
            if i+1 < len(steps):
                ids.append(a)
    need(encoded([inputs, generated]) == encoded([ids, picks]), "decisions did not feed following inputs")


def startup(boot, index, entry, reason):
    expect(boot, node=index, pc=entry, starts=1, vtor=0x08000000, reason=reason,
           input_words=[index, 0, 1, 2, 3], unset_rejected=True)
    names = [call["function"] for call in boot["calls"]]
    need(names == ["fixture_start", "hal_prepare", "__wrap_fw_ospi_bind", "hal_prepare",
                   "__wrap_fw_ospi_bind", "fw_ospi_bind", "hal_service"], "service entry order")


def source_rows(weights, tokens):
    if weights is None:
        return None
    # The original embedding is stored as 49,152 rows of signed bytes followed
    # by one F32 scale per row. It is not packed like the W4 block matrices.
    need(not weights.is_symlink() and weights.is_file(), "weights")
    with weights.open("rb") as f:
        check = sha256()
        while chunk := f.read(1 << 20):
            check.update(chunk)
        need(check.hexdigest() == IMAGE, "unexpected embedding source")
        hashes = {}
        for token in tokens:
            for base, length in ((0, 576), (49152*576, 4)):
                pos = base+length*token
                f.seek(pos)
                row = f.read(length)
                need(len(row) == length, "missing embedding row")
                hashes[pos] = digest(row)
    return hashes


def embedding(row, token, sources):
    pos = row["position"]
    left, right, pair = row["first"]
    sequence = 1030*pos+1
    loads = frame(pair, 1, 0, 1, sequence, 2)
    need(len(row["copies"]) == 2, "missing final AXI observation")
    for j, packet in enumerate((left, right)):
        prefetch = frame(packet, 1, 128, 1, 2186*pos+j+1)
        window = 4*j
        generation = 1+pos*(1030, 726)[j]
        addr = (0, 49152*576)[j]
        count = (576, 4)[j]
        offset = addr+token*count
        logical = (0x01000000, 0x01034b80)[j]
        need(unpack("<IIIQIII", prefetch) == (128, window, generation, offset, count, 0, 0),
             "PREFETCH read the wrong token")
        need(unpack_from("<8I", loads, 32*j) == (16, logical, window, generation, count, 0, 0, 0),
             "LOAD changed token address, length or generation")
        dst = row["copies"][j]
        expect(dst, axi=0x23000000+logical, ospi=65536*window, generation=generation,
               window=window, seq=sequence, size=count)
        if sources is not None:
            expect(dst, sha256=sources[offset])


def smol(ev, summary, raw, rx, host, elf, sources):
    result = ev["result"]
    arm, c = result["arm"], result["c"]
    expect(ev, model="smollm2", kind="siant-generated-main-feedback19", rx=rx,
           elf_sha256=elf[rx], image_sha256=IMAGE, continuations=2, positions=7,
           input_ids=host["input_ids"][:7], generated_ids=host["generated_ids"][:3])
    expect(c, steps=host["steps"][:7], checkpoints=2331, checkpoint_bytes=len(raw),
           image_sha256=IMAGE, layout_sha256=host["layout_sha256"], workload_batches=67102)
    expect(arm, **c)
    expect(arm, uart_rx_stream=rx, arm_commits=37695, arm_segments=165949,
           checkpoints_sha256=digest(raw), generated_ids=ev["generated_ids"], input_ids=ev["input_ids"])
    expect(summary, steps=c["steps"], work_batches=c["workload_batches"], reads=c["checkpoints"],
           commits=arm["arm_commits"], segments=arm["arm_segments"], uart=arm["mcu_bytes"])
    decision(raw, c["steps"], [504, 3575, 282, 4649, 314], ev["input_ids"], ev["generated_ids"], 588288, 49152)
    kernels = [2207, 2025, 2025, 1785]
    expect(summary, kernels=[7*x for x in kernels])
    nodes = arm["hal19"]["nodes"]
    need(len(result["positions"]) == 7 and len(nodes) == 4, "missing M7 or position")
    for i, node in enumerate(nodes):
        startup(node["boot"], i, ev["entry"], "power_on")
        expect(node["calls"], HAL_UART_Receive_DMA=1, HAL_MDMA_Start_IT=node["segments"],
               fw_kernel=7*kernels[i], fw_ospi_bind=1)
    for i, row in enumerate(result["positions"]):
        expect(row, position=i, through_frames=16+9586*(i+1))
        embedding(row, ev["input_ids"][i], sources)
        counts = row["nodes"]
        need(len(counts) == 4, "short service roster")
        for n, node in enumerate(counts):
            wraps, tx = node["received"]//2048, node["replies"]
            expect(node, node=n, wraps=wraps, kernels=kernels[n]*(i+1),
                   irq={"15": 1, str(27+rx): wraps, "28": tx, "55": tx})
        if i == 6:
            expect(c, **row["peer"])
            need(sum(n["replies"] for n in counts) == arm["uart_replies"], "reply count")
    return c


def failure(result, raw):
    event = result["boundary"]
    expect(event, moved=127, observable=0, wrong_generation=1, reset=-1,
           held=[1, 61, 0, 61, 128, 0, 0], retry=event["error"], prefix_sha256=digest(raw[:1792]))
    original = bytes.fromhex(result["completed"])
    need(len(original) == 128, "complete STORE size")
    expect(event["partial"], axi=0x24000400, source=original.hex(), staging=original[:127].hex())
    part = frame(event["request"], 1, 0, 1, 61, 2)
    need(unpack_from("<8I", part, 32) == (17, 0x01000400, 0, 61, 128, 0, 0, 0), "fault address")
    error = unpack("<HH7I", frame(event["error"], 255, 0, 1, 61))
    need(error == (14, 1, 1, 4, 0, 0, 0, 0, 0), "short STORE status")
    failed = frame(event["flush"], 1, 128, 1, 134)
    need(unpack("<8I", failed) == (130, 0, 61, 18816, 0, 128, 0, 0), "FLUSH target")
    need(unpack("<HH7I", frame(event["refused"], 255, 128, 1, 134)) ==
         (11, 0, 0, 0, 0, 0, 0, 0, 0), "partial data visible")
    request, reply = result["successful_flush"]
    need(frame(request, 1, 128, 2, 134) == failed and
         unpack("<HH7I", frame(reply, 129, 128, 2, 134)) == (0, 65535, 1, 0, 0, 0, 0, 0, 0),
         "matching FLUSH after recovery")
    expect(event["before"], dma_commits=252, dma_segments=252, store_bytes=4864)
    expected = dict(event["before"], dma_segments=253, store_bytes=4991)
    need(event["during"] == event["after"]["stats"] == expected, "partial transfer was committed")
    stale = result["rejected"]
    need(frame(stale["old"], 1, 0, 1, 1, 2) == frame(stale["incoming"], 1, 0, 2, 1, 2),
         "not a pure epoch change")
    need(unpack("<HH7I", frame(stale["reply"], 255, 0, 1, 1)) == (3, 65535, 0, 1, 0, 0, 0, 0, 0),
         "stale LOAD was not refused")
    expect(stale, ticket_probes=[0, 1, 1, 0], extra_uart_rx=84, extra_uart_tx=52)


def protocol(control, boundary):
    expect(control, boundary=boundary, peer_idle=True, cluster_idle=False, vector_restarted=False,
           kernels_after_reset=0, published=0)
    need(len(control["replies"]) == 16, "missing RESET/REPORT responses")
    for i, (tx, rx) in enumerate(control["replies"]):
        target = ENDPOINTS[i % 8]
        epoch, op = (2, 2) if i < 8 else (0, 3)
        need(unpack("<8I", frame(tx, 1, target, epoch, 0)) == (op, 0, 0, 0, 0, 0, 0, 0), "RESET/REPORT")
        payload = unpack("<HH7I", frame(rx, 129, target, epoch, 0))
        resources = (8, 65536) if target >= 128 else (262144, 98304)
        wanted = (0,)*5 if i < 8 else (1, 2, 1, *resources)
        need(payload == (0, 65535, 1, 0, *wanted), "not all 8 endpoints ready")
    need(len(control["before"]) == len(control["after"]) == 4, "protocol roster")
    for i, (before, after) in enumerate(zip(control["before"], control["after"])):
        for obj in (before, after):
            expect(obj, node=i, starts=1, grant_installed=True)
            if i == 0:
                need(obj["state"][:3] == [102, 101, 1], "lost short transfer")
        for name in (".axi_pool", ".dtcm_pool"):
            need(before["pools"][name] == after["pools"][name], "protocol RESET rewrote SRAM")


def recovery(ev, summary, raw, elf):
    expect(ev, model="tiny-dense", kind="siant-recover19", initial_epoch=1, recovered_epoch=2,
           failed_store_requested=128, failed_store_moved=127, aborted_position=1, same_cluster=True,
           recovery="restart_from_first_input", physical_recovery=None)
    need(len(ev["routes"]) == len(summary["routes"]) == 2, "missing recovery route")
    for rx, item, brief in zip((0, 2), ev["routes"], summary["routes"]):
        expect(item, rx=rx, elf_sha256=elf[rx])
        res = item["result"]
        failure(res, raw)
        protocol(item["protocol_only"], res["boundary"])
        expect(res, ready=[False]*4+[True], no_old_values=True, seed_count=36)
        arm = res["arm"]
        expect(arm, steps=res["c"]["steps"], uart_rx_stream=rx, dma_commits=1534, dma_segments=1535,
               arm_commits=1282, arm_segments=1282, uart_replies=735, arm_frames=734,
               checkpoints=95, checkpoints_sha256=digest(raw))
        expect(brief, rx=rx, elf_sha256=elf[rx], startup_count_per_node=2,
               peer_lifetime_commits=arm["dma_commits"], peer_lifetime_segments=arm["dma_segments"],
               recovery_commits=arm["arm_commits"], recovery_segments=arm["arm_segments"])
        expect(brief["protocol_only"], cluster_idle=False, peer_idle=True, ready_endpoints=8,
               vector_restarted=False, retained_grants=4, previous_position_visible=False)
        nodes = arm["hal19"]["nodes"]
        need(len(res["boot_log"]) == len(nodes) == 4, "incomplete vector restart")
        for i, (first, node) in enumerate(zip(res["boot_log"], nodes)):
            startup(first["boot"], i, item["entry"], "power_on")
            again = node["boot"]
            startup(again, i, item["entry"], "after_short_store")
            expect(again, retained=first["current"], valid_after_sha256=digest(bytes(45056)))
            need(first["current"][".valid"] != again["valid_after_sha256"], "no dirty SRAM witness")
        decision(raw, arm["steps"], [2, 5, 7], ev["input_ids"], ev["generated_ids"], 1792, 64)
    expect(ev["reference"], predictions=[27, 5, 7, 18, 18], numeric_valid=True, elements=2240)


def identity(case, summary, ev, data, build):
    engine, driver = BUILDS[build]
    expect(ev, engine_sha256=engine, checkpoints_sha256=digest(data), nodes=4, precision="w4a8",
           schedule="paired", external_access=False, mmio="synthetic", physical_protocol=None,
           program_counter_handoff=False, irq_stacking=False, original_main=False,
           startup="generated_Reset_Handler_from_vectors", handoff="generated_main_call", **SCOPE)
    expect(summary, engine_sha256=engine, ok=True, bytes=len(data), checkpoints_sha256=digest(data),
           generated_ids=ev["generated_ids"], input_ids=ev["input_ids"], **SCOPE)
    # Check each identity first. Every other field, including staged files,
    # remains part of the cross-build comparison, even if this reader does
    # not otherwise consume it yet.
    brief, doc = deepcopy((summary, ev))
    for obj in (brief, doc):
        del obj["engine_sha256"]
    del brief["evidence_sha256"]
    need(doc["sources"].pop(CHAIN) == driver, "chain verifier identity")
    for route in doc["routes"] if case == "recover-full" else [doc]:
        need(route["files"].pop("fixtures/siant-feedback-engine") == engine, "isolated engine")
    return encoded([brief, doc])


def controls(verify, summary, doc, raw, case, with_weights):
    """Exercise behavior after file digests, independent of archive tampering."""
    fields = [
        (("hardware_verified",), True), (("program_counter_handoff",), True),
        (("engine_sha256",), "1"*64), (("sources", CHAIN), "2"*64),
        (("input_ids", -1), 13), (("generated_ids", -1), 42),
    ]
    if case == "recover-full":
        root = ("routes", 1)
        ctl, res = root+("protocol_only",), root+("result",)
        fields += [
            (ctl+("cluster_idle",), True), (ctl+("vector_restarted",), True),
            (ctl+("after", 2, "grant_installed"), False),
            (ctl+("after", 1, "pools", ".axi_pool"), "f"*64),
            (ctl+("replies", 14, 1), doc["routes"][1]["protocol_only"]["replies"][12][1]),
            (res+("boundary", "moved"), 128), (res+("boundary", "observable"), 1),
            (res+("ready", 2), True), (res+("rejected", "ticket_probes", 1), 0),
            (res+("boot_log", 0, "current", ".valid"), "1"*64),
            (res+("arm", "hal19", "nodes", 0, "boot", "reason"), "power_on"),
            (res+("arm", "dma_commits"), 1535), (res+("no_old_values",), False),
        ]
    else:
        steps = doc["result"]["positions"]
        row = ("result", "positions", 6)
        bad = bytearray.fromhex(steps[-1]["first"][0])
        bad[28] ^= 1
        bad[-4:] = crc32(bad[:-4]).to_bytes(4, "little")
        fields += [
            (row+("first", 0), bad.hex()), (row+("first", 2), steps[5]["first"][2]),
            (row+("copies", 0, "generation"), 1), (row+("copies", 1, "size"), 576),
            (row+("nodes", 3, "kernels"), 0), (row+("nodes", 1, "irq", "55"), 0),
            (row+("through_frames",), 9586), (("result", "c", "steps", 4, "top1"), 0),
            (("files", "fixtures/siant-feedback-engine"), "0"*64),
            (("result", "arm", "hal19", "nodes", 2, "boot", "starts"), 2),
        ]
        if with_weights:
            fields.append((row+("copies", 1, "sha256"), "3"*64))

    def must_fail(tag, altered, data):
        try:
            verify(summary, altered, data)
        except ValueError:
            return
        raise AssertionError("accepted service mutation "+str(tag))

    for keys, changed in fields:
        altered = deepcopy(doc)
        root = altered
        for key in keys[:-1]:
            root = root[key]
        need(root[keys[-1]] != changed, "ineffective mutation")
        root[keys[-1]] = changed
        must_fail(keys, altered, raw)
    must_fail("raw", doc, raw[:-1]+bytes([raw[-1] ^ 1]))
    return len(fields)+1


def inspect(folder, pin, runs, weights, negative):
    index = json.loads(read(folder/"index.json", pin, 65536))
    files = index["files"]
    need(encoded(index) == encoded(dict(schema=SCHEMA, files=files, **SCOPE)), "service index shape")
    names = {f"{b}/{c}/{k}.json" for b in BUILDS for c in CASES for k in ("summary", "evidence")}
    names.update(("smol.bin", "tiny.bin"))
    need(not folder.is_symlink() and set(files) == names, "archive layout")
    expected = names | {"index.json", *BUILDS, *(f"{b}/{c}" for b in BUILDS for c in CASES)}
    for path in folder.rglob("*"):
        rel = path.relative_to(folder).as_posix()
        need(not path.is_symlink() and rel in expected and
             (path.is_file() if rel in names or rel == "index.json" else path.is_dir()), "extra archive member")

    def get(name):
        ref = files[name]
        need(isinstance(ref, str) and len(ref) == 64, "file identity missing")
        return read(folder/name, ref)

    edges = json.loads(read(runs/"5fe02d5/edges.json", BOOT))
    elf = {x["rx"]: x["elf_sha256"] for x in edges["routes"]}
    host = json.loads(read(runs/"dc076eb/long/canonical-w4a8-paired.json", HOST))["host"]
    full, tiny = get("smol.bin"), get("tiny.bin")
    need(digest(full) == SMOL and digest(tiny) == TINY, "readback changed")
    need(tiny == read(runs/"5fe02d5/tiny/checkpoints.bin", TINY), "not the clean Tiny startup")
    sources = source_rows(weights, host["input_ids"][:7])
    baseline = {}
    count = 0
    for build in BUILDS:
        for case in CASES:
            base = f"{build}/{case}/"
            proof = get(base+"evidence.json")
            doc = json.loads(proof)
            report = json.loads(get(base+"summary.json"))
            expect(report, evidence_sha256=digest(proof))
            raw = tiny if case == "recover-full" else full

            def validate(brief, ev, data):
                common = identity(case, brief, ev, data, build)
                if case == "recover-full":
                    recovery(ev, brief, data, elf)
                else:
                    smol(ev, brief, data, int(case[-1]), host, elf, sources)
                return common

            current = validate(report, doc, raw)
            need(current == baseline.setdefault(case, current), "cross-build change: "+case)
            if negative and build == "ddr":
                count += controls(validate, report, doc, raw, case, sources is not None)
    print("service", pin, "builds", len(BUILDS), "RX0+RX2", 2*7, "Tiny", 2*5,
          "weights", weights is not None, "negative", count)


def prepare(folder, origins, runs, weights):
    """Pack two distinct byte streams once. Require equality at all nine sources."""
    payloads = {}
    for build, source in zip(BUILDS, origins):
        for case in CASES:
            root = source/case
            need(not root.is_symlink() and {p.name for p in root.iterdir()} ==
                 {"summary.json", "evidence.json", "checkpoints.bin"}, "invalid source directory")
            name = "tiny.bin" if case == "recover-full" else "smol.bin"
            raw = read(root/"checkpoints.bin", TINY if name == "tiny.bin" else SMOL)
            need(payloads.setdefault(name, raw) == raw, "source streams differ")
            for part in ("summary.json", "evidence.json"):
                payloads[f"{build}/{case}/{part}"] = read(root/part)
    members = {name: digest(raw) for name, raw in payloads.items()}
    index = encoded(dict(schema=SCHEMA, files=members, **SCOPE))
    folder.mkdir()
    for name, raw in payloads.items():
        path = folder/name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(raw)
    with (folder/"index.json").open("xb") as out:
        out.write(index)
    inspect(folder, digest(index), runs, weights, True)


def main():
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("bundle", "runs", "weights"):
        cli.add_argument("--"+name, type=Path, required=name != "weights")
    choice = cli.add_mutually_exclusive_group(required=True)
    choice.add_argument("--sources", nargs=3, metavar=("MAKE", "NINJA", "DDR"), type=Path)
    choice.add_argument("--sha256")
    cli.add_argument("--negative", action="store_true")
    opts = cli.parse_args()
    if opts.sources:
        prepare(opts.bundle, opts.sources, opts.runs, opts.weights)
    else:
        inspect(opts.bundle, opts.sha256, opts.runs, opts.weights, opts.negative)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        sys.exit("service archive: "+str(exc))
