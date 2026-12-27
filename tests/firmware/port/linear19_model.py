"""Isolated CPU test for the 19-bit linear aperture. Never runs an archived image."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
from model import Model, check_double, SPEC
from arm_cluster import ArmCluster, AXI
from fw_replay import load_driver, replay, require

BASE = Path("/fixtures")
N, STEP = 65536, 4096
WINDOWS = [i * N for i in range(8)]
LIMIT = 1 << 19
STEPS = []


def step(label):
    STEPS.append(dict(index=len(STEPS) + 1, case=label, ok=False))
    return STEPS[-1]


class Linear(Model):
    def __init__(self, **args):
        super().__init__(**args)
        # No transfer can start during initialization. Match actual AR values
        # against these independent, ordered aperture origins after binding.
        require(not self.transfers and self.active is None, "unexpected startup transfer")
        self.windows = dict.fromkeys(WINDOWS)
        self.trace = []

    def readback(self):
        d, o = self.dma, self.ospi
        require((o, d) == (0x52005000, 0x52000040), "wrong OSPI/MDMA pair")
        cfg = list(struct.unpack("<16I", self.m.mem_read(self.sym["linear_config"], 64)))
        require(cfg == [19, 4, 260000000, 65000000, 24, 24, 8, N, *WINDOWS], "bound parameters")
        r = dict(cr=self.get(o), dcr1=self.get(o+8), dcr2=self.get(o+12),
                 ccr=self.get(d+12), ctcr=self.get(d+16), ctbr=self.get(d+40))
        require(r["cr"] & 1 and not (r["cr"] >> 8 & 31), "disabled or non-byte FIFO")
        require(r["dcr1"] >> 16 & 31 == 18 and r["dcr1"] >> 8 & 63 == 1, "device width or CSHT")
        require(r["dcr2"] & 255 == 3 and r["ctbr"] & 63 == 22, "prescaler or MDMA request")
        require(not (r["ccr"] & 0xc1) and r["ctcr"] == 2, "MDMA priority, enable or increment")
        return dict(ospi_base=o, mdma_base=d, registers=r, device_bits=cfg[0], prescaler=cfg[1],
                    kernel_hz=cfg[2], peer_max_hz=cfg[3], nominal_bus_hz=cfg[2] // cfg[1],
                    read_address_bits=cfg[4], write_address_bits=cfg[5], window_bytes=cfg[7],
                    window_base=cfg[8:], chip_select_high=2, mdma_request=r["ctbr"] & 63)

    def submit(self, cr):
        # These are the command and channel registers programmed by ST HAL,
        # before the synthetic peer handles the first byte of this segment.
        o, d = self.ospi, self.dma
        address, n = self.get(o + 0x48), self.get(o + 0x40) + 1
        wire_bits = 8 * (1 + (self.get(o + 0x100) >> 12 & 3))
        require(wire_bits == 24 and address + n <= LIMIT, "command outside 19-bit device")
        super().submit(cr)
        window, offset, read = self.active["window"], self.active["at"], self.active["read"]
        require(self.peer.lease and window == self.peer.lease[2], "window alias")
        require(address == window * N + self.peer.offset and offset == self.peer.offset and
                n == STEP and offset + n <= N, "nonlinear segment")
        require((self.get(o + 8) >> 16 & 31) == 18 and (self.get(o+12) & 255) == 3, "device changed")
        a = dict(index=len(self.trace) + 1, read=bool(read), window=window, address=address, requested=n,
                 offset=offset, wire_bits=wire_bits, ccr=self.get(o+0x100), request=self.get(d+40) & 63,
                 ctcr=self.get(d+16), source=self.get(d+24), destination=self.get(d+28))
        expected = (o+0x50, AXI+offset) if read else (AXI+offset, o+0x50)
        require((a["source"], a["destination"]) == expected and a["request"] == 22 and
                a["ctcr"] == (8 if read else 2), "MDMA source, destination or increment")
        self.trace.append(a)


class LinearCluster(ArmCluster):
    short = False

    def __init__(self, driver, layout, locals_):
        super().__init__(driver, layout, locals_, Linear)
        self.bound = self.mcus[0].readback()
        self.releases, self.retries = [], []
        self.denied = None

    def ticket(self, m, args):
        status = super().ticket(m, args)
        action, commit, _, seq, window, generation, size, _, load = args
        if not status and self.short and action == 1 and not load:
            m.mode, m.fault_segment = "short", N // STEP
        if not status and action == 2:
            self.releases.append(dict(seq=seq, window=window, generation=generation, read=bool(load),
                                      requested=size, transferred=self.offset, commit=bool(commit)))
        return status

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        data = bytes(m.m.mem_read(local, n))
        require(data == self.result[:n], "local bytes differ from transfer")
        m.trace[-1].update(moved=n, sha256=sha256(data).hexdigest(), first=data[0], last=data[-1])

    def frame(self, data):
        reply = super().frame(data)
        if data[5] != 0 or data[16] != 0x11:
            return reply
        # Retry at the actual MCU, not through Tape's monotonic host sequencer.
        m = self.mcus[0]

        def snapshot():
            return (m.state(), len(m.trace), len(self.releases), self.digest.digest(),
                    super(LinearCluster, self).stats())

        before = snapshot()
        m.m.mem_write(m.sym["lab_request"], data)
        n = m.call("lab_frame", len(data))
        require(n == 52 and bytes(m.m.mem_read(m.sym["lab_reply"], n)) == reply and before == snapshot(),
                "STORE retry changed state or reply")
        self.retries.append(dict(seq=int.from_bytes(data[12:16], "little"), reply=reply.hex()))
        if self.short:
            # Tape stops at the first reply mismatch. Attempt the *same* planned
            # control FLUSH here, to prove a failed STORE cannot be published.
            flush = bytes.fromhex((BASE / "flush.hex").read_text())
            denied = super().frame(flush)
            require(denied == bytes.fromhex((BASE / "denied.hex").read_text()), "short STORE became visible")
            require(self.lib.replay_observe(self.handle, 2*N, self.result, N) == 0, "unexpected DDR visibility")
            self.denied = denied.hex()
        return reply

    def stats(self):
        return dict(super().stats(), bound=self.bound, segments=self.mcus[0].trace,
                    releases=self.releases, retries=self.retries, denied_flush=self.denied)


class ShortLastWrite(LinearCluster):
    short = True


def run_data(driver, short):
    stage = step("last_byte_short" if short else "two_way")
    result = replay(BASE / "capture", driver, 0, cluster=ShortLastWrite if short else LinearCluster)
    stage["result"] = result
    stage["expected"] = dict(ok=False, code=14, detail=4, flush_error=11) if short else dict(ok=True)
    if short:
        first = result.get("first", {})
        require(not result["ok"] and (first.get("line"), first.get("code"), first.get("detail")) == (10, 14, 4),
                "missing expected short write error")
        require(result["denied_flush"] and result["flush_bytes"] == 0 and result["checkpoints"] == 0,
                "short transfer exposed data")
    else:
        require(result["ok"] and result["commands"] == 18 and result["frames"] == 14 and
                result["checkpoints"] == 2 and result["checkpoint_bytes"] == result["flush_bytes"] == 2*N,
                "incomplete full-window checks")
    count = 1 if short else 2
    require(result["arm_segments"] == result["dma_segments"] == count*32 and
            result["arm_commits"] == result["dma_commits"] == (1 if short else 4) and
            result["arm_read_bytes"] == result["load_bytes"] == count*N and
            result["arm_write_bytes"] == result["store_bytes"] == count*N - int(short), "incorrect traffic")
    require(len(result["retries"]) == count, "missing STORE retry")
    groups = [(0, True), (7, False), (7, True), (0, False)][:2*count]
    require(len(result["releases"]) == len(groups) and len(result["segments"]) == count*32,
            "wrong number of segments or releases")
    for i, (window, read) in enumerate(groups):
        lost = int(short and i == 1)
        require(result["releases"][i] == dict(seq=i+1, window=window, generation=1+i//2, read=read,
                                               requested=N, transferred=N-lost, commit=not lost), "wrong commit")
        for j, segment in enumerate(result["segments"][i*16:(i+1)*16]):
            require(segment["address"] == window*N + j*STEP and segment["read"] == read and
                    segment["moved"] == STEP - int(lost and j == 15), "unexpected segment address or size")
    stage["ok"] = True


def main():
    check_double()
    driver = load_driver(BASE / "peer.so")
    run_data(driver, False)
    run_data(driver, True)
    for code, name, expected in (
            (1, "one_byte_past_end", 2), (2, "one_byte_overlap", 2), (3, "short_read_address", 2),
            (4, "invalid_wire_width", 2), (5, "peer_one_hz_slow", 3), (6, "kernel_one_hz_fast", 3),
            (7, "device_register", 4), (8, "prescaler_register", 4), (9, "mdma_request", 5),
            (10, "fifo_threshold", 4), (11, "wrapped_end", 2)):
        stage = step(name)
        # No callback exists on this object. An unexpected ticket fails immediately.
        m = Linear(instance=1, node=0, windows=8, peer=object(), segment=STEP, inject=code)
        stage.update(status=m.status, expected=expected, segments=len(m.transfers))
        require(m.status == expected and not any(m.state()), "incorrect bind rejection")
        stage["ok"] = True


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps(dict(ok=False, steps=STEPS, error=type(exc).__name__ + ": " + str(exc)[:500])))
        sys.exit(1)
    print(json.dumps(dict(ok=True, steps=STEPS, elf_sha256=SPEC["sha256"])))
