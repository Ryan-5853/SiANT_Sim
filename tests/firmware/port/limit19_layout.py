"""Layout and load audit for the in-range Linux CPU experiment. Never export an image."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import subprocess

import test_handoff19 as hand

require, port, reset, legacy = hand.require, hand.port, hand.reset, hand.legacy
SCRIPT = Path(__file__).with_name("limit19.ld")
BASE, CODE, STOP, LIMIT = 0x08000000, 0x08000400, 0x0807fffc, 0x08080000
POOL, SYS, STACK, TOP = 0x20000000, 0x20018000, 0x2001c000, 0x20020000
AXI, DMA = 0x24000000, 0x30004000
REGIONS = dict(TABLE=(BASE, CODE), FLASH=(CODE, LIMIT), DTCM=(POOL, SYS), SYS=(SYS, STACK),
               STACK=(STACK, TOP), AXI=(AXI, AXI+320*1024), DMA=(DMA, DMA+16384))
digest = hand.digest


def inputs(work, rx, proof):
    parent = work/f"rx{rx}"
    objects = []
    for name in [*(key+".c.obj" for key in legacy.VENDOR), reset.STARTUP+".obj"]:
        obj, = (work/f"ospi/ospi-rx{rx}/build").rglob(name)
        objects.append(obj)
    objects.extend(parent/(s.stem+".o") for s in legacy.SOURCES)
    wrapper = parent/"logical-node.o"
    require({p.name: digest(p.read_bytes()) for p in objects} == proof["objects"] and
            digest(wrapper.read_bytes()) == proof["wrapper_object_sha256"], "wrong vendor, port or identity object")
    return ("arm-none-eabi-gcc", *port.ARCH, "--specs=nano.specs",
            "-Wl,--gc-sections,--build-id=none,-u,hal_prepare,-u,hal_service,--wrap=fw_ospi_bind",
            *objects, wrapper, work/port.LIBRARY, "-lm")


def link(work, rx, proof, private):
    args = inputs(work, rx, proof)
    elf, report = private/"limit.elf", private/"limit.map"
    port.run(private, *args, "-T", SCRIPT, "-o", elf, "-Wl,-Map="+str(report))
    return elf, report


def overflow(work, rx, proof, private, budgets):
    """Link the same objects, adding just one byte past each region. All must fail."""
    args = inputs(work, rx, proof)
    good = SCRIPT.read_text()
    marker = "    /DISCARD/"
    require(good.count(marker) == 1, "ambiguous overflow probe insertion")
    failed = {}
    for name, row in budgets.items():
        bad = private/f"spill-{name}.ld"
        elf = private/f"spill-{name}.elf"
        space = row["free"]
        trial = f"    .spill : {{ . += {space}; BYTE(1) }} > {name}\n"
        bad.write_text(good.replace(marker, trial+marker))
        process = subprocess.run([*args, "-T", bad, "-o", elf], cwd=private, capture_output=True, text=True,
                                 env={"PATH": os.environ["PATH"], "LC_ALL": "C",
                                      "TMPDIR": str(private)}, timeout=30)
        expected = f"region `{name}' overflowed by 1 byte"
        require(process.returncode != 0 and not elf.exists() and any(line.endswith(expected) for line in process.stderr.splitlines()),
                f"{name} linker failed for the wrong reason: {process.stderr[:600]}")
        failed[name] = dict(added=space+1, reason=expected)
    # Consume the last four bytes without crossing the silicon limit.
    # The independent model return guard must still reject this layout.
    require(good.count("    .data : {") == 1, "ambiguous model slot probe")
    bad, elf = private/"spill-return.ld", private/"spill-return.elf"
    gap = budgets["FLASH"]["free"]
    bad.write_text(good.replace("    .data : {", f"    .consume : {{ . += {gap-1}; BYTE(0) }} > FLASH\n    .data : {{"))
    process = subprocess.run([*args, "-T", bad, "-o", elf], cwd=private, capture_output=True, text=True, timeout=30)
    reason = "overlap with model return address"
    require(process.returncode != 0 and not elf.exists() and reason in process.stderr and
            "overflowed" not in process.stderr, "return sentinel accepted or failed for the wrong reason")
    failed["model_return"] = dict(added=gap, reason=reason)
    return failed


def shifted(address):
    return address - (LIMIT-CODE) if LIMIT <= address < LIMIT+524288 else address


def section_table(raw, sections):
    """Validate types, permissions, alignment and file coverage, including NOBITS."""
    start = struct.unpack_from("<I", raw, 32)[0]
    count, strings = struct.unpack_from("<HH", raw, 48)
    names = struct.unpack_from("<I", raw, start+40*strings+16)[0]
    checked = {}
    for i in range(count):
        head = start+i*40
        key, kind, flags, at, offset, size, _, _, align, _ = struct.unpack_from("<10I", raw, head)
        if not flags & 2:
            continue
        name = raw[names+key:raw.index(0, names+key)].decode("ascii")
        actual = sections.get(name)
        require(actual and name not in checked and size == actual["bytes"], "missing or repeated section")
        expected = {".text": (1, 6), ".isr_vector": (1, 2), ".init_array": (14, 2),
                    ".fini_array": (15, 2), ".data": (1, 3)}.get(name, (8, 3))
        require((kind, flags) == expected and align and not align & (align-1) and not at % align,
                "wrong section type, flags or alignment " + name)
        require(kind == 8 or offset+size <= len(raw), "section payload past ELF end")
        checked[name] = dict(type=kind, flags=flags, alignment=align)
    require(checked.keys() == sections.keys(), "section coverage")
    return checked


def inspect(raw, old, old_vectors):
    """The earlier ELF is a placement reference only. Enforce the xE limits independently."""
    entry, headers, sections, sym = port.unpack_elf(raw)
    attr = section_table(raw, sections)
    need = {".isr_vector": (BASE, 716), ".text": (CODE, old["sections"][".text"]["bytes"]),
            ".dtcm_pool": (POOL, 98304), ".data": (SYS, old["sections"][".data"]["bytes"]),
            ".stack": (STACK, 16384), ".axi_pool": (AXI, 262144), ".valid": (AXI+262144, 45056),
            ".dma_rx": (DMA, 2048), ".dma_tx": (DMA+2048, 64)}
    text_end = CODE + need[".text"][1]
    sidata = text_end + 8
    data_size = need[".data"][1]
    edata = SYS + data_size
    bss_size = old["sections"][".bss"]["bytes"]
    ebss = edata + bss_size
    need.update({".init_array": (text_end, 4), ".fini_array": (text_end+4, 4), ".bss": (edata, bss_size)})
    require({key: (s["base"], s["bytes"]) for key, s in sections.items()} == need, "unexpected RAM or Flash layout")
    limits = dict(g_pfnVectors=BASE, _sdata=SYS, _edata=edata, _sidata=sidata, _sbss=edata,
                  _ebss=ebss, _estack=TOP, _stack_bottom=STACK, lab_axi=AXI)
    require(all(sym[k] == v for k, v in limits.items()) and
            sidata+data_size <= STOP and ebss <= STACK and not (sidata | edata | ebss) % 4,
            "wrong copy, zero or stack bounds")
    # File-backed bytes consume physical Flash. Zero-fill and stack segments
    # have RAM extents but consume no payload at their physical addresses.
    expected = [
        (".isr_vector", BASE, BASE, 716, 716, 4),
        (".text", CODE, CODE, sidata-CODE, sidata-CODE, 5),
        (".data", SYS, sidata, data_size, ebss-SYS, 6),
        (".dtcm_pool", POOL, POOL, 0, 98304, 6),
        (".stack", STACK, STACK, 0, TOP-STACK, 6),
        (".axi_pool", AXI, AXI, 0, 262144+45056, 6),
        (".dma_rx", DMA, DMA, 0, 2048+64, 6)]
    require(len(headers) == len(expected), "wrong program header count")
    programs, loads = [], []
    previous = 52+32*len(headers)
    for header, required in zip(headers, expected):
        kind, pos, vma, lma, size, span, flags, alignment = header
        name = required[0]
        require(kind == 1 and (vma, lma, size, span, flags) == required[1:] and
                alignment == 65536 and (vma-pos) % alignment == 0, "wrong PT_LOAD for " + name)
        block = dict(offset=pos, vma=vma, lma=lma, bytes=size, span=span, flags=flags, alignment=alignment)
        programs.append(block)
        if size:
            require(pos == sections[name]["offset"] and previous <= pos <= len(raw)-size and
                    BASE <= lma <= STOP-size, "aliased or out-of-range load")
            previous = pos+size
            block["sha256"] = digest(raw[pos:previous])
            loads.append(block)
    for name in (".init_array", ".fini_array"):
        pos = sections[name]["offset"]
        require(pos-loads[1]["offset"] == sections[name]["base"]-CODE and
                CODE <= struct.unpack_from("<I", raw, pos)[0] < text_end, "misplaced init/fini entry")
    vectors = struct.unpack_from("<179I", raw, loads[0]["offset"])
    require(entry == sym["Reset_Handler"] == vectors[1] and vectors[0] == TOP and
            all(not v or (v & 1 and CODE <= v < text_end) for v in vectors[1:]) and
            vectors == tuple(map(shifted, old_vectors)), "startup or IRQ relocation")
    vector_map = {k: vectors[int(k)] for k in old["vectors"]}
    require(vector_map == {k: shifted(v) for k, v in old["vectors"].items()}, "IRQ fields differ")
    occupied = [716, sidata+data_size-CODE, 98304, ebss-SYS, TOP-STACK, 307200, 2112]
    budgets = {name: dict(start=start, end=end, used=n, free=end-start-n)
               for (name, (start, end)), n in zip(REGIONS.items(), occupied)}
    require(all(v["free"] >= 0 for v in budgets.values()), "negative headroom")
    flash = dict(payload=sum(p["bytes"] for p in loads), high_water=sidata+data_size-BASE,
                 vector_gap=CODE-BASE-716, end=sidata+data_size, tail=LIMIT-sidata-data_size,
                 return_slot=LIMIT-STOP, usable_tail=STOP-sidata-data_size)
    require(flash["payload"]+flash["vector_gap"] == flash["high_water"], "unaccounted load gap")
    physical = sha256()
    cursor = BASE
    for p in loads:
        physical.update(b"\xff" * (p["lma"]-cursor))
        physical.update(raw[p["offset"]:p["offset"]+p["bytes"]])
        cursor = p["lma"]+p["bytes"]
    physical.update(b"\xff" * (LIMIT-cursor))
    flash["mapping_sha256"] = physical.hexdigest()
    image = dict(entry=entry, sections=sections, symbols=sym, vectors=vector_map, loads=loads,
                 sha256=digest(raw), uart=old["uart"], pads=old["pads"])
    audit = dict(regions=budgets, flash=flash, programs=programs, attributes=attr, startup=limits,
                 vector_words=len(vectors), vectors_sha256=loads[0]["sha256"])
    return image, audit


def audit_map(text, image):
    """Check the linker map independently. Ignore only unallocated debug and path metadata."""
    require(text.count("Memory Configuration") == text.count("Linker script and memory map") == 1,
            "wrong map headers")
    memory, script = text.split("Memory Configuration")[1].split("Linker script and memory map")
    rows = re.findall(r"^(\w+)\s+(0x\w+)\s+(0x\w+)\s+(\w+)\s*$", memory, re.M)
    expect = [(k, a, b-a, ("r" if k == "TABLE" else "xr" if k == "FLASH" else "rw"))
              for k, (a, b) in REGIONS.items()]
    require([(n, int(a, 16), int(l, 16), attrs) for n, a, l, attrs in rows] == expect, "map regions differ")
    sections = image["sections"]
    current, seen, fills = "", set(), []
    for line in script.splitlines():
        if line.startswith("."):
            current, *rest = line.split()
            if current in sections:
                s = sections[current]
                require(current not in seen and tuple(int(v, 16) for v in rest[:2]) == (s["base"], s["bytes"]),
                        "map duplicate or range mismatch " + current)
                if current == ".data":
                    require(rest[2:4] == ["load", "address"] and len(rest) == 5 and
                            int(rest[4], 16) == image["symbols"]["_sidata"], "wrong .data LMA in map")
                seen.add(current)
        elif current in sections and line.strip().startswith("*fill*"):
            _, at, length, *_ = line.split()
            address, size = int(at, 16), int(length, 16)
            s = sections[current]
            require(s["base"] <= address <= s["base"]+s["bytes"]-size and size > 0, "misplaced linker fill")
            if current == ".stack":
                require(size == 16384, "stack reservation lost")
            else:
                require(current in (".text", ".data") and
                        (not fills or address >= fills[-1]["start"] + fills[-1]["bytes"]), "overlapping map fill")
                fills.append(dict(section=current, start=address, bytes=size))
    require(seen == sections.keys(), "missing output section in map")
    return dict(fills=fills, included_padding=sum(row["bytes"] for row in fills))


def local_symbols(private, elf, image, old):
    sym = image["symbols"]
    body = hand.port.run(private, "arm-none-eabi-nm", "-P", "-S", "--defined-only", elf)
    ram = dict(aximap=(AXI+262144+12288, 32768), dtcmmap=(AXI+262144, 12288), dtcm=(POOL, 98304),
               rx_buffer=(DMA, 2048), tx_buffer=(DMA+2048, 64), lab_axi=(AXI, 262144))
    visible = {}
    for row in body.splitlines():
        name, kind, addr, *size = row.split()
        value = int(addr, 16)
        if name in ram:
            require(name not in visible and kind in ("b", "B") and (value, int(size[0], 16)) == ram[name],
                    "wrong pool, validity map or DMA symbol " + name)
            visible[name] = dict(base=value, bytes=ram[name][1])
        if name in ("CopyDataInit", "FillZerobss", "aximap", "dtcmmap", "consumed", "rx_turns", "tx_complete"):
            require(name not in sym, "ambiguous local symbol " + name)
            sym[name] = value
    require(visible.keys() == ram.keys(), "missing RAM symbol")
    require(sym.keys()-old["symbols"].keys() == {"_stack_bottom"} and
            all(sym[k] == shifted(v) for k, v in old["symbols"].items()), "relocation changed symbols")
    return visible


def reject_corruption(raw, old, words, map_text, image):
    """Mutate private byte arrays only. Never write a patched executable."""
    accepted = []
    ph = struct.unpack_from("<I", raw, 28)[0]
    vectors = image["loads"][0]["offset"]
    start = image["symbols"]["_sidata"]
    probes = (
        ("entry", 24, CODE+1),
        ("msp", vectors, TOP+4),
        ("reset_alias", vectors+4, image["vectors"]["15"]),
        ("non_thumb_irq", vectors+55*4, image["vectors"]["55"]-1),
        ("vector_file_short", ph+16, 715),
        ("text_writable", ph+32+24, 7),
        ("data_overlaps_text", ph+64+12, start-1),
        ("data_past_flash", ph+64+12, LIMIT-image["loads"][2]["bytes"]+1),
        ("bss_crosses_stack", ph+64+20, STACK-SYS+1),
        ("stack_crosses_dtcm", ph+128+20, TOP-STACK+1),
        ("axi_maps_truncated", ph+160+20, 307199),
        ("uart_shift", ph+192+8, DMA+1))
    for name, at, value in probes:
        bad = bytearray(raw)
        struct.pack_into("<I", bad, at, value)
        try:
            inspect(bad, old, words)
        except ValueError:
            accepted.append(name)
        else:
            raise AssertionError("accepted ELF corruption " + name)
    for name, body in (("duplicate_map", map_text+"\n.data           0x20018000 0x80\n"),
                       ("wrong_map_lma", re.sub(r"(?m)^(\.data\s+\S+\s+\S+\s+load address )0x\w+",
                                                r"\g<1>0x08080000", map_text))):
        try:
            audit_map(body, image)
        except ValueError:
            accepted.append(name)
        else:
            raise AssertionError("accepted MAP corruption " + name)
    return accepted


def build(work, rx, old_folder, proof, private):
    elf, report = link(work, rx, proof, private)
    old = json.loads((old_folder/"port.json").read_bytes())
    prior = (old_folder/"port.elf").read_bytes()
    require(digest(prior) == proof["elf_sha256"] == old["sha256"], "old ELF changed")
    old_vectors = struct.unpack_from("<179I", prior, old["loads"][0]["offset"])
    raw, text = elf.read_bytes(), report.read_text()
    image, audit = inspect(raw, old, old_vectors)
    audit.update(linker=audit_map(text, image), ram_symbols=local_symbols(private, elf, image, old))
    code = image["sections"][".text"]
    idle = legacy.idle_loop(port.run(private, "arm-none-eabi-objdump", "-d", elf),
                            bytes(CODE-BASE) + raw[code["offset"]:code["offset"]+code["bytes"]])
    require(idle == shifted(old["success"]), "different idle loop")
    image["success"] = idle
    audit["rejected"] = reject_corruption(raw, old, old_vectors, text, image)
    audit["spill"] = overflow(work, rx, proof, private, audit["regions"])
    audit["old_vector_sha256"] = old["loads"][0]["sha256"]
    return image, audit, elf
