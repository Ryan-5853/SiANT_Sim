"""Independent checks for the captured, single-stepped AN500 interrupt trials."""
import re
import struct

STK = 0x2001c000
FILL = 0xa55a39c7
THREAD, HANDLER, EXTENDED = 0xfffffff9, 0xfffffff1, 0xffffffe9
EVENTS = ("tick", "rx", "tx", "tc", "pair", "rx_error", "tx_error")
CASES = (*EVENTS, "misalign", "eager", "lazy", "masked", "threshold", "nested", "exact", "spill",
         "direct39", "disabled", "nested_fp", "bad_vector", "bad_stack")
MAP = (0, 1, 2, 3, 4, 5, 6, 2, 2, 2, 4, 4, 4, 2, 2, 3, 1, 4, 1, 0)
DEPTH = (32, 72, 72, 56, 72, 64, 64, 76, 144, 144, 0, 72, 104, 72, 72, 0, 0, 176)
REGS = [i*0x1001 for i in range(1, 13)]+[0xe00f]  # r4 is the fixed result pointer
FP = [0x41100000, *range(1, 15), 0x3f000000]


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def changes(event):
    before, after = [struct.unpack("<1362I", bytes.fromhex("".join(event[key]))) for key in ("before", "after")]
    return {i: new for i, (old, new) in enumerate(zip(before, after)) if old != new}


def decode(log, rx, mode):
    """Reject missing records, duplicate fields, unexpected QEMU messages and extra cases."""
    head, *blocks = log.split("@S")
    numbers = [mode] if mode else list(range(18))
    header = [0x411fc272, 0xfa050300, 0x200, 0xc0000000, 0x80001000 | (1 << (11+rx)), 0,
              0xf0, 0x50, 0x50, 0, 0x50, 0]
    expected = ("qemu-system-arm: warning: nic lan9118.0 has no peer\n"
                "Taking exception 16 [Semihosting call]\n...handling as semihosting call 0x4\n")
    ensure(head == expected+"@H"+"".join(f"{x:08x}" for x in header)+"\n"+expected.split("\n", 1)[1]
           and len(blocks) == len(numbers), "wrong QEMU core, priorities, trace or case count")
    records = {}
    for i, block in zip(numbers, blocks):
        lines = block.splitlines()
        ensure(lines[0] == f"{i:08x}", "unexpected sequence")
        tags, vector, exits, fetch, transitions = {}, [], [], [], []
        for line in lines[1:]:
            if line.startswith("@"):
                ensure(re.fullmatch("@[VPRACNMF]([a-f0-9]{8})*", line) and line[1] not in tags,
                       "malformed or repeated field")
                tags[line[1]] = [int(line[j:j+8], 16) for j in range(2, len(line), 8)]
            elif line.startswith("Trace"):
                m = re.fullmatch(r"Trace 0: 0x[0-9a-f]+ \[([0-9a-f]+)/([0-9a-f]+)/[0-9a-f]+/[0-9a-f]+\] *", line)
                ensure(m and int(m[2], 16) in range(0x400, 0xa5e0, 2), "unexpected trace or address")
                ensure(bool(int(m[1], 16) & 0x800000) == (i != 18), "wrong Thumb state")
                fetch.append(int(m[2], 16))
            elif line.startswith("...taking pending nonsecure exception "):
                v = int(line.split()[-1])
                vector.append(v)
                transitions.append(["entry", v, len(fetch)])
            elif line.startswith("Exception return:"):
                m = re.fullmatch(r"Exception return: magic PC ([0-9a-f]{8}) previous exception (\d+)", line)
                ensure(m, "unknown return")
                exits.append([int(m[1], 16), int(m[2])])
                transitions.append(["leave", int(m[2]), len(fetch)])
            elif line in ("...tailchaining to pending exception", "...successful exception return",
                          "Taking exception 18 [v7M INVSTATE UsageFault]"):
                transitions.append([{"...tailchaining to pending exception": "tail",
                                     "...successful exception return": "return"}.get(line, "INVSTATE"), len(fetch)])
            elif line not in ("Taking exception 16 [Semihosting call]", "...handling as semihosting call 0x4",
                               "...handling as semihosting call 0x20", "Taking exception 5 [IRQ]",
                               "Taking exception 8 [QEMU v7M exception exit]"):
                raise ValueError("unexpected QEMU message "+line[:160])
        ensure("".join(tags) == ("VPF" if mode else "VPRACNM" if i in (12, 17) else "VPRACM"),
               "wrong QEMU case fields")
        records[CASES[i]] = dict(fields=tags, vectors=vector, returns=exits, fetch=fetch, transitions=transitions)
    return dict(header=header, records=records)


