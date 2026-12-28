"""Build a sparse map from the *observed* RX0/RX2 handlers, never from arbitrary files."""
from hashlib import sha256
import json
import re
import struct
from zlib import crc32

from irq19_audit import EVENTS, ensure

FLASH, RAM = 0x08000000, 0x20018000
DMA, UART, SHADOW = 0x40020000, 0x40004800, 0x1ff00000
# These are the only allowed literal fixups, all in HAL_DMA_IRQHandler.
FIXUPS = {0x08001af0: DMA+16, 0x08001af4: DMA+40, 0x08001d28: DMA+40, 0x08001f80: DMA+40}
PIN = {0: "a529a4ee2f645d30e05ee661c79a29f90b57d93b4a1179430759809b42e0d4f5",
       2: "45d0c102cc001d0533cbc373a22208b24a5de75dea55fb4f825aeaeee770f185"}
BUS = {0: "839f004473897d3cadffef97b2d25db606b970f6922b8e5d1849cb4bae0939e3", 2: "138bdacc48549ec4fc6348614db847f73735b579e2f56c9491f00cdb4eb8703f"}


def digest(raw):
    return sha256(raw).hexdigest()


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def check_capture(raw, rx, image, record):
    ensure(digest(raw) == image["sha256"] and image["symbols"]["_sdata"] == RAM
           and image["symbols"]["_ebss"] == RAM+0x1408, "wrong ELF or RAM layout")
    table = image["sections"][".isr_vector"]
    ensure(table["bytes"] == 716 and table["base"] == FLASH, "wrong original vector section")
    vectors = struct.unpack_from("<179I", raw, table["offset"])
    ids = [15, 27+rx, 28, 55]
    ensure(record["vectors"] == [vectors[k] for k in ids] == [image["vectors"][str(k)] for k in ids]
           and record["flags"] == [0, 0, 0] and record["group"] == 3 and record["priorities"] == [240, 80, 80, 80]
           and record["enabled"] == sorted([11+rx, 12, 39])
           and record["irq"] == {"15": 1, str(27+rx): 1, "28": 40, "55": 40}, "different H723 IRQ configuration")
    ensure(record["request"] == "5341000101000100000000000000000003"+"00"*31+"b47753b9" and
           record["reply"] == "534100018100010000000000000000000000ffff010000000000000000000000000000000000000000000400008001005065147e",
           "different REPORT")
    for key in ("request", "reply"):
        message = bytes.fromhex(record[key])
        ensure(crc32(message[:-4]) == int.from_bytes(message[-4:], "little"), "bad CRC")
    ensure([r["vector"] for r in record["direct_only"]] == [3, 6, 29-rx], "missing direct fault cases")
    for r in record["direct_only"]:
        at = vectors[r["vector"]]
        ensure(r["pc"] == at and r["trace"] == [at-1]*8 and not r["writes"] and
               r["prior"] == r["diagnostic"] == [0x5349414e, 0, 3, 0, 0, 0, 0], "different fault handler")
    events = record["events"]
    ensure(set(events) == set(record["bus"]) == set(EVENTS), "different interrupts")
    dma = sorted([27+rx, 28])
    for i, key in enumerate(EVENTS):
        e = events[key]
        order = ([15], [27+rx], [28], [55], dma+[15], [27+rx], [28])[i]
        ensure(e["order"] == order and e["code"][0][0]+1 == vectors[order[0]] and
               e["sp"]-e["handler_low"] == (0, 40, 40, 24, 40, 32, 32)[i], "wrong handler or direct stack")
        for part in ("before", "after"):
            ensure([len(bytes.fromhex(x)) for x in e[part]] == [0x1408, 0x100, 0x40], "changed snapshot size")
    ensure(fingerprint(events) == PIN[rx] and fingerprint(record["bus"]) == BUS[rx],
           "unexpected instruction, access, or state in original trace")


def relocate_words(name, rx, e):
    """Only relocate nine defined fields in the test's three HAL handles."""
    raw = bytearray.fromhex("".join(e["before"]))
    pointers = {0xb0: DMA+16+24*rx, 0xec: 0x08004fe9, 0xfc: 0x08004bc1, 0x108: DMA,
                0x128: DMA+40, 0x164: 0x08004b6d, 0x174: 0x08004bc1, 0x180: DMA, 0x268: UART}
    if name in ("tick", "rx_error"):
        pointers[0x164] = pointers[0x174] = 0  # before the first TX
    rules = []
    for off, expect in pointers.items():
        old, = struct.unpack_from("<I", raw, off)
        ensure(old == expect, "unexpected handle or DMA callback")
        if old:
            new = old - (SHADOW if old >= UART else FLASH)
            struct.pack_into("<I", raw, off, new)
            rules.append([RAM+off, old, new])
    return raw, rules


