"""Verify four isolated H723ZE reset fixtures and cross-node publication. No external device."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

import test_reset19 as reset
from test_reset19 import (legacy, port, MODEL, SCRIPT, HERE, ROOT, DIGEST, WHEEL, X, frame, instruction,
                          digest, direct_folder, encode, read_file, require, run_isolated, publish, Invalid)

WRAPPER = HERE/"feedback_hal19_node.c"
CPU = HERE/"handoff19_model.py"
SCOPE = dict(reset.SCOPE, kind="siant-handoff19-cpu", nodes=4,
             node_identity="test_only_wrap_fw_ospi_bind", control_peer="host_c", ddr="host_c",
             handoff_fault="after_last_segment_before_release", automatic_recovery=False)


def plan():
    """Stage only requests. Compare responses and expected bytes in the outer process."""
    requests, replies = [], []

    def add(label, ep, seq, *ops, epoch=1, code=0, detail=0, mode="send"):
        command = frame(ep, epoch, seq, ops)
        requests.append(dict(label=label, mode=mode, command=command.hex()))
        if mode in ("cut", "blocked"):
            replies.append(None)
            return
        a, b = (0, 0) if epoch else ((8, 65536) if ep >= 128 else (262144, 98304))
        body = struct.pack("<HH7I", code, 0 if code not in (0, 3) else 65535,
                           0 if code else len(ops), detail, 0, 0, 0, a, b)
        replies.append(frame(ep, epoch, seq, [body], 255 if code else 129).hex())

    def scale(at, factor):
        bits, = struct.unpack("<I", struct.pack("<f", factor))
        return instruction(0x25, X+64, at, 2, bits, fmt=1)

    for epoch in (0, 1):
        for ep in (0, 128, 1, 129, 2, 130, 3, 131):
            add("reset" if epoch else "report", ep, 0, instruction(3-epoch), epoch=epoch)
    add("weights", 128, 1, instruction(0x80, 0, 1, 0, 0, 24))
    add("vector", 128, 2, instruction(0x80, 1, 1, 32, 0, 12))
    add("gemv", 0, 1, instruction(0x10, X, 0, 1, 24), instruction(0x14, X+32, 1, 1, 12, 1),
        instruction(4, 1), instruction(0x21, X+64, X, X+32, 2, 3, fmt=1))
    for n, window in enumerate((2, 4, 6, 0)):
        generation, dest = 1 if window else 2, 64 + n*32
        reserve_seq = 12 if n else 3
        add("reserve", 128+n, reserve_seq, instruction(0x81, window, generation, 8))
        add("store", n, 2, instruction(0x11, X+64, window, generation, 8))
        flush = instruction(0x82, window, generation, dest, 0, 8)
        if n < 3:
            add("wrong_owner", 129+n, 1, flush, code=11, detail=window)
            # A whole-range HAZARD alone might mask partially visible bytes.
            for i in range(8):
                add("unpublished_byte", 129+n, 2+i, instruction(0x80, window+1, 1, dest+i, 0, 1),
                    code=10, detail=dest+i)
            fetch = instruction(0x80, window+1, 1, dest, 0, 8)
            add("too_early", 129+n, 10, fetch, code=10, detail=dest)
        add("flush", 128+n, reserve_seq+1, flush)
        if n < 3:
            add("cached_rejection", 129+n, 10, fetch, code=10, detail=dest)
            add("fetch_committed", 129+n, 11, fetch)
            add("scale", n+1, 1, instruction(0x10, X, window+1, 1, 8), scale(X, (2, 0.25, -1)[n]))
    # The B request is legal and already in the RX ring before A's final STORE.
    add("prefetch_b", 129, 14, instruction(0x80, 3, 2, 64, 0, 8))
    queued = instruction(0x10, X, 3, 2, 8)
    add("queued_b", 1, 3, queued, mode="queue", code=14, detail=6)
    add("replacement", 0, 3, scale(X+64, 3))
    add("reserve_again", 128, 5, instruction(0x81, 2, 2, 8))
    store = instruction(0x11, X+64, 2, 2, 8)
    add("lost_release", 0, 4, store, mode="cut")
    add("rebooted_a", 0, 0, instruction(3), epoch=0, mode="wire")
    add("stale_a", 0, 4, store, mode="wire", code=3)
    add("retry_b", 1, 3, queued, mode="blocked")
    add("publish_a", 128, 6, instruction(0x82, 2, 2, 64, 0, 8), mode="blocked")
    add("new_fetch_b", 129, 15, instruction(0x80, 5, 2, 64, 0, 8), mode="blocked")
    for ep in (0, 128, 1, 129, 2, 130, 3, 131):
        add("advance", ep, 0, instruction(2), epoch=2, mode="blocked")
    return requests, replies


def relink(work, rx, base, baseline, requests):
    """Add only the existing logical-node wrapper to this route's private CPU link."""
    parent = base.parent
    out = parent/"handoff"
    out.mkdir()
    vendor = work/f"ospi/ospi-rx{rx}"
    objects = []
    names = [*(key + ".c.obj" for key in legacy.VENDOR), reset.STARTUP + ".obj",
             *(src.stem + ".o" for src in legacy.SOURCES)]
    require(set(names) == baseline["objects"].keys(), "unexpected input object set")
    for name in names:
        sha = baseline["objects"][name]
        if name.endswith(".obj"):
            obj, = (vendor/"build").rglob(name)
        else:
            obj = parent/name
        require(digest(obj.read_bytes()) == sha, "changed reset fixture object " + name)
        objects.append(obj)
    flags = [*port.FLAGS, "-DSTM32H723xx", "-DUSE_HAL_DRIVER", "-DUSE_PWR_LDO_SUPPLY",
             "-DSIANT_TEST_HAL19_CLUSTER", "-I", parent, "-I", ROOT/"firmware/port", "-I", ROOT/"firmware/h723"]
    for inc in ("Inc", "Drivers/STM32H7xx_HAL_Driver/Inc", "Drivers/STM32H7xx_HAL_Driver/Inc/Legacy",
                "Drivers/CMSIS/Device/ST/STM32H7xx/Include", "Drivers/CMSIS/Include"):
        flags.extend(("-I", vendor/"SiANT_H723ZE"/inc))
    node = parent/"logical-node.o"
    port.run(parent, "arm-none-eabi-gcc", *flags, "-c", WRAPPER, "-o", node)
    elf = out/"port.elf"
    port.run(parent, "arm-none-eabi-gcc", *port.ARCH, "--specs=nano.specs",
             "-Wl,--gc-sections,--build-id=none,-u,hal_prepare,-u,hal_service,--wrap=fw_ospi_bind",
             "-T", SCRIPT, *objects, node, work/port.LIBRARY, "-lm", "-o", elf)
    raw = elf.read_bytes()
    old = json.loads((base/"port.json").read_bytes())
    image = reset.layout(raw, old["uart"])
    sym = image["symbols"]
    extra = {"requested_node", "bound_node", "__wrap_fw_ospi_bind", "fw_ospi_bind"}
    needed = old["symbols"].keys()-sym.keys()
    require(needed == {"CopyDataInit", "FillZerobss", "aximap", "dtcmmap", "consumed", "rx_turns", "tx_complete"}
            and extra <= sym.keys() and digest(raw) != baseline["elf_sha256"], "unexpected symbol differences")
    for row in port.run(parent, "arm-none-eabi-nm", "-P", "-S", "--defined-only", elf).splitlines():
        fields = row.split()
        if fields and fields[0] in needed:
            key, kind, addr, *size = fields
            address = int(addr, 16)
            if key in ("CopyDataInit", "FillZerobss"):
                require(kind == "t" and sym["Reset_Handler"] < address < sym["Default_Handler"],
                        "bad assembly label " + key)
            elif key in ("aximap", "dtcmmap"):
                require(kind == "b" and int(size[0], 16) == (32768 if key == "aximap" else 12288)
                        and address == old["symbols"][key], "moved validity map " + key)
            else:
                require(kind == "b" and int(size[0], 16) == 4 and sym["_sbss"] <= address < sym["_ebss"],
                        "bad UART counter " + key)
            require(key not in sym, "duplicate " + key)
            sym[key] = address
    require(needed <= sym.keys(), "missing startup loop or HAL counter")
    for key in ("requested_node", "bound_node"):
        require(sym["_sdata"] <= sym[key] < sym["_edata"], "missing logical ID initializer")
    require(sym["requested_node"] != sym["bound_node"] and sym["__wrap_fw_ospi_bind"] != sym["fw_ospi_bind"],
            "aliased node wrapper")
    for name, data in old["sections"].items():
        if name not in (".text", ".init_array", ".fini_array", ".data", ".bss"):
            require(data == image["sections"][name], "pool, vector or DMA layout changed")
    code = image["sections"][".text"]
    success = legacy.idle_loop(port.run(parent, "arm-none-eabi-objdump", "-d", elf),
                               bytes(MODEL-reset.FLASH) + raw[code["offset"]:code["offset"]+code["bytes"]])
    image.update(success=success, sha256=digest(raw), uart=old["uart"], pads=old["pads"])
    (out/"port.json").write_text(encode(image))
    (out/"actions.json").write_text(encode(requests))
    for f in base.iterdir():
        if f.suffix == ".py" or f.name == "peer.so":
            shutil.copyfile(f, out/f.name)
    proof = dict(elf_sha256=image["sha256"], reset_elf_sha256=baseline["elf_sha256"], objects=baseline["objects"],
                 wrapper_object_sha256=digest(node.read_bytes()), startup_sha256=baseline["startup_sha256"],
                 uart_sha256=baseline["uart_sha256"], fixture_manifest_sha256=digest((out/"port.json").read_bytes()),
                 entry=image["entry"], loads=image["loads"], vectors=image["vectors"], sections=image["sections"],
                 success=success, symbols={k: sym[k] for k in baseline["symbols"].keys() | extra})
    return out, proof