def stacked(case, state, names, sp, mask):
    """Hardware frames and restored state, independent of the handler's own PUSHes."""
    fields = state["fields"]
    floating, nested = case in (8, 9, 17), case in (12, 17)
    low = fields["R"][6]
    active = case not in (10, 15, 16)
    ensure(fields["A"] == REGS+[0x60000000, 0, 4*int(floating), sp]+(FP if floating else []),
           "restored registers or SP")
    lr = EXTENDED if floating else THREAD
    if not active:
        ensure(low == sp and not fields["M"], "unrequested stacking")
        return 0
    frame = REGS[:4]+REGS[-2:]+[names["thread_resume"], 0x61000200 if case == 7 else 0x61000000]
    if case == 7:
        frame += [FILL]
    if floating:
        frame += [FILL]*18 if case == 9 else FP+[0, FILL]
    if nested:
        ensure(fields["N"] == [15, sp-4*len(frame), lr]*2, "wrong interruption of SysTick")
        frame = [names["nesting"]+12, 0xe000e200, mask, lr, 0xc00c, lr, names["handler_resume"], 0x6100000f]+frame
    ensure(len(fields["M"])*4 == sp-low == DEPTH[case] and fields["M"][-len(frame):] == frame,
           "stacked xPSR, SP, FP or return PC")
    ensure((low < STK) == (case == 14) and (low == STK) == (case == 13), "missed stack limit")
    return len(frame)*4


def pending(case, rx, state, sp):
    fields = state["fields"]
    vrx = rx+27
    dma = (1 << (11+rx)) | 0x1000
    enabled = 0x80001000 if case == 16 else dma | 0x80000000
    group = MAP[case]
    tick = group in (0, 4)
    mask, first = 0, 15 if tick else 0
    if group in (1, 5):
        mask, first = (1 << (11+rx)), 0 if case == 16 else vrx
    elif group in (2, 6):
        mask, first = 0x1000, 28
    elif case == 3:
        mask, first = 0x80000000, 47
    elif case in (4, 10, 11):
        mask, first = dma, min(vrx, 28)
    status = 0x800 | (0x400000 if mask else 0) | (0x4000000 if tick else 0) | (first << 12)
    level = {10: 0x50, 11: 0x60}.get(case, 0)
    ensure(fields["P"] == [mask, 0, status, level, enabled, 1, 0], "wrong pending or enabled set")
    if case in (18, 19):
        return
    retained = case in (10, 16)
    end = status if retained else 0x400f800 if case == 11 else 0x800
    ensure(fields["R"] == [mask if retained else 0, 0, end, 0, 0, sp, sp-DEPTH[case],
                           0xc0000418 if case == 9 else 0x80000000, 0, 0], "wrong IRQ result")


