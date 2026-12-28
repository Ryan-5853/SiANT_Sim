"""Rebuild the eight Linux v3 projects and audit both generated-main CPU fixtures."""
import argparse
from hashlib import sha256
from pathlib import Path
import os
import re
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(HERE/"port"), str(ROOT/"tools/firmware")]
import h723_image as image
import test_chain19 as chain
from config import Invalid, encode, parse_json, publish
from ioc import read_file
from h723_image import FLASH, LIMIT, need, verify

SCOPE = dict(schema_version=1, kind="siant-h723ze-image-audit", device="STM32H723ZET6", partition="00",
             hardware_verified=False, deployable=False, flashed=False, host_release_allowed=False,
             physical_protocol=None, external_access=False, exec_on_target=False, stack_peak_bytes=None)


def digest(data):
    return sha256(data).hexdigest()


def negative(record, raw, mapping, binary=None, ihex=None):
    """Change only byte arrays in this process. No corrupt image is ever executed or saved."""
    sections, info = record["sections"], record["bounds"]
    kind, rx = record["profile"], record["rx"]
    faults = {}

    def reject(name, reason, *, patch=None, text=mapping, data=binary, sparse=ihex):
        candidate = raw
        if patch is not None:
            at, value = patch
            candidate = bytearray(raw)
            struct.pack_into("<I", candidate, at, value)
            need(candidate != raw, "ineffective test "+name)
        try:
            image.audit(kind, rx, candidate, text, data, sparse)
        except ValueError as err:
            need(reason in str(err), f"{name} failed for wrong reason: {err}")
            faults[name] = str(err)
        else:
            raise ValueError("accepted invalid image: "+name)

    vector = sections[".isr_vector"]["offset"]
    reject("initial_msp", "invalid vector", patch=(vector, image.TOP+4))
    reject("entry_not_thumb", "invalid vector", patch=(24, record["entry"] & ~1))
    reject("uart_irq_alias", "missing IRQ", patch=(vector+55*4, record["entry"]))
    reject("bad_constructor", "function pointer", patch=(sections[".init_array"]["offset"], FLASH))
    reject("executable_data", "section address or attributes", patch=(sections[".data"]["header"]+8, 7))
    reject("section_overlap", "section VMA overlap", patch=(sections[".fini_array"]["header"]+12,
                                                            sections[".init_array"]["base"]))
    reject("unbacked_data", "PT_LOAD attributes", patch=(52+32*(2 if kind == "auto" else 1)+16, 0))
    data_ph = 52+32*(2 if kind == "auto" else 1)
    reject("flash_over_by_one", "Flash PT_LOAD outside xE", patch=(data_ph+12, LIMIT-info["data_bytes"]+1))
    reject("physical_load_overlap", "LMA overlap", patch=(data_ph+12, info["data_lma"]-1))
    reject("file_extent_alias", "file overlap", patch=(data_ph+4, vector))
    last_ph = 52+32*(len(record["programs"])-1)
    reject("last_segment_short", "PT_LOAD attributes", patch=(last_ph+20, record["programs"][-1]["memory_bytes"]-1))
    _, fields, _ = image.table(raw, set(record["symbols"]))
    for sym in ("_sidata", "_sdata", "_edata", "_sbss", "_ebss", "_estack"):
        row = fields[sym]
        reject("elf"+sym, "startup symbol values", patch=(row["offset"], row["value"]+4))
    if kind in image.LINKED:
        reject("tx_inside_rx", "section VMA overlap", patch=(sections[".dma_tx"]["header"]+12, image.DMA+32))
        reject("map_inside_axi", "section VMA overlap", patch=(sections[".valid"]["header"]+12, image.AXI))
    if kind == "auto":
        reject("stack_over_by_one", "section size", patch=(sections[".stack"]["header"]+20, 16385))
    else:
        reject("constant_outside_flash", "section address", patch=(sections[".rodata"]["header"]+12, LIMIT))
        reject("sparse_data_missing", "HEX coverage", sparse={k: v for k, v in ihex.items() if k != info["data_lma"]})
        reject("sparse_extra", "HEX coverage", sparse={**ihex, info["flash_end"]: 255})
        reject("flat_truncated", "BIN extent", data=binary[:-1])
        if kind == "ram":
            reject("gap_treated_as_hex_zero", "HEX coverage", sparse={**ihex, FLASH+716: 0})
            reject("gap_treated_as_bin_ff", "BIN vs PT_LOAD", data=binary[:716]+b"\xff"*4+binary[720:])

    def shifted(pattern):
        text, count = re.subn(pattern, r"\g<1>0x08000000", mapping, flags=re.M)
        need(count == 1 and text != mapping, "map test marker")
        return text

    reject("extra_ram_allocation", "unknown map allocation", text=mapping+"\n.alias 0x30004000 0x1\n")
    reject("duplicate_map", "map section .text", text=mapping+"\n.text 0x08000000 0x1\n")
    reject("duplicate_symbol", "map symbol _sbss", text=mapping+"\n 0x20018000  _sbss = .\n")
    reject("zero_boundary", "map symbol _sbss", text=shifted(r"^(\s+)0x\w+(?=\s+_sbss = )"))
    reject("wrong_load_map", "map .data load", text=shifted(r"^(\.data\s+\S+\s+\S+\s+load address )0x\w+"))
    reject("memory_size", "map memory configuration", text=shifted(r"^(FLASH\s+\S+\s+)0x\w+"))
    for key in (".init_array", ".fini_array") if kind == "auto" else (".init_array", ".fini_array", ".ARM", ".rodata"):
        reject("wrong_map"+key, "map section "+key, text=shifted(r"^("+re.escape(key)+r"\s+)0x\w+"))
    return faults