def execute(wheel, out):
    try:
        return json.loads(run_isolated(wheel, out, CPU, capture=True))
    except subprocess.CalledProcessError as exc:
        if not exc.output:
            raise
        raise ValueError(json.loads(exc.output)) from exc



# Byte oracles live only in this outer verifier. The model is given the
# request stream, not the expected packets, arithmetic or RAM contents.
WEIGHTS = struct.pack("<6f", 1, 2, 3, -1, 0, 4)
VECTOR = struct.pack("<3f", 2, -1, 3)
# Matrix-vector product, then successive factors 2, 1/4 and -1.
VALUES = [struct.pack("<2f", x, y) for x, y in ((9, 10), (18, 20), (4.5, 5), (-4.5, -5))]
REPLACEMENT = struct.pack("<2f", 27, 30)


def check_transport(r):
    h = sha256()
    events, releases = [], []

    def transfer(node, seq, window, generation, read, offset, payload):
        addr = 0x24000000 + offset
        n = len(payload)
        key = [1, seq, window, generation, n, node, int(read)]
        h.update(struct.pack("<7I", *key))
        h.update(struct.pack("<3I", addr, 0, n))
        h.update(payload)
        events.append(dict(epoch=1, seq=seq, read=read, local=addr, address=65536*window, requested=n, moved=n,
                           ir=0x5aa5 if read else 0xa55a, request=22, payload=payload.hex(), node=node, lease=key))
        releases.append([2, 1, *key])

    transfer(0, 1, 0, 1, True, 0, WEIGHTS)
    transfer(0, 1, 1, 1, True, 32, VECTOR)
    for node, payload in enumerate(VALUES):
        if node:
            transfer(node, 1, 2*node+1, 1, True, 0, VALUES[node-1])
        transfer(node, 2, (2*node+2) % 8, 1 if node < 3 else 2, False, 64, payload)
    transfer(0, 4, 2, 2, False, 64, REPLACEMENT)
    require(encode(events) == encode(r["events"]) and r["mdma_sha256"] == h.hexdigest(),
            "MDMA lease, segment or data mismatch")
    require(r["releases"] == releases[:-1] and r["lost"] == releases[-1] and
            r["held"] == releases[-1][2:], "missing interrupted release")
    normal = dict(load_bytes=60, prefetch_bytes=60, store_bytes=32, flush_bytes=32, dma_commits=9, dma_segments=9)
    require(r["normal"] == normal and r["after"] == dict(normal, prefetch_bytes=68, store_bytes=40, dma_segments=10),
            "wrong traffic or extra publication")


