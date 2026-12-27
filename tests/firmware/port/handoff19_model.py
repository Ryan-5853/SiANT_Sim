"""Cold HAL19 relay. Keep the same C fabric and all four CPUs during a lost release."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

sys.path[:0] = ["/", "/fixtures"]
from arm_cluster import ArmCluster
from boot_model import check_double
from fw_replay import load_driver, Cluster, require
from reset19_board import (Board, Node, StopDuringTransfer, MDMA, OSPI, WINDOWS, RAM, END,
                           UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ, UC_ARM_REG_LR,
                           UC_ARM_REG_R0, INVALIDATE, CLEAN, BOTH, SPEC)

BASE = Path("/fixtures")
X = 0x01000000
OUTPUTS = (64, 96, 128, 160)
LAYOUT = dict(nodes=4, windows=8, window_bytes=65536, axi_bytes=262144, dtcm_bytes=98304,
              ddr_bytes=192, objects=[dict(offset=0, bytes=24, writable=False),
                                      dict(offset=32, bytes=12, writable=False)] +
              [dict(offset=a, bytes=8, writable=True) for a in OUTPUTS])
LOCALS = [dict(address=X+a, bytes=n, allocated_bytes=32) for a, n in ((0, 24), (32, 12), (64, 8))]


def seed(cluster):
    cluster.seed(0, struct.pack("<6f", 1, 2, 3, -1, 0, 4))
    cluster.seed(32, struct.pack("<3f", 2, -1, 3))


def control(driver, actions):
    """Fault-free counterfactual on a second C peer, only after the M7 run.

    Delay the queued B packet until the matching retry. The C endpoint then
    accepts the exact same bytes. Run all blocked commands, including RESET,
    through real dispatch to rule out malformed requests or an invalid plan.
    """
    ref = Cluster(driver, LAYOUT, LOCALS)
    replies = []
    try:
        for i, action in enumerate(actions):
            if i == 16:
                seed(ref)
            if action["label"] == "prefetch_b":
                normal = [ref.observe(a, 8).hex() for a in OUTPUTS]
            if action["mode"] in ("wire", "queue"):
                replies.append(None)
                continue
            data = bytes.fromhex(action["command"])
            replies.append(ref.frame(data).hex())
            if action["label"] == "publish_a":
                replaced = [ref.observe(a, 8).hex() for a in OUTPUTS]
        return dict(replies=replies, normal=normal, replaced=replaced, quiescent=ref.idle())
    finally:
        ref.close()


class Identified(Board):
    def __init__(self, identity):
        self.identity = identity
        self.stop_on_release = False
        super().__init__()

    def handoff(self):
        # The wrapper must reject an absent identity after every real reset.
        requested, bound = self.sym["requested_node"], self.sym["bound_node"]
        require(self.get(requested) == self.get(bound) == 0xffffffff, "stale identity")
        prior = self.retained()
        self.m.reg_write(UC_ARM_REG_LR, END | 1)
        self.run(self.sym["hal_prepare"], END)
        require(self.pc() == END and self.m.reg_read(UC_ARM_REG_R0) == 1 and not any(self.words()) and
                self.get(bound) == 0xffffffff and self.retained() == prior, "unnumbered service accepted")
        self.put(requested, self.identity)
        super().handoff()
        require(self.get(bound) == self.identity, "wrong bound node")
        self.boots[-1].update(node=self.identity, unset_rejected=True)

    def start(self):
        self.run(self.sym["hal_service"], self.sym["board_receive"])
        require(self.pc() == self.sym["board_receive"] & ~1 and
                self.words()[:4] == (0x5349414e, self.identity, 3, 0), "missing HAL console")
        self.check_setup()
        self.tick(1)

    def exchange(self, data):
        if self.stop_on_release:
            self.feed(data)
            self.run(self.pc(), END, 300000)
            self.stop_on_release = False
            require(self.pc() == self.sym["lab_decide"] & ~1, "missed release")
            raise StopDuringTransfer
        return super().exchange(data)


class Member(Node):
    def __init__(self, instance, node, windows, segment, peer):
        # Instance hints alternate on the generic bus. Each private MCU here
        # uses its own vendor-configured OCTOSPI1 and MDMA channel 0.
        require((instance, windows, segment) == (1+node % 2, 8, 4096) and 0 <= node < 4, "bad route")
        self.serial = b = Identified(node)
        self.m, self.sym = b.m, b.sym
        self.ospi, self.dma, self.channel, self.req_id = OSPI, MDMA+0x40, 0, 22
        self.peer, self.node, self.segment = peer, node, segment
        self.windows = dict.fromkeys(WINDOWS)
        self.trace, self.transfers, self.cache, self.instructions = [], [], [], []
        self.lanes = self.isolated = False
        self.mode, self.active, self.fault_segment = "dma_first", None, None
        self.authorization = None
        for addr in (self.dma+4, self.dma+12, OSPI, OSPI+0x24, INVALIDATE, CLEAN, BOTH):
            self.m.hook_add(UC_HOOK_MEM_WRITE, self.write, begin=addr, end=addr)
        self.m.hook_add(UC_HOOK_MEM_WRITE | UC_HOOK_MEM_READ, self.command, begin=OSPI+0x50, end=OSPI+0x53)
        self.m.hook_add(UC_HOOK_MEM_WRITE, self.command, begin=OSPI+0x110, end=OSPI+0x113)
        for name, callback in (("lab_clock", self.clock), ("lab_isolate", self.isolate)):
            pc = self.sym[name] & ~1
            self.m.hook_add(UC_HOOK_CODE, callback, begin=pc, end=pc)
        self.reboot("power_on")

    def ticket(self, m, pc, size, user):
        if self.serial.stop_on_release:
            args = struct.unpack("<9I", m.mem_read(self.sym["lab_args"], 36))
            if args[0] == 2:
                require(args[:2] == (2, 1) and args[2:] == self.peer.lease and self.peer.offset == 8 and
                        self.active is None and not self.get(self.dma+12) & 1 and not self.get(OSPI) & 4,
                        "expected a drained transfer with no peer acknowledgement")
                self.peer.lost = args
                m.emu_stop()
                return
        super().ticket(m, pc, size, user)


class Relay(ArmCluster):
    def __init__(self, driver):
        self.scenario = "handoff"
        self.replies, self.events, self.releases = [], [], []
        self.draining = False
        self.lost = None
        self.waiting = None
        self.callbacks = []
        super().__init__(driver, LAYOUT, LOCALS, Member)

    def ticket(self, m, args):
        if self.draining:
            # B's valid request arrived before A faulted. Check the real
            # C-side callback for B while leaving A's pending ticket untouched.
            require(m.node == 1 and args[2:] == (1, 3, 3, 2, 8, 1, 1) and args[0] in (0, 1)
                    and not args[1] and self.lease == self.lost[2:], "unexpected queued B ticket")
            status = self.lib.replay_ticket(self.handle, *args)
            self.callbacks.append([args[0], status])
            require(status == (6 if args[0] else 0), "queued B acquired the bus or had a stale ticket")
            return status
        status = super().ticket(m, args)
        if args[0] == 2 and not status:
            self.releases.append(args)
        return status

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        require(self.result[:n] == bytes(m.m.mem_read(local, n)), "wrong AXI data")
        m.trace[-1].update(moved=n, payload=self.result[:n].hex())
        self.events.append(dict(node=m.node, lease=self.lease, **m.trace[-1]))

    def frozen(self):
        return (self.lease, tuple(self.pending), self.offset, self.digest.digest(), len(self.releases),
                Cluster.stats(self), tuple(m.serial.calls["HAL_OSPI_Command"] for m in self.mcus))

    def queue(self, request):
        b = self.mcus[1].serial
        require(self.waiting is None and not self.pending and not self.lease and
                self.lib.replay_validate(self.handle, request, len(request)) == 0, "not a valid in-flight frame")
        self.waiting = len(self.replies)
        self.start = b.get(b.sym["consumed"])
        b.feed(request)
        self.queued_frame = b.section(".dma_rx")[self.start:b.cursor]
        require(self.queued_frame == request and b.cursor - self.start == len(request) == 52
                and b.get(b.sym["consumed"]) == self.start,
                "B did not retain the complete frame")

    def others(self):
        return [(m.serial.pc(), [sha256(m.m.mem_read(at, n)).hexdigest() for at, n in RAM])
                for m in self.mcus[1:]]

    def lose_release(self, request):
        a, b = self.mcus[:2]
        a.serial.stop_on_release = True
        try:
            self.frame(request)
        except StopDuringTransfer:
            pass
        else:
            raise ValueError("interrupted STORE completed")
        require(self.lost == (2, 1, 1, 4, 2, 2, 8, 0, 0) and self.lease == self.lost[2:] and
                self.pending == [(self.lease, 0x24000040)], "no retained peer lease")
        cpu, fabric, others = a.m, self.handle, self.others()
        self.retained = [m.serial.retained() for m in self.mcus]
        self.guarded = self.frozen()
        a.reboot("lost_release")
        require(a.m is cpu and self.handle == fabric and self.guarded == self.frozen() and
                self.others() == others and a.authorization is None and
                a.serial.boots[-1]["retained"] == self.retained[0], "reset changed a peer or its lease")
        self.other_snapshots = others
        # Drain only the 52 bytes queued before the fault. No new request
        # enters B after host admission has closed.
        require(b.serial.section(".dma_rx")[self.start:b.serial.cursor] == self.queued_frame and
                b.get(b.sym["consumed"]) == self.start, "queued packet changed during A reset")
        self.draining = True
        self.replies[self.waiting] = b.serial.exchange(b"").hex()
        self.draining = False
        self.b_after = b.serial.retained()
        require(b.get(b.sym["consumed"]) == self.start + 52 and self.callbacks[-1] == [1, 6] and
                self.b_after[".axi_pool"] == self.retained[1][".axi_pool"] and
                self.guarded == self.frozen(), "pending B transfer bypassed the held lease")

    def exercise(self, actions):
        require(len({id(m.m) for m in self.mcus}) == 4 and len(actions) == 88, "bad test geometry")
        blocked = []
        for i, action in enumerate(actions):
            request = bytes.fromhex(action["command"])
            mode, label = action["mode"], action["label"]
            if i == 16:
                seed(self)
                for m in self.mcus:
                    m.authorize()
            reply = None
            if mode == "send":
                if label == "prefetch_b":
                    require(self.idle(), "normal trace not idle")
                    outputs = [self.observe(at, 8).hex() for at in OUTPUTS]
                    normal = Cluster.stats(self)
                reply = self.frame(request).hex()
            elif mode == "queue":
                self.queue(request)
            elif mode == "cut":
                self.lose_release(request)
            elif mode == "wire":
                reply = self.mcus[0].serial.exchange(request).hex()
            elif mode == "blocked":
                valid = self.lib.replay_validate(self.handle, request, len(request))
                result = self.lib.replay_frame(self.handle, request, len(request), self.result)
                require((valid, result) == (-1, -1), "host accepted a frame during the lease")
                blocked.append([i, valid, result])
            else:
                raise ValueError("unexpected test action")
            self.replies.append(reply)
        # A different node cannot complete A's lost release, even with the
        # correct sequence, generation, direction and length.
        wrong = [self.lib.replay_ticket(self.handle, *self.lost[:7], node, 0) for node in (1, 2, 3)]
        observe = [self.lib.replay_observe(self.handle, at, self.result, 8) for at in OUTPUTS]
        require(wrong == [1, 1, 1] and self.guarded == self.frozen() and not self.idle() and
                not any(observe),
                "foreign release or host observation bypassed isolation")
        nodes = [dict(node=m.node, boots=m.serial.boots, calls=m.serial.calls, bound=m.bound, state=m.state(),
                      cpu_model=m.m.ctl_get_cpu_model(), rx=m.serial.rx["stream"], tx=m.serial.tx["stream"],
                      uart_sha256=m.serial.digest, retained=self.retained[m.node],
                      diagnostic=m.serial.words(), irq=dict(m.serial.irq_calls), clocks=m.serial.clocks,
                      received=m.serial.received, replies=m.serial.frames) for m in self.mcus]
        return dict(nodes=nodes, replies=self.replies, events=self.events, releases=self.releases, outputs=outputs,
                    normal=normal, after=Cluster.stats(self), mdma_sha256=self.digest.hexdigest(),
                    lost=self.lost, held=self.lease, blocked=blocked, foreign_release=wrong, queued_callbacks=self.callbacks,
                    other_snapshots=self.other_snapshots, queued_start=self.start, queued=self.queued_frame.hex(),
                    observer=observe, b_after=self.b_after, elf_sha256=SPEC["sha256"])


if __name__ == "__main__":
    relay = None
    try:
        check_double()
        driver = load_driver(BASE/"peer.so")
        actions = json.loads((BASE/"actions.json").read_bytes())
        relay = Relay(driver)
        result = relay.exercise(actions)
        result["control"] = control(driver, actions)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    except Exception as exc:
        print(json.dumps(dict(index=len(relay.replies) if relay else 0, error=f"{type(exc).__name__}: {exc}"[:500])))
        raise
    finally:
        if relay:
            relay.close()
