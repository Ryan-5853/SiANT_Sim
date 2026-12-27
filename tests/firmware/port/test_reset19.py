"""Cold-vector CPU tests for the Linux H723ZE OSPI pair. No programming image is published."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

import test_hal19 as legacy
from test_linear19 import (DIGEST, WHEEL, HERE, ROOT, Invalid, direct_folder, encode, publish,
                           port, digest, read_file, require, run_isolated, X, frame, instruction)

FLASH, MODEL = 0x08000000, 0x08080000
SCRIPT = HERE/"reset19.ld"
CPU = HERE/"reset19_model.py"
BOARD = HERE/"reset19_board.py"
STARTUP = "startup_stm32h723xx.s"
SCOPE = dict(schema_version=1, kind="siant-reset19-cpu", cpu="Cortex-M7", nodes=1,
             startup="generated_Reset_Handler_from_vectors", mmio="synthetic", physical_protocol=None,
             handoff="model_at_generated_idle_loop", irq_delivery="manual_from_vector_table",
             reset_model="cpu_and_synthetic_peripherals_only_retained_sram_and_peer",
             flash_limit_exclusive=MODEL, code_base=MODEL, firmware="test_only",
             deployable=False, flashed=False, external_access=False, hardware_verified=False,
             host_release_allowed=False, measured_bandwidth=None)


def layout(raw, uart):
    entry, programs, sections, syms = port.unpack_elf(raw)
    # The only mapped payload inside the H723ZE Flash is a read-only vector table.
    # Code and .data initializers reside in a private address space outside the device.
    text, data, bss = (sections[key] for key in (".text", ".data", ".bss"))
    code_end = syms["_sidata"]
    expected = {".isr_vector", ".text", ".init_array", ".fini_array", ".data", ".bss",
                ".axi_pool", ".dtcm_pool", ".valid", ".dma_rx", ".dma_tx"}
    require(set(sections) == expected and text["base"] == MODEL and entry == syms["Reset_Handler"] and
            syms["g_pfnVectors"] == FLASH and syms["_estack"] == 0x20020000 and
            syms["_sdata"] == data["base"] == 0x20018000 and syms["_edata"] == syms["_sdata"] + data["bytes"] and
            syms["_sbss"] == bss["base"] == syms["_edata"] and
            syms["_ebss"] == syms["_sbss"] + bss["bytes"] <= 0x2001c000 and
            code_end + data["bytes"] <= MODEL + 524288 and
            0 < data["bytes"] < bss["bytes"] and (code_end | data["bytes"] | bss["bytes"]) % 4 == 0,
            "bad reset layout")
    require(all(s["noload"] == (k not in {".isr_vector", ".text", ".init_array", ".fini_array", ".data"})
                for k, s in sections.items()), "unexpected section load type")
    for name, dma in uart["resource"]["dma"].items():
        s = sections[".dma_" + name]
        require((s["base"], s["bytes"]) == (dma["address"], dma["bytes"]), "DMA buffer moved")
    loads = []
    for kind, offset, vma, lma, size, span, flags, _ in programs:
        require(kind == 1 and span >= size, "unknown program header")
        if size:
            require(offset + size <= len(raw), "truncated load")
            loads.append(dict(offset=offset, vma=vma, lma=lma, bytes=size, flags=flags,
                              sha256=digest(raw[offset:offset+size])))
    require([(p["vma"], p["lma"], p["bytes"], p["flags"]) for p in loads] == [
        (FLASH, FLASH, 716, 4), (MODEL, MODEL, code_end - MODEL, 5),
        (data["base"], code_end, data["bytes"], 6)], "wrong load addresses or flags")
    require([p["offset"] for p in loads] == [sections[".isr_vector"]["offset"], text["offset"], data["offset"]],
            "load/section offset mismatch")
    vectors = struct.unpack_from("<179I", raw, loads[0]["offset"])
    require(vectors[:2] == (syms["_estack"], entry) and
            all(not pc or (pc & 1 and MODEL <= pc < MODEL + text["bytes"]) for pc in vectors[1:]),
            "vector targets outside private test code")
    handlers = {15: "SysTick_Handler", 55: "USART3_IRQHandler"}
    for name, channel in uart["resource"]["dma"].items():
        handlers[16 + channel["irq_number"]] = uart["handlers"][name]
    default = syms["Default_Handler"] | 1
    require(all(vectors[i] == (syms[name] | 1) != default for i, name in handlers.items()) and
            all(vectors[i] == default for i in (27 + 2 - uart["resource"]["dma"]["rx"]["stream"], 108, 138)),
            "unexpected UART, OSPI or MDMA handler")
    return dict(entry=entry, sections=sections, loads=loads, symbols=syms,
                vectors={str(i): vectors[i] for i in (0, 1, *handlers)})


def link(work, rx, pads, peer):
    # Reuse the already verified, freshly compiled objects of both prior fixtures.
    folder = work/f"rx{rx}"
    folder.mkdir()
    old, baseline = legacy.link(work, folder, rx, pads)
    generated = work/f"ospi/ospi-rx{rx}"
    objects = []
    for name in [*(key+".c.obj" for key in legacy.VENDOR), STARTUP+".obj"]:
        obj, = (generated/"build").rglob(name)
        require(obj.is_file() and not obj.is_symlink(), "missing object " + name)
        objects.append(obj)
    objects.extend(folder/(s.stem+".o") for s in legacy.SOURCES)
    ids = {p.name: digest(p.read_bytes()) for p in objects}
    require(ids == {**baseline["objects"], STARTUP+".obj": ids[STARTUP+".obj"]}, "reused object changed")
    out = folder/"isolated"
    out.mkdir()
    elf = out/"port.elf"
    port.run(folder, "arm-none-eabi-gcc", *port.ARCH, "--specs=nano.specs",
             "-Wl,--gc-sections,--build-id=none,-u,hal_prepare,-u,hal_service", "-T", SCRIPT,
             *objects, work/port.LIBRARY, "-lm", "-o", elf)
    raw = elf.read_bytes()
    uart = json.loads((old/"port.json").read_bytes())["uart"]
    image = layout(raw, uart)
    sym = image["symbols"]
    # Resolve startup loop labels and the HAL ring counters only in our own
    # fresh ELF. Do not expose them in the firmware or import a symbol file.
    counters = {"consumed", "rx_turns", "tx_complete"}
    loops = {"CopyDataInit", "FillZerobss"}
    maps = {"aximap": 32768, "dtcmmap": 12288}
    for row in port.run(folder, "arm-none-eabi-nm", "-P", "-S", "--defined-only", elf).splitlines():
        fields = row.split()
        if not fields or fields[0] not in counters | loops | maps.keys():
            continue
        key, kind, address, *size = fields
        address = int(address, 16)
        if key in maps:
            area = image["sections"][".valid"]
            require(kind == "b" and int(size[0], 16) == maps[key] and
                    area["base"] <= address <= area["base"]+area["bytes"]-maps[key], "bad validity map " + key)
        elif key in counters:
            require(kind == "b" and int(size[0], 16) == 4 and sym["_sbss"] <= address < sym["_ebss"],
                    "bad HAL counter " + key)
        else:
            require(kind == "t" and sym["Reset_Handler"] < address < sym["Default_Handler"], "bad startup label")
        require(key not in sym, "duplicate local label " + key)
        sym[key] = address
    needed = counters | loops | maps.keys() | {
        "__libc_init_array", "_init", "main", "SystemInit", "ExitRun0Mode", "HAL_Init", "HAL_UART_Init",
        "HAL_MDMA_Init", "HAL_OSPI_Init", "fw_kernel", "fw_ospi_bind", "fw_console_poll", "hal_prepare",
        "hal_service", "board_receive", "board_send", "lab_decide", "lab_status", "lab_args"}
    require(needed <= sym.keys() and
            (sym["aximap"]+maps["aximap"] == sym["dtcmmap"] or sym["dtcmmap"]+maps["dtcmmap"] == sym["aximap"])
            and "siant_check_ospi" not in sym and
            baseline["elf_sha256"] != digest(raw), "wrong cold fixture")
    # Check the successful main loop in this link, not the Error_Handler spin.
    text = image["sections"][".text"]
    disasm = port.run(folder, "arm-none-eabi-objdump", "-d", elf)
    success = legacy.idle_loop(disasm, bytes(MODEL-FLASH) + raw[text["offset"]:text["offset"]+text["bytes"]])
    image.update(success=success, sha256=digest(raw), uart=uart, pads=pads)
    (out/"port.json").write_text(encode(image))
    for source in [*legacy.MODULES, HERE/"hal19_model.py", BOARD]:
        shutil.copyfile(source, out/source.name)
    for name in ("peer.so", "fw_replay.py", "arm_cluster.py"):
        shutil.copyfile(peer/name, out/name)
    proof = dict(elf_sha256=image["sha256"], baseline_hal19_sha256=baseline["elf_sha256"],
                 startup_sha256=digest((generated/"SiANT_H723ZE"/STARTUP).read_bytes()), objects=ids,
                 uart_sha256=baseline["uart_sha256"], success=success, pads=pads,
                 fixture_manifest_sha256=digest((out/"port.json").read_bytes()),
                 symbols={k: v for k, v in sym.items() if k in needed or k.startswith(("_s", "_e"))},
                 **{k: image[k] for k in ("entry", "loads", "vectors", "sections")})
    return out, proof


def execute(wheel, out):
    try:
        return json.loads(run_isolated(wheel, out, CPU, capture=True))
    except subprocess.CalledProcessError as exc:
        if not exc.output:
            raise
        raise ValueError(json.loads(exc.output)) from exc


def expected_frames():
    """Independent byte oracle. No responses or expected result are mounted in the CPU sandbox."""
    rows = []

    def send(label, ep, epoch, seq, *ops, route="normal", code=0, detail=0):
        raw = frame(ep, epoch, seq, ops)
        step = dict(label=label, command=raw.hex(), route=route)
        rows.append(step)
        if route == "cut":
            return
        report = [0] * 5
        if label in ("report", "idle"):
            report[3:] = (8, 65536) if ep else (262144, 98304)
        elif route == "pending_tx":
            report = [1, 3, 3, 262144, 98304]
        slot = 65535 if code in (0, 3) else 0
        body = struct.pack("<HH7I", code, slot, 0 if code else len(ops), detail, *report)
        step["reply"] = frame(ep, epoch, seq, [body], kind=255 if code else 129).hex()

    def start(epoch):
        for ep in (0, 128):
            send("reset", ep, epoch, 0, instruction(2))

    def idle():
        send("idle", 0, 0, 0, instruction(3), route="wire")

    def denied(epoch, seq):
        send("prefetch", 128, epoch, seq, instruction(0x80, 0, 1, 0, 0, 24))
        send("denied", 0, epoch, seq, weights, route="wire", code=14, detail=3)

    def math(epoch):
        start(epoch)
        send("prefetch", 128, epoch, 1, instruction(0x80, 0, 1, 0, 0, 24))
        send("prefetch", 128, epoch, 2, instruction(0x80, 1, 1, 32, 0, 12))
        send("gemv", 0, epoch, 1, weights, instruction(0x14, X+32, 1, 1, 12, 1), instruction(4, 1),
             instruction(0x21, X+64, X, X+32, 2, 3, fmt=1))
        send("reserve", 128, epoch, 3, reserve)

    weights = instruction(0x10, X, 0, 1, 24)
    reserve = instruction(0x81, 7, 1, 8)
    store = instruction(0x11, X+64, 7, 1, 8)
    flush = instruction(0x82, 7, 1, 64, 0, 8)
    for ep in (0, 128):
        send("report", ep, 0, 0, instruction(3))
    start(1)
    denied(1, 1)
    math(2)
    send("store", 0, 2, 2, store)
    for _ in range(32):
        send("retry", 0, 2, 2, store, route="wire")
    send("flush", 128, 2, 4, flush)
    idle()
    send("stale", 0, 2, 2, store, route="wire", code=3)
    start(3)
    send("reserve", 128, 3, 1, reserve)
    send("invalid_local", 0, 3, 1, store, route="wire", code=10, detail=X+64)
    denied(3, 2)
    send("tx_inflight", 0, 0, 0, instruction(3), route="pending_tx")
    idle()
    math(4)
    send("store", 0, 4, 2, store, code=14, detail=4)
    send("retry", 0, 4, 2, store, route="wire", code=14, detail=4)
    send("flush", 128, 4, 4, flush, code=11, detail=7)
    for i in range(8):
        send("not_published", 128, 4, 5+i, instruction(0x80, 2, 1, 64+i, 0, 1), code=10, detail=64+i)
    idle()
    math(5)
    send("mdma_inflight", 0, 5, 2, store, route="cut")
    idle()
    send("stale", 0, 5, 2, store, route="wire", code=3)
    return rows


def check_math(r):
    # Independent exact dot products of [1,2,3], [-1,0,4] with [2,-1,3].
    out = struct.pack("<2f", 9, 10)
    payloads = [struct.pack("<6f", 1, 2, 3, -1, 0, 4), struct.pack("<3f", 2, -1, 3), out]
    expected, releases, transport = [], [], sha256()
    for epoch in (2, 4, 5):
        for j, data in enumerate(payloads):
            read, size = j != 2, len(data)
            seq, window, local = (1 if read else 2), (0, 1, 7)[j], 0x24000000 + j * 32
            moved = size if read else {2: 8, 4: 7, 5: 0}[epoch]
            seg = dict(epoch=epoch, seq=seq, read=read, local=local, address=window*65536, requested=size,
                       moved=moved, ir=0x5aa5 if read else 0xa55a, request=22)
            transport.update(struct.pack("<7I", epoch, seq, window, 1, size, 0, read))
            if moved:
                seg.update(payload=data[:moved].hex())
                releases.append(dict(epoch=epoch, seq=seq, window=window, read=read, commit=moved == size, moved=moved))
                transport.update(struct.pack("<3I", local, 0, moved))
                transport.update(data[:moved])
            expected.append(seg)
    require(encode(r["segments"]) == encode(expected) and encode(r["releases"]) == encode(releases)
            and r["mdma_sha256"] == transport.hexdigest(), "MDMA bytes, order or release mismatch")
    require(r["result"] == dict(readback_f32le_hex=out.hex(),
                state=[3, 3, 0, 2, 1, 0, 0, 3, 3, 0, 1, 5, 0, 0, 0, 0, 65535, 0, 0, 0],
                stats=dict(dma_commits=3, dma_segments=3, prefetch_bytes=36, flush_bytes=8,
                           load_bytes=36, store_bytes=8)), "wrong GEMV result or traffic")
    require(r["peer_held"] == [5, 2, 7, 1, 8, 0, 0] and r["peer_blocked"] == [
        dict(command=frame(128, 5, 4, [instruction(0x82, 7, 1, 64, 0, 8)]).hex(), status=-1),
        dict(command=frame(128, 6, 0, [instruction(2)]).hex(), status=-1)],
        "peer lease lost on reset")


def check_boot(rx, image, r):
    reasons = ["power_on", "partial", "tx_active", "short_store", "mdma_active"]
    order = ["Reset_Handler", "ExitRun0Mode", "SystemInit", "__libc_init_array", "_init", "main", "HAL_Init",
             "SystemClock_Config", "HAL_OSPI_Init", "HAL_OSPI_MspInit", "HAL_MDMA_Init", "HAL_UART_Init",
             "HAL_UART_MspInit"]
    s, sections = image["symbols"], image["sections"]
    cleared = digest(bytes(sections[".valid"]["bytes"]))
    for i, (reason, boot) in enumerate(zip(reasons, r["boots"], strict=True)):
        require(boot["reason"] == reason and boot["init"] == order and boot["vtor"] == FLASH and
                boot["msp"] == s["_estack"] and boot["pc"] == image["entry"] and
                boot["idle_pc"] == image["success"] and 0x2001c000 <= boot["handoff_sp"] < s["_estack"] and
                boot["enabled"] == sorted([11+rx, 12, 39]), "boot sequence " + reason)
        require(boot["data_sha256"] == image["loads"][2]["sha256"] != boot["old_data_sha256"] and
                boot["copy_words"]*4 == sections[".data"]["bytes"] and
                boot["zero_words"]*4 == sections[".bss"]["bytes"] and
                boot["old_bss_sha256"] != digest(bytes(sections[".bss"]["bytes"])) and
                boot["writers"] == [s["CopyDataInit"]+2, s["FillZerobss"]], "startup records " + reason)
        require(boot["valid_after_sha256"] == cleared and (boot["rx_ndtr"], boot["tx_ndtr"]) == (2048, 0) and
                boot["counters"] == dict(consumed=0, rx_turns=0, tx_complete=0), "dirty start " + reason)
        if not i:
            require(all(v == digest(b"\x6b"*sections[k]["bytes"]) for k, v in boot["retained"].items()),
                    "expected nonzero initial memories")
            continue
        prior = r["before_reset"][i-1]
        require(prior["reason"] == reason and prior["ram"] == boot["retained"] and
                prior["consumed"] + prior["queued"] == 2048*(prior["turns"]+1)-prior["rx_ndtr"],
                "retained SRAM or cursor mismatch " + reason)
    parser, tx, short, cut = r["before_reset"]
    require(parser["turns"] == 1 and parser["queued"] == 21 and parser["state"][-1] == 31 and
            parser["ram"][".valid"] != cleared and parser["tx_complete"] == 1 and
            parser["lab_args"] == [2, 1, 2, 2, 7, 1, 8, 0, 0], "missing previous request")
    require(tx["tx_cr"] & 1 and tx["tx_ndtr"] == tx["queued"] == 52 and tx["uart_cr3"] & 0x80 and
            tx["tx_complete"] == 0 and tx["lab_status"] == 3, "not a pending UART TX")
    require(short["state"][9:12] == [1, 4, 4] and short["peer"]["store_bytes"] == 7 and
            short["peer"]["flush_bytes"] == 0 and short["lab_args"][:2] == [2, 0], "short STORE visibility")
    require(cut["mdma_ccr"] & 1 and cut["ospi_cr"] & 4 and cut["lease"] == r["peer_held"] and
            cut["lab_args"] == [1, 0, *r["peer_held"]] and cut["peer"]["store_bytes"] == 0 and
            r["final_state"] == [0]*20 and r["diagnostic"] == [0x5349414e, 0, 3, 0, 0, 0, 0],
            "active transfer or stale state")


def check_residue(image, r, rows):
    """Reconstruct every byte of the retained pools and DMA buffers outside the model."""
    rx = bytearray(b"\x6b"*2048)
    tx = bytearray(b"\x6b"*64)
    stale = frame(0, 2, 3, [instruction(0x13, X, 8, 0x33)])
    axi = bytearray(b"\x6b"*262144)
    struct.pack_into("<6f", axi, 0, 1, 2, 3, -1, 0, 4)
    struct.pack_into("<3f", axi, 32, 2, -1, 3)
    struct.pack_into("<2f", axi, 64, 9, 10)
    maps = image["sections"][".valid"]
    offset = image["symbols"]["aximap"] - maps["base"]
    valid = bytearray(maps["bytes"])
    for address, n in ((0, 24), (32, 12), (64, 8)):
        for byte in range(address, address+n):
            valid[offset + byte//8] |= 1 << (byte % 8)
    current = 0
    sessions = iter(r["before_reset"])

    def receive(payload):
        nonlocal current
        for byte in payload:
            rx[current % len(rx)] = byte
            current += 1

    for row in rows:
        if row["label"] == "idle":
            prior = next(sessions)
            reason = prior["reason"]
            if reason in ("partial", "tx_active"):
                receive(stale)
            ram = prior["ram"]
            expected = bytes(len(valid)) if reason == "tx_active" else valid
            require(ram[".valid"] == digest(expected), "retained validity " + reason)
            require(prior["turns"] == current // 2048 and prior["rx_ndtr"] == 2048 - current % 2048 and
                    ram[".dma_rx"] == digest(rx) and ram[".dma_tx"] == digest(tx),
                    "retained UART buffers " + reason)
            require(ram[".axi_pool"] == digest(axi) and ram[".dtcm_pool"] == digest(b"\x6b"*98304),
                    "retained local bytes " + reason)
            current = 0
            if reason == "partial":
                receive(stale[31:])
        data = bytes.fromhex(row["command"])
        if data[5] == 0:
            receive(data)
            if "reply" in row:
                tx[:52] = bytes.fromhex(row["reply"])


def verify_route(rx, image, r):
    require(r["elf_sha256"] == image["elf_sha256"] and r["cpu_model"] == 10 and
            r["uart_sha256"] == image["uart_sha256"] and (r["rx"], r["tx"]) == (rx, 1), "wrong CPU route")
    require(all(r["bound"][key] == value for key, value in legacy.PARAMETERS.items()) and
            r["clocks"]["actual_baud"] == 3000000, "clock or OSPI mismatch")
    rows = expected_frames()
    for i, (expected, actual) in enumerate(zip(rows, r["steps"], strict=True), 1):
        require(expected == actual, f"request/reply mismatch at step {i} ({expected['label']})")
    uart = [packet for step in rows if (packet := bytes.fromhex(step["command"]))[5] == 0]
    # UART extras are the split frame, its suffix after reset, and a queued
    # packet at the second reset. TX is cut once and MDMA once without a reply.
    replies = len(uart)-2
    require(r["received"] == sum(map(len, uart)) + 52+21+52 and r["replies"] == replies and
            r["irq"] == {"15": 5, str(27+rx): 1, "28": replies, "55": replies}, "wrong UART/IRQ counts")
    require(r["calls"] == dict(HAL_MDMA_IRQHandler=8, HAL_MDMA_Start_IT=9, HAL_OSPI_Command=9,
            HAL_OSPI_IRQHandler=7, HAL_OSPI_Receive_DMA=6, HAL_OSPI_Transmit_DMA=3, HAL_UART_Receive_DMA=5,
            HAL_UART_Transmit_DMA=replies+1, board_send=replies+1, fw_kernel=3, fw_ospi_bind=5, lab_decide=46),
            "wrong HAL or kernel execution counts")
    check_boot(rx, image, r)
    check_math(r)
    check_residue(image, r, rows)
    return dict(rx=rx, elf_sha256=r["elf_sha256"], boots=len(r["boots"]), copy_words=r["boots"][0]["copy_words"],
                zero_words=r["boots"][0]["zero_words"], steps=len(rows), uart_received=r["received"],
                uart_replies=replies, irq=r["irq"], readback_f32le_hex=r["result"]["readback_f32le_hex"],
                mdma_sha256=r["mdma_sha256"], short_store_unpublished_bytes=8, interrupted_lease_held=True)


def common(r):
    """DTCM includes different HAL handles and the old stack for each stream."""
    routes = {"rx", "uart_sha256", "elf_sha256", "irq", "boots"}
    same = {k: v for k, v in r.items() if k not in routes}
    same["boots"] = []
    for i, boot in enumerate(r["boots"]):
        item = dict(boot)
        del item["enabled"]
        if i:
            del item["old_bss_sha256"]
            itcm, _, axi, dma = item["sram_sha256"]
            item["sram_sha256"] = [itcm, axi, dma]
        same["boots"].append(item)
    return encode(same)


def collect(args, work, stages):
    stages.append("rebuild_linux_sources")
    vendor = legacy.compare_boards(args.st_root, args.suite, work, legacy.PARAMETERS)
    stages.append("build_firmware_and_c_peer")
    sdk = port.library(work)
    peer = work/"peer"
    peer.mkdir()
    port.add_cluster(peer, None)  # Only the library and adapters go into the sandbox.
    routes, summary = [], []
    for source in vendor["projects"]:
        rx = source["rx"]
        stages.append(f"link_rx{rx}")
        raw = read_file(args.suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
        require(digest(raw) == source["report_sha256"], "source report changed")
        pads = {k: v["af"] for k, v in json.loads(raw)["pins"].items()}
        out, image = link(work, rx, pads, peer)
        stages.append(f"isolated_rx{rx}")
        result = execute(args.wheel, out)
        stages.append(f"check_rx{rx}")
        summary.append(verify_route(rx, image, result))
        routes.append(dict(rx=rx, image=image, cpu=result, source_sha256=source["source_sha256"]))
    stages.append("compare_routes")
    a, b = routes
    diff = {k for k, v in a["image"]["objects"].items() if b["image"]["objects"][k] != v}
    require(diff == {"main.c.obj", "stm32h7xx_it.c.obj", "stm32h7xx_hal_msp.c.obj", "board_hal.o"} and
            a["image"]["elf_sha256"] != b["image"]["elf_sha256"] and
            a["image"]["startup_sha256"] == b["image"]["startup_sha256"],
            "unexpected differences between RX objects " + str(sorted(diff)))
    require(common(a["cpu"]) == common(b["cpu"]), "RX0/RX2 execution differs")
    modules = [*legacy.SOURCES, *legacy.MODULES, HERE/"hal19.ld", HERE/"test_hal19.py", HERE/"hal19_model.py",
               HERE/"test_linear19.py", HERE/"arm_cluster.py", HERE/"test_ospi.py", HERE.parent/"test_boot.py",
               legacy.M7/"boot_model.py", HERE.parent/"replay.py", HERE.parent/"replay.c", HERE.parent/"mock_windows.h",
               HERE.parent/"test_m7.py", HERE.parent/"test_compute.py", legacy.INTEGRATION/"check_hal_clock.py",
               ROOT/"firmware/h723/board.h", ROOT/"firmware/port/ospi.h", ROOT/"firmware/port/console.h",
               ROOT/"tools/boards/board_suite.py", ROOT/"tools/boards/cubemx_ospi.py", ROOT/"tools/boards/cubemx_lab.py",
               Path(__file__).resolve(), SCRIPT, CPU, BOARD]
    report = dict(SCOPE, linux=vendor, routes=routes, peer_sha256=digest((peer/"peer.so").read_bytes()),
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
    with TemporaryDirectory(prefix="reset19-") as tmp:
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
