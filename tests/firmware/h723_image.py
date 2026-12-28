"""Independent ELF and GNU map checks for the pinned H723ZE lab and auto19.

Files are only read as data. This module never calls a tool or writes an image.
"""
from hashlib import sha256
import re
import struct

import verify

FLASH, LIMIT = 0x08000000, 0x08080000
DTCM, SYSTEM, TOP = 0x20000000, 0x20018000, 0x20020000
AXI, DMA = 0x24000000, 0x30004000
POOLS = {".axi_pool": (AXI, 262144), ".valid": (AXI+262144, 45056), ".dtcm_pool": (DTCM, 98304),
         ".dma_rx": (DMA, 2048), ".dma_tx": (DMA+2048, 64)}
LINKED = ("commands", "ram", "auto")
FIELDS = ("_sdata", "_edata", "_sidata", "_sbss", "_ebss", "_estack", "g_pfnVectors")
HEX = r"(0x[0-9a-fA-F]+)"


def need(condition, label):
    if not condition:
        raise ValueError(label)


def aligned(n, alignment):
    return (n+alignment-1) & -alignment


def disjoint(intervals, label):
    end = 0
    for begin, n in sorted(intervals):
        need(end <= begin and 0 < n <= 2**32-begin, label)
        end = begin+n


def table(raw, fields):
    """Collect all nonempty SHF_ALLOC sections, not just the fixed tensor pools."""
    header = struct.unpack_from("<16sHHIIIIIHHHHHH", raw)
    _, _, _, _, _, phoff, shoff, flags, _, _, count, _, sn, names = header
    need(phoff == 52 and shoff+sn*40 == len(raw) and flags == 0x5000400 and 0 < count <= 7,
         "ELF geometry")
    rows = [struct.unpack_from("<10I", raw, shoff+40*i) for i in range(sn)]

    def string(tab, index):
        off, length = rows[tab][4:6]
        need(rows[tab][1] == 3 and index < length and off+length <= shoff, "string table")
        end = raw.index(b"\x00", off+index, off+length)
        return raw[off+index:end].decode("ascii")

    sections, symbols, metadata = {}, {}, set()
    for i, (idx, typ, bits, base, pos, n, link, _, align, stride) in enumerate(rows):
        name = string(names, idx)
        if typ == 2:
            need(stride == 16 and not n % 16 and pos+n <= shoff, "symbol table")
            for at in range(pos, pos+n, 16):
                label, value, _, info, _, definition = struct.unpack_from("<IIIBBH", raw, at)
                if not definition or not info >> 4:
                    continue
                label = string(link, label)
                if label in fields:
                    need(label not in symbols, "duplicate startup symbol "+label)
                    symbols[label] = dict(value=value, offset=at+4, definition=definition)
        if not n:
            continue
        if not bits & 2:
            need(base == 0, "nonallocated section address")
            metadata.add(name)
            continue
        need(name not in sections and align > 0 and not align & (align-1) and base % align == 0,
             "section name or alignment "+name)
        need(typ == 8 or phoff+32*count <= pos <= shoff-n, "bad file extent "+name)
        sections[name] = dict(base=base, bytes=n, offset=pos, type=typ, flags=bits,
                              alignment=align, index=i, header=shoff+40*i, link=link)
    need(set(symbols) == fields, "missing startup symbols "+str(sorted(fields-symbols.keys())))
    disjoint(((s["base"], s["bytes"]) for s in sections.values()), "section VMA overlap")
    disjoint(((s["offset"], s["bytes"]) for s in sections.values() if s["type"] != 8), "section file overlap")
    return sections, symbols, metadata


