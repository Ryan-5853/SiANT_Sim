"""One generated source insertion, in an isolated temporary copy. No ROM conversion."""
import json
from pathlib import Path
import struct

import limit19_layout as xe
from limit19_layout import port, require, digest

HERE = Path(__file__).resolve().parent
SERVICE = HERE/"auto19_service.c"
ANCHOR = (b"  MX_USART3_UART_Init();\r\n  /* USER CODE BEGIN 2 */\r\n")
END = b"\r\n  /* USER CODE END 2 */\r\n"
CALL = b"  extern void fixture_start(void);\r\n  fixture_start();\r\n"


def location(original):
    require(original.count(ANCHOR+END) == original.count(b"/* USER CODE BEGIN 2 */")
            == original.count(b"/* USER CODE END 2 */") == 1 and b"fixture_start" not in original,
            "expected one untouched post-USART USER CODE block")
    return original.index(ANCHOR)+len(ANCHOR)


def difference(original, changed):
    at = location(original)
    require(changed[:at] == original[:at] and changed[at:at+len(CALL)] == CALL and
            changed[at+len(CALL):] == original[at:] and changed.count(CALL) == 1,
            "changes outside the one permitted insertion")
    return dict(offset=at, bytes=len(CALL), line=original[:at].count(b"\n")+1,
                prefix_sha256=digest(original[:at]), suffix_sha256=digest(original[at:]),
                source_sha256=digest(original), modified_sha256=digest(changed), addition=CALL.decode("ascii"))


def test_change(original, changed):
    at = location(original)
    tests = {"duplicate": (original+ANCHOR+END, changed),
             "no_anchor": (original.replace(ANCHOR, b""), changed),
             "wrong_init": (original.replace(b"MX_USART3_UART_Init();", b"MX_DMA_Init();"), changed),
             "extra_call": (original, changed[:at]+CALL+changed[at:]),
             "before": (original, b"!"+changed[1:]),
             "after": (original, changed[:-1]+b"!")}
    for tag, pair in tests.items():
        try:
            difference(*pair)
        except ValueError:
            continue
        raise AssertionError("accepted " + tag)
    return sorted(tests)


def commands(work, rx, old, tmp):
    args = list(xe.inputs(work, rx, old))
    main, = (p for p in args if isinstance(p, Path) and p.name == "main.c.obj")
    vendor = work/f"ospi/ospi-rx{rx}/SiANT_H723ZE"
    source = vendor/"Src/main.c"
    include = ("Inc", "Drivers/STM32H7xx_HAL_Driver/Inc", "Drivers/STM32H7xx_HAL_Driver/Inc/Legacy",
               "Drivers/CMSIS/Device/ST/STM32H7xx/Include", "Drivers/CMSIS/Include")
    flags = ["arm-none-eabi-gcc", "-DSTM32H723xx", "-DUSE_HAL_DRIVER", "-DUSE_PWR_LDO_SUPPLY",
             *("-I"+str(vendor/p) for p in include), *port.ARCH, "-Wall", "-fdata-sections",
             "-ffunction-sections", "-fstack-usage", "-Os", "-g0", "-std=gnu11", "-c"]
    # Do not parse or run any archived build command. Reproduce the frozen
    # main object with the narrow flags above before permitting the insertion.
    first = tmp/"unmodified.o"
    port.run(tmp, *flags, source, "-o", first)
    require(first.read_bytes() == main.read_bytes(), "original main object not reproducible")
    modified = tmp/"main.c"
    raw = source.read_bytes()
    at = location(raw)
    modified.write_bytes(raw[:at]+CALL+raw[at:])
    record = difference(raw, modified.read_bytes())
    record["rejected_changes"] = test_change(raw, modified.read_bytes())
    second, service = tmp/"modified.o", tmp/"auto.o"
    port.run(tmp, *flags, modified, "-o", second)
    port.run(tmp, "arm-none-eabi-gcc", *port.FLAGS, "-DSIANT_TEST_AUTO19", "-c", SERVICE, "-o", service)
    require(source.read_bytes() == raw and modified.read_bytes() == raw[:at]+CALL+raw[at:]
            and first.read_bytes() == main.read_bytes() != second.read_bytes(), "source or object drift")
    record.update(original_object_sha256=digest(first.read_bytes()), modified_object_sha256=digest(second.read_bytes()),
                  service_object_sha256=digest(service.read_bytes()), service_source_sha256=digest(SERVICE.read_bytes()))
    args[args.index(main)] = second
    args.insert(args.index(work/port.LIBRARY), service)
    return args, record


def branch(raw, pos, pc):
    """Decode the destination of the actual Thumb-2 BL, including J1 and J2."""
    a, b = struct.unpack_from("<HH", raw, pos)
    if a & 0xf800 != 0xf000 or b & 0xd000 != 0xd000:
        return None
    sign = (a >> 10) & 1
    i1, i2 = (b >> 13 ^ sign ^ 1) & 1, (b >> 11 ^ sign ^ 1) & 1
    offset = (i1 << 23) | (i2 << 22) | ((a & 1023) << 12) | ((b & 2047) << 1)
    return pc + 4 + offset - (sign << 24)