def original(build, profile, rx, project):
    base = build/"SiANT_H723ZE"
    elf, mapping = base.with_suffix(".elf"), base.with_suffix(".map")
    raw, text = elf.read_bytes(), mapping.read_text()
    payload = base.with_suffix(".bin").read_bytes()
    entry = verify.unpack_elf(raw)[0]
    hexmap = verify.read_hex(base.with_suffix(".hex"), FLASH, LIMIT, entry)
    row = image.audit(profile, rx, raw, text, payload, hexmap)
    need(row["elf_sha256"] == project["sha256"][elf.name] and
         row["exports"]["bin_bytes"] == project["flash_bytes"], "image disagrees with suite")
    if profile in ("commands", "ram"):
        need(row["bounds"]["dtcm_free"] == project["dtcm_free"], "different stack allowance")
    row.update(rebuilt=project["sha256"], rejected=negative(row, raw, text, payload, hexmap))
    return row


def relink_limits(work, rx, prior, temp, audit, elf):
    """Reuse exact auto19 objects for GNU ld edge cases, without patching the historical fixture."""
    xe = chain.layout.xe
    args = list(xe.inputs(work, rx, prior))
    old, = [p for p in args if isinstance(p, Path) and p.name == "main.c.obj"]
    main, service = temp/"modified.o", temp/"auto.o"
    insertion = audit["insertion"]
    need(digest(main.read_bytes()) == insertion["modified_object_sha256"] and
         digest(service.read_bytes()) == insertion["service_object_sha256"], "unexpected test objects")
    args[args.index(old)] = main
    args.insert(args.index(work/chain.port.LIBRARY), service)
    same = temp/"relinked.elf"
    chain.port.run(temp, *args, "-T", xe.SCRIPT, "-o", same)
    need(same.read_bytes() == elf.read_bytes(), "different relink with test service")
    linker = xe.SCRIPT.read_text()
    anchor = "    /DISCARD/"
    need(linker.count(anchor) == 1 and linker.count("    .data : {") == 1, "linker script markers")
    failed = {}
    for key, region in audit["regions"].items():
        add = region["free"]+1
        section = f"    .spill : {{ . += {add-1}; BYTE(1) }} > {key}\n"
        script = temp/f"one-{key}.ld"
        binary = temp/f"one-{key}.elf"
        script.write_text(linker.replace(anchor, section+anchor))
        message = f"region `{key}' overflowed by 1 byte"
        attempt = subprocess.run([*args, "-T", script, "-o", binary], cwd=temp, timeout=30,
                                 env=dict(PATH=os.environ["PATH"], TMPDIR=str(temp), LC_ALL="C"),
                                 capture_output=True, text=True)
        need(attempt.returncode and not binary.exists() and any(line.endswith(message)
             for line in attempt.stderr.splitlines()), "not a one-byte linker failure at "+key)
        failed[key] = dict(added=add, reason=message)
    return failed


def automatic(args, work, source, peer):
    rx = source["rx"]
    old, prior = chain.reopen(work, rx, source, args.suite, peer)
    with TemporaryDirectory(dir=work) as folder:
        temp = Path(folder)
        metadata, audit, elf = chain.layout.build(work, rx, old, prior, temp)
        raw, text = elf.read_bytes(), (temp/"auto.map").read_text()
        need(digest(raw) == metadata["sha256"] == chain.auto.IMAGES[rx], "different service ELF")
        row = image.audit("auto", rx, raw, text)
        flash = audit["flash"]
        need(row["bounds"]["flash_end"] == flash["end"] and row["bounds"]["usable_tail"] == flash["usable_tail"]
             and row["bounds"]["dtcm_free"] == audit["regions"]["SYS"]["free"] and
             row["vector_sha256"] == audit["vectors_sha256"], "different original layout")
        row.update(rejected=negative(row, raw, text), link_rejections=relink_limits(work, rx, prior, temp, audit, elf),
                   insertion=audit["insertion"], original_register_model_executed=False)
        need(not any(p.suffix in (".bin", ".hex") for p in temp.iterdir()), "unexpected service export")
        return row


