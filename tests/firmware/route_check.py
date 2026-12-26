"""Independent H723ZE lab expectations for the CPU snapshots. No generated values are trusted."""
from copy import deepcopy

ROUTES = {"rx": (45, 0x40004824, 0x30004000, 2048),
          "tx": (46, 0x40004828, 0x30004800, 64)}
OCTAL = {"PD11": 9, "PD12": 9, "PE2": 9, "PD13": 9, "PE7": 10, "PE8": 10,
         "PE9": 10, "PE10": 10, "PF10": 9, "PG6": 10}
HAL_CASES = {"active", "awaiting_tc", "en", "tcie", "dmat", "gstate", "dma_state",
             "dma_lock", "instance", "null_tx"}


def enables(writes):
    """ISER and ICER are write-one-set and write-one-clear, not ordinary storage."""
    value = 0
    for item in writes:
        address, mask = item["address"], item["mask"]
        if address % 4 or (address & 0x7f) >= 32 or not 0xe000e100 <= address < 0xe000e1a0:
            raise ValueError("unexpected NVIC word address")
        bits = mask << ((address & 0x7f) * 8)
        if address & 0x80:
            value &= ~bits
        else:
            value |= bits
    return [n for n in range(256) if value & (1 << n)]


def check_image(row, layout):
    errors = []
    rx = row["rx"]
    kind = row["kind"]
    vendor = kind in ("boards", "ospi")
    native = kind.startswith("native")
    groups = ("boot",) if vendor else ("boot", "transmitting", "dma_complete", "uart_complete")
    streams = {"rx": rx, "tx": 1}
    irqs = {11+rx: f"DMA1_Stream{rx}_IRQHandler", 12: "DMA1_Stream1_IRQHandler",
            39: "USART3_IRQHandler"}
    pads = {"PD8": 7, "PD9": 7}
    if kind == "ospi":
        pads.update(OCTAL)

    def compare(field, value, expected):
        if type(value) is not type(expected) or value != expected:
            errors.append(dict(image=row["name"], field=field, actual=value, expected=expected))

    compare("cpu", row["cpu"], 10)
    compare("stages", sorted(row["states"]), sorted(groups))
    for vector in (11, 12, 13, 39):
        handler = irqs.get(vector, "Default_Handler")
        pc = row["handlers"][handler] | 1
        compare(f"IRQ{vector}.handler", row["vectors"][str(vector)], pc)
        if vector in irqs:
            compare(f"IRQ{vector}.non_default", pc != (row["handlers"]["Default_Handler"] | 1), True)
    selected = [row["vectors"][str(i)] for i in irqs]
    compare("IRQ.handler_alias", len(set(selected)), 3)

    for stage in groups:
        state = row["states"][stage]
        active = stage == "transmitting"
        irq, uart, dma = state["irq"], state["uart"], state["dma"]

        def match(field, value, expected):
            compare(stage + "." + field, value, expected)

        for field in ("primask", "basepri", "faultmask"):
            match("NVIC." + field, irq[field], 0)
        match("NVIC.VTOR", irq["vtor"], 0x08000000)
        match("NVIC.enables", enables(irq["writes"]), sorted(irqs))
        match("NVIC.preempt_bits", min(4, 7 - irq["grouping"]), 4)
        for vector in irqs:
            match(f"NVIC.IPR{vector}", irq["priority"][str(vector)], 0x50)
        clocks = state["rcc"]
        match("RCC.DMA1EN", clocks["AHB1ENR"] & 1, 1)
        match("RCC.USART3EN", clocks["APB1LENR"] >> 18 & 1, 1)
        if not vendor:
            match("RCC.SRAM2EN", clocks["AHB2ENR"] >> 30 & 1, 1)

        for pad, af in pads.items():
            letter, n = pad[1], int(pad[2:])
            port = state["gpio"][letter]
            match("RCC.GPIO" + letter + "EN", clocks["AHB4ENR"] >> (ord(letter)-65) & 1, 1)
            match(pad + ".MODER", port["MODER"] >> (2*n) & 3, 2)
            match(pad + ".OTYPER", port["OTYPER"] >> n & 1, 0)
            match(pad + ".OSPEEDR", port["OSPEEDR"] >> (2*n) & 3, 3 if pad in OCTAL else 2)
            match(pad + ".PUPDR", port["PUPDR"] >> (2*n) & 3, int(pad not in OCTAL))
            match(pad + ".AF", port["AFRH" if n >= 8 else "AFRL"] >> ((n % 8)*4) & 15, af)
        # Also reject an active alternate mapping for the same UART signal.
        for pad in ("PB10", "PB11", "PC10", "PC11"):
            port, n = state["gpio"][pad[1]], int(pad[2:])
            alias = (port["MODER"] >> (2*n) & 3) == 2 and (port["AFRH"] >> (4*(n-8)) & 15) == 7
            match(pad + ".uart_alias", alias, False)

        match("USART3.UE_RE_TE", uart["CR1"] & 13, 13)
        match("USART3.BRR", uart["BRR"], 40)
        match("USART3.PRESC", uart["PRESC"] & 15, 0)
        # Framing and routing must remain asynchronous 8N1, oversampling 16,
        # no CTS gating, inversion or pin swap, and no stray interrupt source.
        match("USART3.CR1_other", uart["CR1"] & ~(13 | 64), 0)
        match("USART3.CR2", uart["CR2"], 0)
        match("USART3.CR3_other", uart["CR3"] & ~(1 | 64 | 128), 0)
        match("USART3.DMAR", uart["CR3"] >> 6 & 1, int(not vendor))
        match("USART3.DMAT", uart["CR3"] >> 7 & 1, int(native or active))
        match("USART3.EIE", uart["CR3"] & 1, int(not vendor))
        match("USART3.TCIE", uart["CR1"] >> 6 & 1, int(stage == "dma_complete" and not native))
        for index in range(16):
            if index in streams.values():
                continue
            channel = dma[str(index)]
            match(f"DMAMUX1.C{index}.uart_alias", channel["MUX"] & 127 in (45, 46), False)
            match(f"DMA{1+index//8}.S{index%8}.EN", channel["CR"] & 1, 0)

        ranges = {}
        for side, index in streams.items():
            request, peripheral, memory, size = ROUTES[side]
            reading = side == "rx"
            enabled = not vendor and (reading or active)
            bound = not vendor and (native or reading or stage != "boot")
            ch = dma[str(index)]
            prefix = f"DMA1.S{index}."
            match(f"DMAMUX1.C{index}.DMAREQ_ID", ch["MUX"] & 127, request)
            match(f"DMAMUX1.C{index}.sync_or_event", ch["MUX"] & 0x10300, 0)
            cr = ch["CR"]
            for label, shift, mask, expected in (
                    ("EN", 0, 1, int(enabled)), ("DIR", 6, 3, int(not reading)),
                    ("CIRC", 8, 1, int(reading)), ("PINC", 9, 1, 0), ("MINC", 10, 1, 1),
                    ("PSIZE", 11, 3, 0), ("MSIZE", 13, 3, 0), ("PL", 16, 3, 0),
                    ("DBM", 18, 1, 0), ("TRBUFF", 20, 1, 1),
                    ("PBURST", 21, 3, 0), ("MBURST", 23, 3, 0), ("PFCTRL", 5, 1, 0)):
                match(prefix + label, cr >> shift & mask, expected)
            match(prefix + "DMDIS", ch["FCR"] >> 2 & 1, 0)
            if enabled:
                match(prefix + "HTIE", cr >> 3 & 1, int(not native))
                for label, bit in (("TCIE", 4), ("TEIE", 2), ("DMEIE", 1)):
                    match(prefix + label, cr >> bit & 1, 1)
            length = (2048 if stage == "boot" else 2048 - 52) if reading else 52
            match(prefix + "NDTR", ch["NDTR"], length if enabled else 0)
            match(prefix + "PAR", ch["PAR"], peripheral if bound else 0)
            match(prefix + "M0AR", ch["M0AR"], memory if bound else 0)
            if bound:
                first, end = ch["M0AR"], ch["M0AR"] + size
                match(prefix + "SRAM2", first >= 0x30004000 and end <= 0x30008000 and not first % 32, True)
                ranges[side] = (first, end)
        if len(ranges) == 2:
            (a, b), (c, d) = ranges["rx"], ranges["tx"]
            match("DMA1.buffer_alias", a < d and c < b, False)

    if kind in ("commands", "ram"):
        cases = row["injections"]
        compare("tx_modes", sorted(s["mode"] for s in cases), sorted(HAL_CASES))
        for sample in cases:
            mode = sample["mode"]
            prefix = "tx_busy." + mode + "."
            before = sample["before"]
            compare(prefix + "EN", before["stream"]["CR"] & 1, int(mode in ("active", "en")))
            compare(prefix + "NDTR", before["stream"]["NDTR"], 17 if mode in ("active", "en") else 0)
            compare(prefix + "TCIE", before["uart"]["CR1"] >> 6 & 1, int(mode in ("awaiting_tc", "tcie")))
            compare(prefix + "DMAT", before["uart"]["CR3"] >> 7 & 1, int(mode in ("active", "dmat")))
            handles = before["handles"]
            compare(prefix + "hdmatx_null", handles["hdmatx"] == 0, mode == "null_tx")
            compare(prefix + "Instance", handles["Instance"], 0x40020010 + 24*(rx if mode == "instance" else 1))
            uart_busy = mode in ("active", "awaiting_tc", "gstate")
            compare(prefix + "gState", handles["gState"], layout["uart_busy" if uart_busy else "uart_ready"])
            dma_busy = mode in ("active", "dma_state")
            compare(prefix + "State", handles["State"], layout["dma_busy" if dma_busy else "dma_ready"])
            locked = mode in ("active", "dma_lock")
            compare(prefix + "Lock", handles["Lock"], layout["locked" if locked else "unlocked"])
            compare(prefix + "writes", sample["write_count"], 0)
            compare(prefix + "marker", sample["before"]["source"], "39" * 64)
            compare(prefix + "retained", sample["before"] == sample["after"], True)
            compare(prefix + "diagnostic", sample["diagnostic"], [0x5349414e, 0, 3, 12, 3 if kind == "ram" else 1, 2, 0])
            compare(prefix + "masked", sample["masked"], 1)
            compare(prefix + "copy", sample["dtcm32"], "a5" * 32)
    return errors