def layout(kind, sections, sym):
    auto, linked = kind == "auto", kind in LINKED
    code = aligned(FLASH+716, 1024 if auto else 8 if kind == "ram" else 4)
    start = SYSTEM if linked else DTCM
    stack = 16384 if linked else 1024
    bottom = TOP-stack
    placement = {}

    def place(name, address, typ, flags, alignment, size=None):
        need(name in sections, "missing "+name)
        s = sections[name]
        need((s["base"], s["type"], s["flags"], s["alignment"]) == (address, typ, flags, alignment),
             "section address or attributes "+name)
        need(size is None or size == s["bytes"], "section size "+name)
        placement[name] = address
        return address+s["bytes"]

    place(".isr_vector", FLASH, 1, 2, 1, 716)
    end = place(".text", code, 1, 6, 8 if kind in ("ram", "auto") else 4)
    if not auto:
        end = place(".rodata", end, 1, 2, 8 if kind == "ram" else 4 if linked else 2)
        end = place(".ARM", end, 0x70000001, 0x82, 4, 8)
        need(sections[".ARM"]["link"] == sections[".text"]["index"], "exidx link")
    end = place(".init_array", end, 14, 2, 4, 4)
    sidata = place(".fini_array", end, 15, 2, 4, 4)
    edata = place(".data", start, 1, 3, 4)
    bss_align = 32 if linked and not auto else 4
    begin = aligned(edata, bss_align)
    ebss = place(".bss", begin, 8, 3, bss_align)
    need(not (sidata | edata | ebss) % 4 and ebss <= bottom, "copy or zero range")
    values = dict(_sdata=start, _edata=edata, _sidata=sidata, _sbss=edata, _ebss=ebss,
                  _estack=TOP, g_pfnVectors=FLASH)
    if auto:
        place(".stack", bottom, 8, 3, 1, stack)
        values["_stack_bottom"] = bottom
        heap = 0
        after_heap = ebss
    else:
        # ._user_heap_stack is a linker reservation, not the actual stack base.
        heap = 512
        heap_start = aligned(ebss, 8)
        after_heap = heap_start+heap
        place("._user_heap_stack", ebss, 8, 3, 1, after_heap+stack-ebss)
        values.update(_Min_Heap_Size=heap, _Min_Stack_Size=stack, _sstack=bottom, _end=heap_start)
    if linked:
        for name, (addr, n) in POOLS.items():
            place(name, addr, 8, 3, 1 if auto and name == ".valid" else 32, n)

    need(placement.keys() == sections.keys(), "unexpected allocated section")
    need(all(sym[k] == v for k, v in values.items()), "startup symbol values")
    need(after_heap <= bottom, "heap reaches stack")
    high = sidata+(edata-start)
    slot = 4 if auto else 0
    need(high <= LIMIT-slot, "Flash capacity or model return slot")
    axi_end = AXI+sum(sections[k]["bytes"] for k in (".axi_pool", ".valid")) if linked else 0
    dma_end = DMA+sum(sections[k]["bytes"] for k in (".dma_rx", ".dma_tx")) if linked else 0
    need(axi_end <= AXI+320*1024 and dma_end <= DMA+16384, "DMA or AXI overflow")
    return dict(code=code, flash_end=high, flash_tail=LIMIT-high, return_slot=slot, usable_tail=LIMIT-high-slot,
                data_lma=sidata, data_bytes=edata-start, data_vma=start, zero_start=edata, zero_end=ebss,
                bss_alignment_gap=begin-edata, heap_bytes=heap, heap_alignment_gap=after_heap-heap-ebss,
                stack_bytes=stack, stack_bottom=bottom, dtcm_free=bottom-after_heap,
                axi_tail=AXI+320*1024-axi_end if linked else None,
                dma_tail=DMA+16384-dma_end if linked else None)