def copy_code(rx, section, disasm, text, events):
    """No opcodes are rewritten. Fill every unselected halfword with UDF."""
    ensure(section["base"] == FLASH+1024 and section["bytes"] == len(text) == 41440, "bad source extent")
    rows = {int(l.split(":")[0], 16): l.split(":", 1)[1].strip()
            for l in disasm.splitlines() if re.match(r"^\s*[a-f0-9]+:\s+", l)}
    ops = {pc: size for ev in events.values() for pc, size in ev["code"]}
    ensure(len(ops) == {0: 301, 2: 313}[rx] and 0x08001ea8 not in ops, "different instruction coverage")
    # The false MI half of ITE MI is *fetched* in QEMU's single-step trace,
    # but is absent from Unicorn's executed-instruction hook.
    ops[0x08001ea8] = 2
    ensure(re.match(r"bf4c\s+ite\s+mi", rows[0x08001ea6]) and
           re.match(r"2303\s+movmi\s+r3, #3", rows[0x08001ea8]) and
           re.match(r"2301\s+movpl\s+r3, #1", rows[0x08001eaa]), "changed ITE")
    literals = {}
    for event in events.values():
        for pc, at, n in event["read"]:
            ensure(n == 4 and at % 4 == 0 and pc in ops and "[pc," in rows[pc] and
                   f"({at:x} " in rows[pc] and ".word" in rows[at], "non-literal flash access")
            literals[at] = 4
    ensure(len(literals) == 17 and FIXUPS.keys() <= literals.keys() and ops.keys().isdisjoint(literals),
           "unexpected literal pool")
    sparse = bytearray(b"\x00\xde"*(len(text)//2))
    end = 0
    mapped = []
    for pc, n in sorted({**ops, **literals}.items()):
        at = pc-section["base"]
        ensure(at >= end and n in (2, 4) and not at % 2 and at+n <= len(text), "overlap or outside code")
        original = text[at:at+n]
        words = rows[pc].split("\t")[0].split()
        ensure(original == b"".join(int(w, 16).to_bytes(len(w)//2, "little") for w in words),
               "instruction or literal differs from disassembly")
        if pc in literals:
            value, = struct.unpack("<I", original)
            ensure((pc in FIXUPS and value == FIXUPS[pc]) or
                   (pc not in FIXUPS and (RAM <= value < RAM+0x1408 or value == 0xeffffffe)),
                   "unapproved literal")
            if pc in FIXUPS:
                mapped.append([pc, value, value-SHADOW])
                original = struct.pack("<I", value-SHADOW)
        sparse[at:at+n] = original
        end = at+n
    return sparse, dict(words=mapped, instructions=len(ops), ite_skip=0x08001ea8, literal_addresses=sorted(literals),
                        sparse_sha256=digest(sparse), pc_subtract=FLASH, original_text_sha256=digest(text))


def prepare(rx, raw, image, record, asm, symbols):
    check_capture(raw, rx, image, record)
    required = dict(UART_DMAReceiveCplt=0x08004fe8, UART_DMATransmitCplt=0x08004b6c,
                    UART_DMAError=0x08004bc0, hdma_usart3_tx=RAM+0x128, hdma_usart3_rx=RAM+0xb0, huart3=RAM+0x268)
    ensure(all(symbols[k] == v for k, v in required.items()), "unexpected callback or handle symbols")
    events = record["events"]
    bank = image["sections"][".text"]
    code, proof = copy_code(rx, bank, asm, raw[bank["offset"]:bank["offset"]+bank["bytes"]], events)
    states = bytearray()
    proof["handles"] = {}
    for key in EVENTS:
        block, rules = relocate_words(key, rx, events[key])
        states += block
        proof["handles"][key] = rules
    proof.update(samples_sha256=digest(states), events_sha256=PIN[rx], bus_sha256=BUS[rx], symbols=required,
                 dma=[DMA, DMA-SHADOW, 256], uart=[UART, UART-SHADOW, 64], ram=[RAM, RAM, 0x1408])
    names = ["TICK", "V_RX", "V_TX", "V_TC"]
    config = "\n".join(f"#define {key} {v-FLASH}u" for key, v in zip(names, record["vectors"]))
    sps = ",".join(str(events[k]["sp"]) for k in EVENTS)
    config += f"\n#define RX {rx+27}\n#define START_SP {sps}\n"
    return bytes(code), bytes(states), config.encode(), proof
