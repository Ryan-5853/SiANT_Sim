"""Deterministic 8N1 arrivals. No CPU-cycle, bus timing or NVIC simulation."""
import struct
import zlib

from boot_model import DMA, UART, END
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ

BAUD, BYTE_BITS, RING, RECORDS = 3_000_000, 10, 2048, 16
PER_MS = BAUD // (1000 * BYTE_BITS)
REQUEST = 16 + 32 * RECORDS + 4
ACK = 52
MASK = (1 << 32) - 1


def frame(seq, reply=False, load=False):
    header = struct.pack("<2s4BHII", b"SA", 0, 1, 129 if reply else 1, 0, 1 if reply else RECORDS, 1, seq)
    if reply:
        body = struct.pack("<HHI24x", 0, 65535, RECORDS)
    else:
        first = struct.pack("<4B7I", 0x10, 0, 0, 0, 0x01000000, 0, 1, 65536, 0, 0, 0) if load else bytes(32)
        body = first + bytes(32 * (RECORDS - 1))
    raw = header + body
    return raw + struct.pack("<I", zlib.crc32(raw))


def ready(model, **args):
    m = model(**args)
    link = m.serial
    uart = link.resource["uart"]
    assert (uart["format"], uart["actual_baud"], uart["timeout_ms"]) == ("8N1", BAUD, 20)
    assert uart["kernel_hz"] == uart["brr"] * BAUD and link.rx["bytes"] == RING
    assert link.exchange(link.packet(2, 0))[4] == 0x81
    return m


def arrive(link, data, phase=0):
    # Group bytes ending in the same millisecond. Foreground execution is
    # stopped for this interval. RX TC and SysTick handlers can still run.
    while data:
        n = min(PER_MS - phase, len(data))
        link.feed(data[:n])
        data = data[n:]
        phase = (phase + n) % PER_MS
        if not phase:
            link.tick(1)
    return phase