def calls(image, raw, old_idle, nm):
    text, sym = image["sections"][".text"], image["symbols"]
    base = text["offset"] - text["base"]
    start, end = sym["Reset_Handler"] & ~1, sym["Default_Handler"] & ~1
    main = sym["main"] & ~1
    (reset_call,) = [pc for pc in range(start, end-2, 2) if branch(raw, base+pc, pc) == main]
    call = xe.shifted(old_idle)
    require(main < call < end and branch(raw, base+call-10, call-10) == sym["HAL_UARTEx_DisableFifoMode"] & ~1
            and raw[base+call-6:base+call] == bytes.fromhex("08 b1 72 b6 fe e7")
            and branch(raw, base+call, call) == sym["fixture_start"] & ~1
            and raw[base+call+4:base+call+6] == bytes.fromhex("fe e7"), "unexpected main success branch")
    # These are the actual BL sites. Check them against each LR recorded
    # during execution, including the negative bind in the same call chain.
    def targets(caller, callee):
        first, goal = sym[caller] & ~1, sym[callee] & ~1
        (_, kind, addr, size), = [row.split() for row in nm.splitlines() if row.split()[0] == caller]
        require(kind == "T" and int(addr, 16) == first, "wrong caller")
        last = first + int(size, 16)
        require(text["base"] <= first < last <= text["base"]+text["bytes"], "wrong call extent")
        return [pc for pc in range(first, last-2, 2) if branch(raw, base+pc, pc) == goal]
    wrap = "__wrap_fw_ospi_bind"
    first, second = targets("fixture_start", "hal_prepare")
    start, = targets("fixture_start", "hal_service")
    binder, = targets("hal_prepare", wrap)
    real, = targets(wrap, "fw_ospi_bind")
    require(first < second < start, "bad preparation order")
    return dict(reset_call=reset_call, main=main, gate_call=call, gate=sym["fixture_start"] & ~1,
                bl_sites=[call, first, binder, second, binder, real, start],
                idle=call+4, condition_and_call=raw[base+call-10:base+call+6].hex())


def build(work, rx, old_folder, prior, tmp):
    args, patch = commands(work, rx, prior, tmp)
    before = json.loads((old_folder/"port.json").read_bytes())
    require(digest((old_folder/"port.elf").read_bytes()) == prior["elf_sha256"] == before["sha256"],
            "changed reference ELF")
    # A relocation control with the same two experimental objects lets the
    # strict auditor verify even local assembly labels and all 179 vector words.
    control = tmp/"relocation-control.elf"
    port.run(tmp, *args, "-T", xe.reset.SCRIPT, "-o", control)
    control_bytes = control.read_bytes()
    anchor = xe.reset.layout(control_bytes, before["uart"])
    anchor.update(pads=before["pads"], uart=before["uart"])
    words = struct.unpack_from("<179I", control_bytes, anchor["loads"][0]["offset"])
    for row in port.run(tmp, "arm-none-eabi-nm", "-P", "-S", "--defined-only", control).splitlines():
        name, kind, addr, *_ = row.split()
        if name in ("CopyDataInit", "FillZerobss", "aximap", "dtcmmap", "consumed", "rx_turns", "tx_complete"):
            require(name not in anchor["symbols"], "ambiguous control symbol")
            anchor["symbols"][name] = int(addr, 16)
    elf, report = tmp/"auto.elf", tmp/"auto.map"
    port.run(tmp, *args, "-T", xe.SCRIPT, "-Wl,-Map="+str(report), "-o", elf)
    raw, text = elf.read_bytes(), report.read_text()
    image, audit = xe.inspect(raw, anchor, words)
    audit.update(linker=xe.audit_map(text, image), ram_symbols=xe.local_symbols(tmp, elf, image, anchor),
                 rejected=xe.reject_corruption(raw, anchor, words, text, image),
                 control_elf_sha256=digest(control_bytes), insertion=patch)
    nm = port.run(tmp, "arm-none-eabi-nm", "-P", "-S", "--defined-only", elf)
    sequence = calls(image, raw, prior["success"], nm)
    sym = image["symbols"]
    slot = sym["fixture_input"]
    require(sym["_sdata"] <= slot <= sym["_edata"]-20 and sym["_sbss"] <= sym["fixture_outcome"] <= sym["_ebss"]-4
            and not {sym["requested_node"], sym["bound_node"]}.intersection(range(slot, slot+20)),
            "test data overlaps existing identity")
    source = image["loads"][2]["offset"]+slot-sym["_sdata"]
    require(raw[source:source+20] == b"\xff"*20, "unsafe test default")
    image.update(success=sequence["idle"], sequence=sequence)
    return image, audit, elf
