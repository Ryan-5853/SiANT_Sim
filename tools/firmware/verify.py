"""Independent standard-library verifier for generated GNU Arm H723 command images."""
import hashlib
import json
from pathlib import Path
import re
import struct
import sys


# All generated inputs of this narrow profile must be accounted for.
PROJECT_FILES = frozenset((
    "CMakeLists.txt", "README.md", "arm-none-eabi.cmake", "board.c", "board.h",
    "command.c", "command.h", "config.h", "h723.ld", "main.c", "startup.S",
    "stream.c", "stream.h", "verify.py", "vectors.json", "resolved.json",
    "resources.json", "hardware.json", "capabilities.json",
))


RAM_FILES = frozenset(("compute.h", "compute_internal.h", "compute.c", "layout.c", "kernels.c",
                       "port_hal.h", "port_hal.c", "ram_loop.h", "ram_loop.c"))


def build_identity(inputs, report):
    """Bind all exported resources and capabilities to the ID compiled into Flash."""
    capabilities = dict(report["capabilities"])
    capabilities.pop("build_id", None)
    fields = dict(files=inputs, capabilities=capabilities, resolved=report["resolved"],
                  resources=report["resources"], hardware=report["hardware"])
    text = json.dumps(fields, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ImageError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ImageError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def affected_sectors(flash, loads, protected=()):
    """Every byte, then the full erase footprint, must belong to writable Flash."""
    origin, sector = flash["origin"], flash["sector_bytes"]
    size, capacity = flash["bytes"], flash["device_bytes"]
    require((origin, sector, capacity) == (0x08000000, 131072, 524288), "unsupported Flash geometry")
    require(0 < size <= capacity, "invalid application partition")
    seen = set()
    for load in loads:
        start = load["base"] - origin
        count = load["bytes"]
        require(type(start) is int and type(count) is int and 0 <= start < size and 0 < count <= size - start,
                "load outside application")
        first, last = start // sector, (start + count - 1) // sector
        require((last + 1) * sector <= size, "erase outside application")
        seen.update(range(first, last + 1))
    require(seen and not seen.intersection(flash["reserved_sectors"]), "empty or reserved erase range")
    # Installer metadata may protect a few bytes inside an otherwise valid sector.
    # Even when the data intervals are disjoint, an erase must not touch those bytes.
    for region in protected:
        offset, length = region["base"] - origin, region["bytes"]
        require(0 <= offset < capacity and 0 < length <= capacity - offset, "invalid protected range")
        first, last = offset // sector, (offset + length - 1) // sector
        require(not seen.intersection(range(first, last + 1)), "erase would touch a protected range")
    return sorted(seen)


def read_hex(path, base, limit, entry):
    """Parse and checksum Intel HEX. A second byte at the same address is ambiguous."""
    data = {}
    high = 0
    eof = False
    for number, line in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
        where = f"HEX line {number}"
        require(not eof and line.startswith(":"), where)
        record = bytes.fromhex(line[1:])
        require(len(record) >= 5 and record[0] + 5 == len(record) and sum(record) % 256 == 0, where)
        size, address, kind = struct.unpack_from(">BHB", record)
        payload = record[4:-1]
        if kind == 0:
            start = high + address
            require(base <= start and start + size <= limit and address + size <= 65536, where)
            for i, byte in enumerate(payload):
                require(start + i not in data, where)
                data[start + i] = byte
        elif kind == 1:
            require(not size and not address, where)
            eof = True
        elif kind in (2, 4):
            require(size == 2 and not address, where)
            high = int.from_bytes(payload, "big") << (4 if kind == 2 else 16)
        elif kind == 5:
            require(size == 4 and not address and int.from_bytes(payload, "big") == entry, where)
        else:
            raise ImageError(f"{where}: unsupported record type {kind}")
    require(eof, "missing HEX EOF")
    return data


def unpack_elf(data):
    header = struct.unpack_from("<16sHHIIIIIHHHHHH", data)
    ident, kind, cpu, version, entry, phoff, shoff, flags, hsize, psize, pn, ssize, sn, names = header
    require(ident[:7] == b"\x7fELF\x01\x01\x01" and (kind, cpu, version) == (2, 40, 1),
            "expected ELF32 little-endian ARM executable")
    require(flags & 0x400 and (hsize, psize, ssize) == (52, 32, 40), "expected hard-float EABI")
    require(pn > 0 and 0 < names < sn, "incomplete ELF table")
    sections = [struct.unpack_from("<10I", data, shoff + i * ssize) for i in range(sn)]
    programs = [struct.unpack_from("<8I", data, phoff + i * psize) for i in range(pn)]

    def string(table, index):
        require(table < sn and index < sections[table][5], "bad string-table index")
        pos = sections[table][4] + index
        end = data.find(b"\x00", pos, sections[table][4] + sections[table][5])
        require(end >= pos, "unterminated name")
        return data[pos:end].decode("ascii")

    allocated, symbols = {}, {}
    for name_idx, typ, attrs, addr, pos, length, link, _, _, entsize in sections:
        if attrs & 2 and length:
            name = string(names, name_idx)
            require(name not in allocated, "duplicate section " + name)
            require(typ == 8 or pos + length <= len(data), "truncated " + name)
            allocated[name] = dict(base=addr, bytes=length, noload=typ == 8, offset=pos)
        if typ == 2:
            require(entsize == 16 and length % 16 == 0 and pos + length <= len(data), "bad symtab")
            for i in range(pos, pos + length, entsize):
                idx, value, _, info, _, sh = struct.unpack_from("<IIIBBH", data, i)
                if sh and (info >> 4):
                    symbols[string(link, idx)] = value
    return entry, programs, allocated, symbols


def inspect_image(project, folder):
    try:
        return _inspect(project, folder)
    except ImageError:
        raise
    except (AttributeError, IndexError, KeyError, ValueError, TypeError, OSError, RecursionError, struct.error) as exc:
        raise ImageError(str(exc)) from exc


def _inspect(project, folder):
    manifest = json.loads((project / "manifest.json").read_text(encoding="utf-8"))
    require(type(manifest["schema_version"]) is int and manifest["schema_version"] == 1,
            "unsupported project manifest")
    image_name = manifest.get("image", "siant-command")
    require(image_name in ("siant-command", "siant-selftest"), "unknown image type")
    ram = image_name == "siant-selftest"
    expected = PROJECT_FILES | RAM_FILES if ram else PROJECT_FILES
    require(expected == manifest["source_sha256"].keys(), "incomplete project manifest")
    for name, expected in manifest["source_sha256"].items():
        path = project / name
        require(path.is_file() and not path.is_symlink() and digest(path) == expected, f"source changed: {name}")
    report = {name: json.loads((project / (name + ".json")).read_text(encoding="utf-8"))
              for name in ("resolved", "hardware", "resources", "capabilities")}
    resources, capabilities = report["resources"], report["capabilities"]
    require(capabilities["deployable"] is False and capabilities["hardware_verified"] is False
            and capabilities["synthetic"] is True and report["resolved"]["board"]["synthetic"] is True
            and capabilities["status"] == "planned" and capabilities["profile"] == "command",
            "project must remain a synthetic, offline command profile")
    require(capabilities.get("boot_selftest") == ("ram-loop-v1" if ram else None) and
            capabilities["data_port"] is False and capabilities["mdma_channels"] == 0 and
            capabilities["ops"] == ["NOP", "HALT", "RESET", "REPORT", "COPY", "FILL"],
            "invalid command or RAM loop capability declaration")
    require(build_identity(manifest["input_sha256"], report) == manifest["build_id"],
            "resource or configuration identity mismatch")
    flash, mem, dma = (resources[k] for k in ("flash", "memory", "dma"))
    base, limit = flash["origin"], flash["origin"] + flash["bytes"]
    require(base == 0x08000000 and base < limit <= base + 524288, "invalid application Flash")
    paths = {e: folder / (image_name + "." + e) for e in ("elf", "hex", "bin", "map")}
    elf = paths["elf"].read_bytes()
    entry, programs, sections, sym = unpack_elf(elf)
    linkmap = paths["map"].read_text(encoding="utf-8")
    pools = mem["pools"]
    stack = 0x20020000 - mem["stack_bytes"]
    axi_end = 0x24000000 + pools["axi"]["region_bytes"]
    axi_free = 0x24000000 + pools["axi"]["bytes"]
    dtcm_free = 0x20000000 + pools["dtcm"]["bytes"]
    regions = {".isr_vector": (base, limit), ".text": (base, limit), ".identity": (base, limit),
               ".itcm": (0, mem["itcm_bytes"]), ".data": (dtcm_free, stack),
               ".diagnostic": (dtcm_free, stack), ".bss": (dtcm_free, stack),
               ".valid": (axi_free, axi_end)}
    exact = {".stack": (stack, mem["stack_bytes"]),
             ".axi_pool": (0x24000000, pools["axi"]["bytes"]),
             ".dtcm_pool": (0x20000000, pools["dtcm"]["bytes"]),
             ".dma_rx": (dma["rx"]["address"], dma["rx"]["bytes"]),
             ".dma_tx": (dma["tx"]["address"], dma["tx"]["bytes"])}
    require(set(sections) == set(regions) | set(exact), "unexpected/missing allocated sections")
    previous = 0
    for name, section in sorted(sections.items(), key=lambda item: item[1]["base"]):
        start, size = section["base"], section["bytes"]
        require(start >= previous, f"overlap at {name}")
        previous = start + size
        if name in exact:
            require((start, size) == exact[name], f"allocation mismatch: {name}")
        else:
            lo, hi = regions[name]
            require(lo <= start and start + size <= hi, f"outside region: {name}")
        require(section["noload"] == (name not in (".isr_vector", ".text", ".identity", ".itcm", ".data")),
                "load type mismatch: " + name)
        match = re.search(r"^" + re.escape(name) + r"\s+(0x[0-9a-f]+)\s+(0x[0-9a-f]+)", linkmap, re.M)
        require(match and tuple(int(n, 16) for n in match.groups()) == (start, size),
                "MAP section mismatch: " + name)
    require(sections[".valid"]["bytes"] >= sum(p["bytes"] // 8 for p in pools.values()), "short validity map")
    require(sections[".diagnostic"]["base"] == sym["siant_diagnostic"], "diagnostic address")
    require(sym["_estack"] == 0x20020000 and sym["_stack_bottom"] == stack, "stack symbols")
    require(sym["_axi_end"] == axi_end, "AXI physical boundary")
    require("fw_request" in sym and "fw_crc32" in sym and "fw_stream_take" in sym, "missing command runtime")
    for name in ("fw_ram_selftest", "fw_hal_init", "fw_hal_take", "fw_kernel", "fw_layout"):
        require((name in sym) == ram, "unexpected self-test linkage: " + name)
    require(sections[".diagnostic"]["bytes"] == (128 if ram else 96), "diagnostic layout")
    for name in ("itcm", "data"):
        section = sections["." + name]
        require(sym["_" + name] == section["base"] and
                sym["_e" + name] == section["base"] + section["bytes"] and
                (section["base"] | section["bytes"] | sym["_s" + name]) % 8 == 0,
                "invalid startup copy range: " + name)
    for name in ("_itcm", "_eitcm", "_sitcm", "_data", "_edata", "_sdata", "_stack_bottom",
                 "_estack", "_axi_end", "siant_diagnostic"):
        match = re.search(r"^\s*(0x[0-9a-f]+)\s+" + name + r"\b", linkmap, re.M)
        require(match and int(match.group(1), 16) == sym[name], "MAP symbol mismatch: " + name)
    require(capabilities["build_id"] == manifest["build_id"], "configuration identity mismatch")
    require(capabilities["pools"] == pools, "pool manifest mismatch")

    # Validate VMA and LMA independently. The linker can pack ITCM and .data into Flash.
    image = {}
    intervals = []
    covered = set()
    for typ, pos, vma, lma, filesz, memsz, _, _ in programs:
        if typ != 1:
            continue
        require(filesz <= memsz and pos + filesz <= len(elf), "invalid PT_LOAD")
        members = []
        for name, section in sections.items():
            start, size = section["base"], section["bytes"]
            if vma <= start and start + size <= vma + memsz:
                require(name not in covered, "multiple PT_LOAD mappings")
                covered.add(name)
                members.append(name)
                if not section["noload"]:
                    require(section["offset"] == pos + start - vma and start - vma + size <= filesz,
                            "section outside segment: " + name)
                    if name in (".itcm", ".data"):
                        load_sym = "_sitcm" if name == ".itcm" else "_sdata"
                        require(sym[load_sym] == lma + start - vma, "invalid startup copy " + name)
                    else:
                        require(vma == lma, "Flash VMA mismatch")
        require(members and min(sections[n]["base"] for n in members) == vma and
                max(sections[n]["base"] + sections[n]["bytes"] for n in members) == vma + memsz,
                "segment has unaccounted space")
        if filesz:
            require(base <= lma and lma + filesz <= limit, "ELF load outside application")
            intervals.append(dict(base=lma, bytes=filesz, runtime=vma))
            for i, byte in enumerate(elf[pos:pos + filesz]):
                require(lma + i not in image, "overlap in Flash")
                image[lma + i] = byte
    require(covered == sections.keys(), "unmapped section")
    require(image and min(image) == base, "wrong image base")
    high = max(image) + 1
    flat = bytes(image.get(i, 0) for i in range(base, high))
    require(paths["bin"].read_bytes() == flat, "BIN differs from ELF")
    require(read_hex(paths["hex"], base, limit, entry) == image, "HEX differs from ELF")

    def content(name):
        section = sections[name]
        pos = section["offset"]
        return elf[pos:pos + section["bytes"]]

    require(content(".identity").rstrip(b"\x00") == manifest["build_id"].encode("ascii"), "build ID")
    require(sections[".isr_vector"]["base"] == base, "vector base")
    vectors = struct.unpack("<179I", content(".isr_vector"))
    require(vectors[0] == sym["_estack"] and entry == vectors[1] and entry & 1 and
            base <= (entry & ~1) < high, "invalid reset vector")
    handlers = {1: "Reset_Handler", 15: "SysTick_Handler", 55: "USART3_IRQHandler"}
    for desc in dma.values():
        handlers[16 + desc["irq_number"]] = f"DMA1_Stream{desc['stream']}_IRQHandler"
    for index, name in handlers.items():
        text = sections[".itcm" if index == 15 else ".text"]
        require(text["base"] <= (sym[name] & ~1) < text["base"] + text["bytes"],
                f"handler outside executable code: {name}")
    for i in range(1, len(vectors)):
        expected = 0 if i in (7, 8, 9, 10, 13) else sym[handlers.get(i, "Default_Handler")] | 1
        require(vectors[i] == expected, f"vector {i} differs from resources")
    sectors = affected_sectors(flash, intervals)
    result = dict(schema_version=1, build_id=manifest["build_id"], verified=True, deployable=False,
                hardware_verified=False, bin_base=base, entry=entry, initial_stack=vectors[0],
                flash_used=high - base, flash_free=limit - high, affected_sectors=sectors,
                diagnostic_address=sym["siant_diagnostic"], loads=intervals, sections=sections,
                sha256={p.name: digest(p) for p in paths.values()})
    if ram:
        result["boot_selftest"] = dict(kind="ram-loop-v1", status="linked_only",
                                       evidence_address=sym["siant_diagnostic"] + 96,
                                       expected_result_bits=[0x41100000, 0x41200000],
                                       physical_transfer=False, hardware_verified=False)
    return result


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python3 verify.py <build directory>")
    try:
        print(json.dumps(inspect_image(Path(__file__).resolve().parent, Path(sys.argv[1])), indent=2))
    except ImageError as exc:
        sys.exit(f"image check failed: {exc}")