def bursts(model):
    link = ready(model).serial
    full = b"".join(frame(i) for i in range(1, 5))
    assert len(full) == 4 * REQUEST
    # Deliberately exceed the one-outstanding protocol in a queue stress
    # test. The last frame crosses both the service gap and a ring wrap.
    phase = arrive(link, full[:RING - 1])
    for seq in range(1, 4):
        assert link.exchange(b"") == frame(seq, True)
    arrive(link, full[RING - 1:], phase)
    assert link.exchange(b"") == frame(4, True)
    assert link.words()[5:] == (64, 0)
    rejected = [RING, len(full), 20 * PER_MS, 50 * PER_MS]
    for n in rejected:
        link = ready(model).serial
        arrive(link, (full * ((n + len(full) - 1) // len(full)))[:n])
        link.expect_fault(link.pc(), 11)
        assert link.words()[5:] == (0, 0)
    return rejected


def pending_tc(model, n):
    link = ready(model).serial
    assert link.exchange(frame(1)) == frame(1, True)
    start = link.cursor
    assert start == 584
    stream = link.rx["stream"]
    status = DMA + 4 * (stream // 4)
    tc = 32 << (0, 6, 16, 22)[stream % 4]
    deliver = link.dma_irq

    def defer(channel, flags):
        assert channel is link.rx and flags == 32
        link.put(status, link.get(status) | tc)

    link.dma_irq = defer
    try:
        arrive(link, bytes(n - ACK) + link.packet(3, 0, 0))
    finally:
        link.dma_irq = deliver
    # TC set, reload pending. Consumption must remain stopped even though
    # NDTR is nonzero and would otherwise produce unsigned underflow.
    link.run(link.pc(), END, 10000)
    assert link.get(link.sym["consumed"]) == start and link.words()[3] == 0
    assert link.get(status) == tc and link.turns == (start + n) // RING
    deliver(link.rx, 32)
    observed = link.get(link.sym["rx_turns"]), link.get(link.stream(link.rx) + 4)
    if n < RING:
        assert link.exchange(b"")[4] == 0x81
    return observed


def wraps(model):
    one, two = RING - 584 + ACK, RING * 2 - 584 + ACK
    # One sticky TC flag cannot encode how many wraps occurred. Stop the
    # overrun fixture before forwarding any post-loss input to the parser.
    assert pending_tc(model, one) == pending_tc(model, two) == (1, RING - ACK)
    for turns in ((1 << 32) // RING - 1, MASK):
        link = ready(model).serial
        link.put(link.sym["rx_turns"], turns)
        link.put(link.sym["consumed"], (turns * RING + link.cursor) & MASK)
        link.put(link.sym["milliseconds"], MASK - 2)
        for seq in range(1, 5):
            arrive(link, frame(seq))
            assert link.exchange(b"") == frame(seq, True)
        assert link.turns == 1 and link.get(link.sym["rx_turns"]) == (turns + 1) & MASK
        assert link.get(link.sym["consumed"]) == ((turns + 1) * RING + link.cursor) & MASK
        assert link.words()[5:] == (64, 0) and link.get(link.sym["milliseconds"]) == 1
    return dict(short_bytes=one, counter_undercount_bytes=two - one,
                overwritten_bytes=two - RING, long_bytes=two, observed_ndtr=RING - ACK)


def reload_race(model):
    for race in ("ndtr_zero", "tc_between_samples"):
        link = ready(model).serial
        for seq in range(1, 4):
            assert link.exchange(frame(seq)) == frame(seq, True)
        start = link.cursor
        assert start == 1648 and link.get(link.sym["consumed"]) == start
        if race == "ndtr_zero":
            link.put(link.stream(link.rx) + 4, 0)
            link.run(link.pc(), END, 5000)
            assert link.words()[3] == 0 and link.get(link.sym["consumed"]) == start
        else:
            # Preempt board_receive after it has sampled NDTR, before the
            # TC flag is read. The IRQ will consume TC and advance rx_turns.
            status = DMA + 4 * (link.rx["stream"] // 4)
            hits = []

            def pause(uc, _kind, addr, _size, _value, _user):
                hits.append(addr)
                uc.emu_stop()

            hook = link.m.hook_add(UC_HOOK_MEM_READ, pause, begin=status, end=status)
            link.run(link.pc(), END, 5000)
            link.m.hook_del(hook)
            assert hits == [status]
        assert link.exchange(frame(4)) == frame(4, True)
        assert link.words()[5:] == (64, 0)
        assert link.get(link.sym["consumed"]) == start + REQUEST and link.turns == 1


def transmit(model):
    link = ready(model).serial
    phase = arrive(link, frame(1)[:ACK])
    for seq in range(1, 17):
        # During an ACK exactly 52 incoming bytes fit at equal line rate.
        # Exercise back-to-back full frames plus TX complete/TC separation.
        phase = arrive(link, frame(seq)[ACK:], phase)
        assert link.transmit(b"") == frame(seq, True)
        if seq < 16:
            phase = arrive(link, frame(seq + 1)[:ACK], phase)
        stream = link.stream(link.tx)
        link.put(stream, link.get(stream) & ~1)
        link.put(stream + 4, 0)
        link.dma_irq(link.tx, 32)
        link.run(link.pc(), link.sym["board_receive"], 250)
        assert link.pc() != link.sym["board_receive"] & ~1
        link.put(UART + 0x1c, (3 << 21) | 64)
        link.run(link.pc(), link.sym["board_receive"], 5000)
        assert link.pc() == link.sym["board_receive"] & ~1
    assert (link.ticks, phase) == divmod(16 * REQUEST, PER_MS)
    assert link.turns == 4 and link.words()[5:] == (16 * RECORDS, 0)
    link = ready(model).serial
    link.transmit(frame(1))
    arrive(link, bytes(20 * PER_MS))
    link.expect_fault(link.pc(), 13)
    assert link.words()[5:] == (16, 0)


class Input:
    """Only accepts a single 64 KiB input lease, across all retries."""
    def __init__(self):
        self.acquired = self.released = self.written = 0
        self.committed = None

    def ticket(self, _m, args):
        action, commit = args[:2]
        assert args[2:] == (1, 1, 0, 1, 65536, 0, 1)
        if action == 1:
            self.acquired += 1
        elif action == 2:
            self.released += 1
            self.committed = commit
        else:
            assert action == 0
        assert self.released <= self.acquired <= 1
        return 0

    def segment(self, m, window, load, local, offset, n):
        assert self.acquired == 1 and not self.released
        assert (window, load, local, offset, n) == (0, 1, 0x24000000 + self.written, self.written, 4096)
        m.m.mem_write(local, bytes([offset // 4096 + 1]) * n)
        self.written += n


def busy(model, fault):
    source = Input()
    m = ready(model, peer=source, windows=2, segment=4096)
    link = m.serial
    packet = frame(1, load=True)
    if fault == "timeout":
        m.mode = "timeout"
    # Stop before the first active MDMA poll. Deliver IRQs from outside
    # Unicorn, preserving the pending foreground call and its stack.
    def pause(uc, _pc, _size, _user):
        if m.active:
            uc.emu_stop()

    at = link.sym["lab_clock"] & ~1
    hook = link.m.hook_add(UC_HOOK_CODE, pause, begin=at, end=at)
    link.feed(packet)
    link.run(link.pc(), END)
    link.m.hook_del(hook)
    assert link.pc() == at and m.active and source.acquired == 1
    assert source.written == 0 and not source.released
    # Two early retries are intentionally forced during an unfinished
    # operation. This is a stress injection, not a host timeout policy.
    if fault != "overflow":
        link.tick(3)
        phase = arrive(link, packet)
        link.tick(3)
        arrive(link, packet, phase)
    if fault == "overflow":
        arrive(link, bytes(RING))
        assert link.exchange(b"") == frame(1, True)
        link.expect_fault(link.pc(), 11)
        assert source.committed == 1 and link.words()[5] == RECORDS
    elif fault == "uart":
        link.put(UART + 0x1c, (3 << 21) | 8)
        link.irq(16 + 39)
        link.expect_fault(link.pc(), 0x408)
        assert not link.get(link.stream(link.tx)) & 1
        assert source.committed == 1 and link.words()[5] == RECORDS
    else:
        link.tick((50 if fault == "timeout" else 49) - link.ticks)
        answer = link.exchange(b"")
        if fault == "timeout":
            assert answer[4] == 0xff and struct.unpack_from("<HHII", answer, 16) == (15, 0, 0, 1)
            assert not source.written and source.committed == 0
        else:
            assert answer == frame(1, True) and source.committed == 1 and link.words()[5] == RECORDS
            assert source.written == 65536 and len(m.transfers) == 16
            for j in range(16):
                assert link.m.mem_read(0x24000000 + j * 4096, 4096) == bytes([j + 1]) * 4096
        state = (len(m.transfers), m.state(), link.words())
        for _ in range(2):
            assert link.exchange(b"") == answer
            assert (len(m.transfers), m.state(), link.words()) == state
    assert source.released == source.acquired == 1
    assert not m.get(m.sym["lab_ms"])
    return dict(case=fault, retries=0 if fault == "overflow" else 2, elapsed_ticks=link.ticks,
                response_code={"ok": 0, "timeout": 15, "uart": None, "overflow": 0}[fault],
                fatal_reason=link.words()[3], acquired=1, released=1, committed=source.committed,
                bytes=source.written, segments=len(m.transfers), replies=link.frames - 1)


def verify(model):
    rejected = bursts(model)
    alias = wraps(model)
    reload_race(model)
    transmit(model)
    load = [busy(model, case) for case in ("ok", "timeout", "uart", "overflow")]
    return dict(baud=BAUD, format="8N1", bits_per_byte=BYTE_BITS, bytes_per_ms=PER_MS,
                rx_bytes=RING, max_pending=RING - 1, overflow_fault=11, rejected_bytes=rejected,
                request_bytes=REQUEST, reply_bytes=ACK, max_records=RECORDS,
                tx_overlap_frames=16, tx_timeout_fault=13, counter_wraps=["consumed", "rx_turns", "ticks"],
                reload_races=["ndtr_zero", "tc_between_samples"], masked_irq_alias=alias,
                mdma=load, synthetic_arrivals=True, cycle_accurate=False,
                hardware_verified=False, deployable=False)