def program_headers(kind, raw, headers, s, bounds):
    """Verify run and load addresses separately. NOLOAD never populates Flash."""
    auto, linked = kind == "auto", kind in LINKED
    origin = bounds["data_vma"]
    end = bounds["flash_end"]
    data_size = bounds["data_bytes"]
    expected = []

    def add(k, lma, file_n, ram_n, flags):
        expected.append((k, s[k]["base"], lma, file_n, ram_n, flags))

    if auto:
        add(".isr_vector", FLASH, 716, 716, 4)
    lo = bounds["code"] if auto else FLASH
    n = bounds["data_lma"]-lo
    add(".text" if auto else ".isr_vector", lo, n, n, 5)
    add(".data", bounds["data_lma"], data_size,
        data_size if linked and not auto else bounds["zero_end"]-origin, 6)
    if linked and not auto:
        add(".bss", end, 0, s[".bss"]["bytes"], 6)
    if not auto:
        add("._user_heap_stack", end, 0, s["._user_heap_stack"]["bytes"], 6)
    if linked:
        add(".dtcm_pool", DTCM, 0, SYSTEM-DTCM, 6)
        if auto:
            add(".stack", TOP-16384, 0, 16384, 6)
        add(".axi_pool", AXI, 0, 262144+45056, 6)
        add(".dma_rx", DMA, 0, 2112, 6)
    need(len(headers) == len(expected), "PT_LOAD count")
    image, records = {}, []
    disjoint(((p[2], p[5]) for p in headers), "PT_LOAD VMA overlap")
    disjoint(((p[1], p[4]) for p in headers if p[4]), "PT_LOAD file overlap")
    disjoint(((p[3], p[4]) for p in headers if p[4]), "PT_LOAD LMA overlap")
    for (tp, pos, vma, lma, n, span, flags, align), exp in zip(headers, expected):
        label = exp[0]
        if n:
            need(FLASH <= lma <= LIMIT-n, "Flash PT_LOAD outside xE")
            need(pos == s[label]["offset"] and pos+n <= len(raw), "segment offset "+label)
        need(tp == 1 and (vma, lma, n, span, flags) == exp[1:] and
             align == 65536 and (vma-pos) % align == 0, "PT_LOAD attributes "+label)
        rec = dict(vma=vma, lma=lma, file_bytes=n, memory_bytes=span, offset=pos, flags=flags)
        if n:
            rec["sha256"] = sha256(raw[pos:pos+n]).hexdigest()
        records.append(rec)
    for name, section in s.items():
        addr, n = section["base"], section["bytes"]
        members = [r for r in records if r["vma"] <= addr and addr+n <= r["vma"]+r["memory_bytes"]]
        need(len(members) == 1, "unmapped section "+name)
        r = members[0]
        delta = addr-r["vma"]
        if section["type"] == 8:
            need(delta >= r["file_bytes"], "NOLOAD has payload "+name)
            continue
        need(section["offset"] == r["offset"]+delta and delta+n <= r["file_bytes"],
             "section outside payload "+name)
        image[name] = r["lma"]+delta
    return records, image


def vectors(raw, entry, s, sym, rx):
    offset = s[".isr_vector"]["offset"]
    words = struct.unpack_from("<179I", raw, offset)
    text = s[".text"]

    def thumb(value):
        return value & 1 and text["base"] <= (value & ~1) < text["base"]+text["bytes"]

    need(words[0] == TOP and words[1] == entry == sym["Reset_Handler"] and
         all(v == 0 or thumb(v) for v in words[1:]), "invalid vector or entry")
    handlers = {15: "SysTick_Handler", 27+rx: f"DMA1_Stream{rx}_IRQHandler",
                28: "DMA1_Stream1_IRQHandler", 55: "USART3_IRQHandler"}
    need(all(words[i] == sym[label] and words[i] != sym["Default_Handler"] for i, label in handlers.items())
         and len({words[i] for i in handlers}) == 4, "missing IRQ handler")
    for name in (".init_array", ".fini_array"):
        ptr, = struct.unpack_from("<I", raw, s[name]["offset"])
        need(thumb(ptr), "function pointer "+name)
    return sha256(raw[offset:offset+716]).hexdigest()


def link_map(text, kind, sections, fields, metadata, bounds):
    need(text.count("Memory Configuration") == text.count("Linker script and memory map") == 1, "map headers")
    regions, body = text.split("Memory Configuration")[1].split("Linker script and memory map")
    if kind == "auto":
        expected = dict(TABLE=(FLASH, 1024, "r"), FLASH=(FLASH+1024, 511*1024, "xr"),
                        DTCM=(DTCM, 96*1024, "rw"), SYS=(SYSTEM, 16384, "rw"), STACK=(TOP-16384, 16384, "rw"),
                        AXI=(AXI, 320*1024, "rw"), DMA=(DMA, 16384, "rw"))
    else:
        expected = dict(FLASH=(FLASH, 512*1024, "xr"), ITCMRAM=(0, 64*1024, "xrw"),
                        RAM_D1=(AXI, 320*1024, "xrw"), RAM_D2=(DMA-16384, 32768, "xrw"),
                        RAM_D3=(0x38000000, 16384, "xrw"), DTCMRAM=(DTCM, 128*1024, "xrw"))
        if kind in LINKED:
            expected.update(SIANT_DTCM=(DTCM, 96*1024, "rw"), DTCMRAM=(SYSTEM, 32768, "xrw"))
    pattern = r"^(\w+)\s+"+HEX+r"\s+"+HEX+r"\s+(\w+)\s*$"
    rows = re.findall(pattern, regions, re.M)
    areas = {name: (int(p, 16), int(n, 16), flags) for name, p, n, flags in rows}
    need(len(rows) == len(areas) and areas == expected, "map memory configuration")
    pattern = r"^(\.\S+)\s+"+HEX+r"\s+"+HEX+r"(?:[ \t]+load address[ \t]+"+HEX+r")?[ \t]*$"
    found = set()
    for name, loc, size, source in re.findall(pattern, body, re.M):
        address, n = int(loc, 16), int(size, 16)
        if name not in sections:
            need(n == 0 or (not address and name in metadata), "unknown map allocation "+name)
            continue
        want = sections[name]
        need(name not in found and address == want["base"] and n == want["bytes"], "map section "+name)
        if name == ".data":
            need(source and int(source, 16) == bounds["data_lma"], "map .data load")
        elif source:
            # NOLOAD entries may share this address but have no Flash bytes.
            need(want["type"] == 8 and int(source, 16) == bounds["flash_end"], "unexpected map load "+name)
        found.add(name)
    need(found == sections.keys(), "missing map section")
    for name, entry in fields.items():
        if name == "_end":
            pattern = r"^\s*"+HEX+r"[ \t]+PROVIDE \(_end = \.\)"
        else:
            pattern = r"^\s*"+HEX+r"[ \t]+"+re.escape(name)+r"(?=[ \t]*=|[ \t]*$)"
        addresses = re.findall(pattern, body, re.M)
        expected = entry["value"]
        if name in ("Reset_Handler", "main", "fixture_start"):
            expected &= ~1
        need(len(addresses) == 1 and int(addresses[0], 16) == expected, "map symbol "+name)