def check_replies(r, requests, expected):
    blocked = []
    control = r["control"]
    for i, (step, reply, actual, reference) in enumerate(
            zip(requests, expected, r["replies"], control["replies"], strict=True)):
        label, mode = step["label"], step["mode"]
        command = bytes.fromhex(step["command"])
        require(actual == reply, f"step {i} {label} response mismatch")
        if mode in ("blocked", "cut"):
            # The same frame dispatched normally on the fault-free C cluster.
            ep, count, epoch, seq = struct.unpack_from("<BHII", command, 5)
            body = struct.pack("<HH7I", 0, 65535, count, 0, 0, 0, 0, 0, 0)
            reply = frame(ep, epoch, seq, [body], 129).hex()
        elif mode in ("queue", "wire"):
            reply = None
        if mode == "blocked":
            blocked.append([i, -1, -1])
        if mode == "queue":
            require(r["queued"] == step["command"] and r["queued_start"] == 240, "pending RX packet")
        require(reference == reply, f"step {i} {label} control mismatch")
    outputs = [v.hex() for v in VALUES]
    require(r["outputs"] == control["normal"] == outputs and control["replaced"] == [REPLACEMENT.hex(), *outputs[1:]]
            and control["quiescent"] is True, "wrong publication or incomplete C control")
    require(len(blocked) == 11 and r["blocked"] == blocked and r["observer"] == [0]*4 and
            r["foreign_release"] == [1]*3 and r["queued_callbacks"] == [[0, 0]]*3 + [[1, 6]],
            "host, wrong owner or in-flight packet bypassed isolation")