def verify(i, rx, events, names, rec):
    ev = events[EVENTS[MAP[i]]]
    sp = ev["sp"]
    fetch = rec["fetch"]
    transitions = rec["transitions"]
    table = [0x20040000]+[events[e]["code"][0][0]-0x8000000+1 for e in ("tick", "rx", "tx", "tc", "tc")]
    if i in (12, 17, 19):
        table[1] = names["poison" if i == 19 else "nest"] | 1
    if i == 18:
        table[2] &= ~1
    ensure(rec["fields"]["V"] == table, "changed VTOR or dynamic vector")
    if i in (18, 19):
        pending(i, rx, rec, sp)
        even = i == 18
        v = rx+27 if even else 15
        fault = [6, HANDLER if even else THREAD, sp-(64 if even else 32), 0x20000, 0, 6 if even else 0x806]
        ensure(rec["fields"]["F"] == fault and rec["vectors"] == [v, 6] and
               rec["returns"] == ([] if even else [[THREAD, 15]]) and
               fetch == ([ev["code"][0][0]-0x8000000] if even else []) and
               transitions == [["entry", v, 0]]+([] if even else [["leave", 15, 0], ["return", 0]])+
               [["INVSTATE", int(even)], ["entry", 6, int(even)]], "unexpected fault evidence")
        return dict(usage_fault="INVSTATE", observer="guest_trap")
    if i == 7:
        sp -= 4
    if i in (13, 14):
        sp = STK+(72 if i == 13 else 64)
    pending(i, rx, rec, sp)
    extra = stacked(i, rec, names, sp, 0x1000 | (1 << (11+rx)))
    paired, nested = MAP[i] == 4, i in (12, 17)
    order = sorted([27+rx, 28])
    if i in (10, 15, 16):
        handlers = []
    elif paired:
        handlers = order+([] if i == 11 else [15])
    else:
        handlers = [47] if i == 3 else ev["order"]
    entries = [15]+order if nested else handlers
    ret = EXTENDED if i in (8, 9, 17) else THREAD
    exits = [[HANDLER if nested and v != 15 else ret, v] for v in handlers]
    ensure(rec["vectors"] == entries and rec["returns"] == exits, "exception sequence or EXC_RETURN")
    trace = []
    if nested:
        trace.append(["entry", 15, 0])
    pcs = []
    if handlers:
        # QEMU logs the skipped halfword in an ITE. Unicorn omits it.
        stream = [pc-0x8000000 for pc, _ in ev["code"]]
        if i == 11:
            tick = [pc-0x8000000 for pc, _ in events["tick"]["code"]]
            ensure(stream[-len(tick):] == tick, "wrong SysTick suffix")
            stream = stream[:-len(tick)]
        for pc in stream:
            pcs.append(pc)
            if pc == 0x1ea6:
                pcs.append(0x1ea8)
    ensure(fetch == pcs, "unexpected executed instruction or selection")
    start = {v: events[e]["code"][0][0]-0x8000000 for v, e in
             ((15, "tick"), (rx+27, "rx"), (28, "tx"), (47, "tc"))}
    for pos, v in enumerate(handlers):
        if not nested or v != 15:
            trace.append(["entry", v, pcs.index(start[v])])
        boundary = len(pcs) if pos+1 == len(handlers) else pcs.index(start[handlers[pos+1]])
        trace += [["leave", v, boundary],
                  ["tail" if pos+1 < len(handlers) and not (nested and pos == 1) else "return", boundary]]
    ensure(trace == transitions, "unverified exception transition")
    delta = changes(ev) if handlers else {}
    if i == 11:
        base = struct.unpack_from("<I", bytes.fromhex(ev["before"][0]), 4*191)[0]
        ensure(changes(events["tick"]) == {191: 1} and delta.pop(191) == base+1, "unexpected partial tick")
    ensure(rec["fields"]["C"] == [n for item in delta.items() for n in item], "RAM/DMA/USART delta")
    if i in (5, 6):
        ensure(delta.get(1278) == 0x410, "ISR did not latch HAL error")
    return dict(total=DEPTH[i], exception_frames=extra, handler=DEPTH[i]-extra,
                lowest_store=sp-DEPTH[i] if handlers else None, below_stack=max(0, STK-sp+DEPTH[i]))