def compare_exports(raw, binary, ihex, s, loads, records, info):
    """Compare addresses first. An omitted HEX record never implies a zero byte."""
    need(len(binary) == info["flash_end"]-FLASH, "BIN extent")
    payload = {}
    for key, address in loads.items():
        pos, size = s[key]["offset"], s[key]["bytes"]
        payload.update(enumerate(raw[pos:pos+size], address))
    need(ihex == payload, "HEX coverage or value")
    for r in records:
        n, pos, off = r["file_bytes"], r["offset"], r["lma"]-FLASH
        if n:
            need(raw[pos:pos+n] == binary[off:off+n], "BIN vs PT_LOAD")
    missing = [a for a in range(FLASH, info["flash_end"]) if a not in payload]
    need(missing == list(range(FLASH+716, info["code"])) and
         all(binary[x-FLASH] == 0 for x in missing), "unexpected gap")
    # This comparison is hypothetical, and never authorizes a programmer.
    erased = bytes(ihex.get(x, 255) for x in range(FLASH, info["flash_end"]))
    return dict(section_bytes=len(payload), bin_bytes=len(binary), hex_bytes=len(ihex),
                sparse_addresses=missing, bin_sha256=sha256(binary).hexdigest(),
                if_missing_stayed_ff_sha256=sha256(erased).hexdigest(),
                equal_if_missing_stayed_ff=(erased == binary))


def audit(kind, rx, raw, text, binary=None, ihex=None):
    need(kind in ("boards", "ospi", *LINKED) and type(rx) is int and rx in (0, 2), "lab profile")
    auto = kind == "auto"
    names = set(FIELDS) | {"main", "Reset_Handler"}
    names |= ({"fixture_start", "_stack_bottom"} if auto else
              {"_sstack", "_Min_Stack_Size", "_Min_Heap_Size", "_end"})
    entry, programs, occupied, sym = verify.unpack_elf(raw)
    sections, fields, metadata = table(raw, names)
    need(sections.keys() == occupied.keys() and all(sym[n] == v["value"] for n, v in fields.items()),
         "ELF decoding disagreement")
    for name in (("Reset_Handler", "main", "fixture_start") if auto else ("Reset_Handler", "main")):
        need(fields[name]["definition"] == sections[".text"]["index"] and sym[name] & 1 and
             sections[".text"]["base"] <= (sym[name] & ~1) <
             sections[".text"]["base"] + sections[".text"]["bytes"], "entry symbol "+name)
    bounds = layout(kind, sections, sym)
    records, loads = program_headers(kind, raw, programs, sections, bounds)
    vector_hash = vectors(raw, entry, sections, sym, rx)
    link_map(text, kind, sections, fields, metadata, bounds)
    if auto:
        need(binary is ihex is None and bounds["code"]-FLASH == 1024, "test ELF only")
        export = None
    else:
        export = compare_exports(raw, binary, ihex, sections, loads, records, bounds)
    return dict(profile=kind, rx=rx, entry=entry, elf_sha256=sha256(raw).hexdigest(),
                vector_sha256=vector_hash, symbols={n: v["value"] for n, v in fields.items()},
                sections=sections, loads=loads, programs=records, bounds=bounds, exports=export)