def collect(args, work):
    # Only rebuild the signature-checked Linux lab sources. Do not execute
    # archived ELFs or use a script supplied with a report.
    env, peer = chain.environment(args, work)
    import board_suite as archive
    raw = archive.load(args.suite, "acceptance.json")
    need(digest(raw) == env["linux"]["acceptance_sha256"], "changed Linux archive")
    doc = parse_json(raw, "lab", "acceptance.json")
    boot_hashes = {kind: digest(archive.load(args.suite/kind, filename)) for kind, filename in
                   (("commands", "runtime_boot.json"), ("ram", "runtime_boot.json"), ("ospi", "resource-boot.json"))}
    expected = dict(schema_version=1, kind="siant-h723-linux-lab", part="STM32H723ZET6", cube=archive.lab.VERSION,
                    firmware=archive.lab.PACKAGE, hardware_verified=False, deployable=False, flashed=False,
                    mmio="synthetic", physical_protocol=None, measured_bandwidth=None, measured_power=None,
                    external_access=False, wheel_sha256=chain.hand.DIGEST, matched_formats=["elf", "bin", "hex", "map"],
                    boot_sha256=boot_hashes, projects=doc["projects"])
    need(encode(expected).encode() == raw and len(doc["projects"]) == 8, "different archive schema or scope")
    rows = {}
    for source in env["linux"]["projects"]:
        rx = source["rx"]
        # chain.environment has already authenticated and compared both OSPI projects.
        ospi, base = f"ospi/ospi-rx{rx}", f"boards/hal-tick-rx{rx}"
        need(source["rebuilt"] == doc["projects"][ospi]["sha256"], "unexpected OSPI inputs")
        rows[ospi] = original(work/ospi/"build", "ospi", rx, doc["projects"][ospi])
        primary = archive.primary(args.st_root, args.suite/base, rx, work/base)
        need(encode(primary) == encode(doc["projects"][base]), "different HAL source")
        rows[base] = original(work/base/"build", "boards", rx, primary)
        for kind, stem in (("commands", "hal-command"), ("ram", "hal-ram")):
            key = f"{kind}/{stem}-rx{rx}"
            archive.bridge.build(args.st_root, args.suite/base, work/key, rx, ram_selftest=kind == "ram")
            project = archive.derivative(args.suite/key, work/key, rx, kind == "ram")
            need(encode(project) == encode(doc["projects"][key]), "different "+key)
            rows[key] = original(work/key/"arm-build", kind, rx, project)
        rows[f"auto-rx{rx}"] = automatic(args, work, source, peer)
    need(len(rows) == 10 and raw == archive.load(args.suite, "acceptance.json"), "missing images or changed inputs")
    n = sum(len(row["sections"]) for row in rows.values())
    need(n == 116, "section coverage")
    readers = [Path(__file__), Path(image.__file__), Path(verify.__file__), Path(chain.__file__),
               Path(chain.layout.__file__), chain.layout.xe.SCRIPT, Path(chain.layout.xe.__file__),
               Path(archive.__file__), Path(archive.bridge.__file__)]
    inputs = {p.resolve().relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in readers}
    common = dict(SCOPE, ok=True, images=len(rows), allocated_sections=n, acceptance_sha256=digest(raw),
                  faults_rejected=sum(len(row["rejected"]) for row in rows.values()),
                  linker_one_byte_rejections=sum(len(row.get("link_rejections", {})) for row in rows.values()))
    report = encode(dict(common, inputs=inputs, rows=rows, **env)).encode()
    summary = dict(common, evidence_sha256=digest(report),
                   bounds={k: dict(v["bounds"], elf_sha256=v["elf_sha256"]) for k, v in rows.items()})
    return {"evidence.json": report, "summary.json": encode(summary).encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--st-root", required=True, type=Path)
    parser.add_argument("--suite", required=True, type=Path, help="existing Linux v3 lab, read only")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="new report directory")
    mode.add_argument("--verify", type=Path, help="rebuild and require both reports to match")
    args = parser.parse_args()
    args.st_root = args.st_root.resolve(strict=True)
    args.suite = chain.hand.direct_folder(args.suite)
    if args.output:
        args.output = chain.hand.direct_folder(args.output)
        need(not args.output.exists() and not any(args.output.is_relative_to(p)
             for p in (args.suite, args.st_root)), "choose a new directory outside inputs")
    if args.verify:
        args.verify = chain.hand.direct_folder(args.verify)
        need({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json"}, "wrong report files")
    with TemporaryDirectory(prefix="h723-layout-") as folder:
        files = collect(args, Path(folder))
    if args.verify:
        for name, payload in files.items():
            need(read_file(args.verify/name, 2 << 20) == payload, "rebuild differs at "+name)
    if args.output:
        with publish(args.output) as output:
            for name, payload in files.items():
                (output/name).write_bytes(payload)
    print(files["summary.json"].decode(), end="")


if __name__ == "__main__":
    try:
        main()
    except (Invalid, OSError, ValueError, TypeError, KeyError, struct.error, subprocess.SubprocessError) as exc:
        sys.exit("image audit: "+str(exc))