def exercise_decoder(images, layout):
    """Mutate copies only. Require an error at the exact field for each change."""
    cases = []
    sources = {r["name"]: r for r in images}
    standard = sources["native-rx0"]

    def reject(row, field):
        if field not in {delta["field"] for delta in check_image(row, layout)}:
            raise AssertionError("missed resource corruption " + row["name"] + " " + field)
        cases.append(dict(image=row["name"], field=field))

    def flip(path, bit, field, *, stage="boot", source=standard):
        row = deepcopy(source)
        reg = row["states"][stage]
        *keys, key = path.split(".")
        for part in keys:
            reg = reg[part]
        reg[key] ^= 1 << bit
        reject(row, stage + "." + field)

    for field, bit in (("MODER", 16), ("OSPEEDR", 16), ("PUPDR", 16), ("OTYPER", 8), ("AFRH", 0)):
        flip("gpio.D." + field, bit, "PD8." + ("AF" if field == "AFRH" else field))
    flip("gpio.D.AFRH", 4, "PD9.AF")
    row = deepcopy(standard)
    pin = row["states"]["boot"]["gpio"]["B"]
    pin["MODER"] = (pin["MODER"] & ~(3 << 20)) | (2 << 20)
    pin["AFRH"] = (pin["AFRH"] & ~(15 << 8)) | (7 << 8)
    reject(row, "boot.PB10.uart_alias")
    for key, bit, name in (("AHB1ENR", 0, "DMA1"), ("AHB2ENR", 30, "SRAM2"),
                           ("AHB4ENR", 3, "GPIOD"), ("APB1LENR", 18, "USART3")):
        flip("rcc." + key, bit, "RCC." + name + "EN")
    for key, bit, name in (("CR1", 2, "UE_RE_TE"), ("CR1", 15, "CR1_other"), ("CR2", 15, "CR2"),
                           ("CR3", 9, "CR3_other"), ("CR3", 6, "DMAR"), ("CR3", 7, "DMAT"),
                           ("CR3", 0, "EIE"), ("BRR", 0, "BRR"), ("PRESC", 0, "PRESC")):
        flip("uart." + key, bit, "USART3." + name)
    for bit, field in ((0, "EN"), (1, "DMEIE"), (2, "TEIE"), (3, "HTIE"), (4, "TCIE"),
                       (5, "PFCTRL"), (6, "DIR"), (8, "CIRC"), (9, "PINC"), (10, "MINC"),
                       (11, "PSIZE"), (13, "MSIZE"), (16, "PL"), (18, "DBM"), (20, "TRBUFF"),
                       (21, "PBURST"), (23, "MBURST")):
        flip("dma.0.CR", bit, "DMA1.S0." + field)
    for key in ("NDTR", "PAR", "M0AR"):
        flip("dma.0." + key, 2, "DMA1.S0." + key)
    flip("dma.0.M0AR", 14, "DMA1.S0.SRAM2")
    flip("dma.0.FCR", 2, "DMA1.S0.DMDIS")
    flip("dma.0.MUX", 0, "DMAMUX1.C0.DMAREQ_ID")
    flip("dma.1.MUX", 16, "DMAMUX1.C1.sync_or_event")
    flip("dma.1.CR", 6, "DMA1.S1.DIR", stage="transmitting")
    flip("dma.1.M0AR", 11, "DMA1.buffer_alias", stage="transmitting")
    flip("dma.15.CR", 0, "DMA2.S7.EN")
    row = deepcopy(standard)
    row["states"]["boot"]["dma"]["8"]["MUX"] = 45
    reject(row, "boot.DMAMUX1.C8.uart_alias")

    flip("irq.vtor", 8, "NVIC.VTOR")
    flip("irq.grouping", 2, "NVIC.preempt_bits")
    flip("irq.priority.39", 4, "NVIC.IPR39")
    for mask in ("primask", "faultmask", "basepri"):
        flip("irq." + mask, 4 if mask == "basepri" else 0, "NVIC." + mask)
    row = deepcopy(standard)
    writes = row["states"]["boot"]["irq"]["writes"]
    writes.append(dict(address=0xe000e180, mask=1 << 11))
    reject(row, "boot.NVIC.enables")
    writes.append(dict(address=0xe000e100, mask=1 << 11 | 1 << 12))
    if check_image(row, layout):
        raise AssertionError("re-enabling DMA1_Stream0 did not restore the enable set")
    writes.append(dict(address=0xe000e100, mask=1 << 13))
    reject(row, "boot.NVIC.enables")
    row = deepcopy(standard)
    row["vectors"]["11"] = row["vectors"]["12"]
    reject(row, "IRQ.handler_alias")
    reject(row, "IRQ11.handler")

    if "ospi-rx2" in sources:
        flip("gpio.G.AFRL", 24, "PG6.AF", source=sources["ospi-rx2"])
        flip("dma.2.MUX", 0, "DMAMUX1.C2.DMAREQ_ID", source=sources["boards-rx2"])
        flip("uart.CR1", 6, "USART3.TCIE", stage="dma_complete", source=sources["commands-rx2"])
        flip("uart.CR3", 7, "USART3.DMAT", stage="uart_complete", source=sources["ram-rx0"])
    return cases