def retained(n, image, requests, expected, *, drained=False):
    """Rebuild the local, validity and UART bytes, including invalidated but still present data."""
    axi = bytearray(b"\x6b"*262144)
    valid = bytearray(image["sections"][".valid"]["bytes"])
    offset = image["symbols"]["aximap"] - image["sections"][".valid"]["base"]
    chunks = [(0, VALUES[n-1]), (64, VALUES[n])] if n else [(0, WEIGHTS), (32, VECTOR), (64, REPLACEMENT)]
    for start, payload in chunks:
        axi[start:start+len(payload)] = payload
        if start or not drained:
            for at in range(start, start+len(payload)):
                valid[offset+at//8] |= 1 << (at % 8)
    rx, tx = bytearray(b"\x6b"*2048), bytearray(b"\x6b"*64)
    cursor = 0
    for step, reply in zip(requests, expected, strict=True):
        data = bytes.fromhex(step["command"])
        if data[5] == n and step["mode"] not in ("blocked", "wire"):
            rx[cursor:cursor+len(data)] = data
            cursor += len(data)
            if reply and (drained or step["mode"] != "queue"):
                tx[:52] = bytes.fromhex(reply)
    return {".axi_pool": digest(axi), ".valid": digest(valid), ".dtcm_pool": digest(b"\x6b"*98304),
            ".dma_rx": digest(rx), ".dma_tx": digest(tx)}


def check_node(n, rx, image, m, requests, expected):
    require((m["node"], m["cpu_model"], m["rx"], m["tx"]) == (n, 10, rx, 1)
            and m["uart_sha256"] == image["uart_sha256"], f"node {n} identity or serial resource")
    wanted = dict(legacy.PARAMETERS, read_address_bits=24, write_address_bits=24, ospi_base=0x52005000,
                  mdma_base=0x52000040, window_bytes=65536, window_base=[j*65536 for j in range(8)])
    require(all(m["bound"][k] == v for k, v in wanted.items()) and m["clocks"]["actual_baud"] == 3000000
            and m["clocks"]["cpu_hz"] == 520000000, f"node {n} OSPI or clocks")
    order = ["Reset_Handler", "ExitRun0Mode", "SystemInit", "__libc_init_array", "_init", "main", "HAL_Init",
             "SystemClock_Config", "HAL_OSPI_Init", "HAL_OSPI_MspInit", "HAL_MDMA_Init", "HAL_UART_Init",
             "HAL_UART_MspInit"]
    sym, sections = image["symbols"], image["sections"]
    ram = retained(n, image, requests, expected)
    require(ram == m["retained"], f"node {n} local memory or pending UART before A reset")
    reasons = ["power_on"] if n else ["power_on", "lost_release"]
    for i, (boot, reason) in enumerate(zip(m["boots"], reasons, strict=True)):
        require(boot["node"] == n and boot["reason"] == reason and boot["unset_rejected"] is True and
                boot["init"] == order and (boot["vtor"], boot["msp"]) == (reset.FLASH, sym["_estack"]) and
                (boot["pc"], boot["idle_pc"]) == (image["entry"], image["success"]) and
                boot["enabled"] == sorted([11+rx, 12, 39]), f"node {n} startup or ID at {reason}")
        before = ram if i else {k: digest(b"\x6b"*sections[k]["bytes"]) for k in ram}
        require(boot["retained"] == before and boot["valid_after_sha256"] == digest(bytes(sections[".valid"]["bytes"]))
                and boot["data_sha256"] == image["loads"][2]["sha256"] != boot["old_data_sha256"]
                and boot["copy_words"]*4 == sections[".data"]["bytes"]
                and boot["zero_words"]*4 == sections[".bss"]["bytes"]
                and boot["writers"] == [sym["CopyDataInit"]+2, sym["FillZerobss"]]
                and boot["counters"] == dict(consumed=0, rx_turns=0, tx_complete=0)
                and (boot["rx_ndtr"], boot["tx_ndtr"]) == (2048, 0), f"node {n} reset residue at {reason}")

    uart = [cmd for row in requests if row["mode"] != "blocked" and (cmd := bytes.fromhex(row["command"]))[5] == n]
    replies = len(uart) - (n == 0)
    boots = len(reasons)
    dma = 4 if n == 0 else 2
    require(m["received"] == sum(map(len, uart)) and m["replies"] == replies and
            m["irq"] == {"15": boots, "28": replies, "55": replies}, f"node {n} UART or IRQ count")
    require(m["calls"] == dict(HAL_MDMA_IRQHandler=dma, HAL_MDMA_Start_IT=dma, HAL_OSPI_Command=dma,
            HAL_OSPI_IRQHandler=dma, HAL_OSPI_Receive_DMA=dma//2, HAL_OSPI_Transmit_DMA=dma//2,
            HAL_UART_Receive_DMA=boots, HAL_UART_Transmit_DMA=replies, board_send=replies, fw_ospi_bind=boots,
            fw_kernel=dma//2, lab_decide=dma*5 + (4 if n == 1 else 0)), f"node {n} HAL or compute calls")
    # A is IDLE, B faulted and invalidated its input. C/D remain unchanged.
    state = [0]*20 if n == 0 else [2, 2, 0, 1, 1, 0, 0, 2, 2, 0, 1, 3, 0, 0, 0, 0, 255, 0, 0, 0]
    if n == 1:
        state[10], state[16] = 4, 0
    require(m["state"] == state and m["diagnostic"] == [0x5349414e, n, 3, 0, 0, state[11], 0],
            f"node {n} final state")
    return dict(node=n, boots=boots, received=m["received"], replies=replies, irq=m["irq"],
                readback_f32le_hex=VALUES[n].hex(), final_state=state[10], transfers=dma)


def check(rx, image, r, requests, expected):
    require(image["elf_sha256"] == r["elf_sha256"], "wrong test ELF")
    check_transport(r)
    check_replies(r, requests, expected)
    nodes = [check_node(n, rx, image, m, requests, expected) for n, m in zip(range(4), r["nodes"], strict=True)]
    require(r["b_after"] == retained(1, image, requests, expected, drained=True), "B modified bytes or stale validity")
    return dict(rx=rx, elf_sha256=image["elf_sha256"], mdma_sha256=r["mdma_sha256"], nodes=nodes,
                actions=len(requests), attempts_blocked=len(r["blocked"]), last_lease=r["held"],
                control_replacement_f32le_hex=r["control"]["replaced"][0], in_flight_acquire_status=6,
                final=r["after"])


def common(r):
    # The HAL handles and the interrupted stack are in DTCM. Retain the
    # separately checked local pools and the other three full SRAM digests.
    same = json.loads(encode(r))
    del same["elf_sha256"]
    for m in same["nodes"]:
        del m["rx"], m["uart_sha256"]
        for i, boot in enumerate(m["boots"]):
            del boot["enabled"]
            if i:
                del boot["old_bss_sha256"], boot["sram_sha256"][1]
    for _, hashes in same["other_snapshots"]:
        del hashes[1]
    return encode(same)

def collect(args, work, stages):
    stages.append("rebuild_linux_sources")
    vendor = legacy.compare_boards(args.st_root, args.suite, work, legacy.PARAMETERS)
    stages.append("build_firmware_and_c_peer")
    sdk = port.library(work)
    peer = work/"peer"
    peer.mkdir()
    port.add_cluster(peer, None)  # Only the library and adapters go into the sandbox.
    requests, replies = plan()
    routes, summary = [], []
    for source in vendor["projects"]:
        rx = source["rx"]
        stages.append(f"link_rx{rx}")
        raw = read_file(args.suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
        require(digest(raw) == source["report_sha256"], "source report changed")
        pads = {k: v["af"] for k, v in json.loads(raw)["pins"].items()}
        base, baseline = reset.link(work, rx, pads, peer)
        out, image = relink(work, rx, base, baseline, requests)
        stages.append(f"isolated_rx{rx}")
        result = execute(args.wheel, out)
        stages.append(f"check_rx{rx}")
        summary.append(check(rx, image, result, requests, replies))
        routes.append(dict(rx=rx, image=image, cpu=result, source_sha256=source["source_sha256"]))
    stages.append("compare_routes")
    a, b = routes
    diff = {k for k, v in a["image"]["objects"].items() if b["image"]["objects"][k] != v}
    require(diff == {"main.c.obj", "stm32h7xx_it.c.obj", "stm32h7xx_hal_msp.c.obj", "board_hal.o"} and
            a["image"]["elf_sha256"] != b["image"]["elf_sha256"] and
            a["image"]["wrapper_object_sha256"] == b["image"]["wrapper_object_sha256"] and
            a["image"]["startup_sha256"] == b["image"]["startup_sha256"],
            "unexpected differences between RX objects " + str(sorted(diff)))
    require(common(a["cpu"]) == common(b["cpu"]), "RX0/RX2 execution differs")
    modules = [*legacy.SOURCES, *legacy.MODULES, HERE/"hal19.ld", HERE/"test_hal19.py", HERE/"hal19_model.py",
               HERE/"test_linear19.py", HERE/"arm_cluster.py", HERE/"test_ospi.py", HERE.parent/"test_boot.py",
               legacy.M7/"boot_model.py", HERE.parent/"replay.py", HERE.parent/"replay.c", HERE.parent/"mock_windows.h",
               HERE.parent/"test_m7.py", HERE.parent/"test_compute.py", legacy.INTEGRATION/"check_hal_clock.py",
               ROOT/"firmware/h723/board.h", ROOT/"firmware/port/ospi.h", ROOT/"firmware/port/console.h",
               ROOT/"tools/boards/board_suite.py", ROOT/"tools/boards/cubemx_ospi.py", ROOT/"tools/boards/cubemx_lab.py",
               HERE/"test_reset19.py", Path(__file__).resolve(), WRAPPER, SCRIPT, CPU, reset.BOARD]
    report = dict(SCOPE, linux=vendor, requests=requests, routes=routes, peer_sha256=digest((peer/"peer.so").read_bytes()),
                  sdk_sha256=sdk["archive_sha256"], wheel_sha256=DIGEST,
                  compiler=port.run(work, "arm-none-eabi-gcc", "--version").splitlines()[0],
                  sources={p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in modules})
    evidence = encode(report).encode()
    result = dict(SCOPE, ok=True, evidence_sha256=digest(evidence), routes=summary, controller="OCTOSPI1",
                  mdma_channel=0, wire_address_bits=24, **legacy.PARAMETERS)
    return {"evidence.json": evidence, "summary.json": encode(result).encode()}


def main(stages):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--st-root", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--suite", type=Path, required=True, help="read-only Linux H723ZE suite")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="write to a new directory")
    mode.add_argument("--verify", type=Path, help="rebuild and compare an existing two-file report")
    args = parser.parse_args()
    args.st_root = args.st_root.resolve(strict=True)
    require(args.wheel.name == WHEEL and digest(read_file(args.wheel, 16 << 20)) == DIGEST, "unrecognized wheel")
    args.suite = direct_folder(args.suite)
    require(args.suite.is_dir(), "missing Linux suite")
    if args.output:
        args.output = direct_folder(args.output)
        require(not args.output.exists() and not args.output.is_relative_to(args.st_root)
                and not args.output.is_relative_to(args.suite), "expected a new result directory")
    if args.verify:
        args.verify = direct_folder(args.verify)
        require({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json"}, "report file set")
    with TemporaryDirectory(prefix="handoff19-") as tmp:
        files = collect(args, Path(tmp), stages)
    if args.verify:
        stages.append("verify_report")
        for name, raw in files.items():
            require(read_file(args.verify/name, 2 << 20) == raw, "fresh reconstruction differs at " + name)
    if args.output:
        stages.append("publish")
        with publish(args.output) as out:
            for name, raw in files.items():
                (out/name).write_bytes(raw)
    print(files["summary.json"].decode(), end="")


if __name__ == "__main__":
    history = ["inputs"]
    try:
        main(history)
    except (Invalid, OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        error = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else str(exc)[:1024]
        print(encode(dict(SCOPE, ok=False, stages=history, failure=history[-1], error=error)),
              file=sys.stderr, end="")
        sys.exit(2)
