"""Actual generated-main service and two independent live samplers. CPU model only."""
from contextlib import redirect_stdout
from hashlib import sha256
import json
import sys

sys.path[:0] = ["/", "/fixtures"]
import auto19_model as boot
from auto19_model import live, require
import firmware_feedback as controller

STEP = 588288
POSITIONS = 7
BASE = live.BASE


class Continuous(boot.GuestCluster):
    """Observe actual first embedding transfers and all committed position boundaries."""
    def __init__(self, *args):
        self.raw = bytearray()
        self.rows = []
        self.begin()
        super().__init__(*args, fault=None)
        self.cpus = tuple(m.m for m in self.mcus)
        self.fabric = self.handle

    def begin(self):
        self.first = []
        self.copies = []
        self.reads = 0
        self.requests, self.replies = sha256(), sha256()

    def frame(self, request):
        require(not self.reads and len(self.rows) < POSITIONS, "late traffic")
        work = self.frames >= 16
        if work:
            self.requests.update(request)
            if len(self.first) < 3:
                self.first.append(request.hex())
        reply = super().frame(request)
        if work:
            self.replies.update(reply)
        return reply

    def segment(self, m, window, load, local, offset, n):
        super().segment(m, window, load, local, offset, n)
        if len(self.copies) == 2:
            return
        epoch, seq, w, gen, length, node, direction = self.lease
        require(epoch == 1 and node == 0 and direction == load == 1 and length == n and offset == 0
                and w == window and m.transfers[-1] == (True, local, w*65536, n), "bad token transfer")
        self.copies.append(dict(seq=seq, window=w, generation=gen, axi=local, ospi=w*65536, size=n,
                                sha256=sha256(m.m.mem_read(local, n)).hexdigest()))

    def observe(self, address, size):
        data = super().observe(address, size)
        self.raw.extend(data)
        self.reads += 1
        if self.reads == 333:
            i = len(self.rows)
            require(len(self.raw) == STEP*(i+1) and len(self.copies) == 2 and self.handle == self.fabric
                    and all(a is b.m and b.authorization is not None and len(b.serial.boots) == 1
                            for a, b in zip(self.cpus, self.mcus)), "new CPU, grant or session")
            nodes = [dict(node=m.node, received=m.serial.received, replies=m.serial.frames, wraps=m.serial.turns,
                          memory=m.serial.retained(), state=m.state(), kernels=m.serial.calls["fw_kernel"],
                          irq=dict(m.serial.irq_calls)) for m in self.mcus]
            self.rows.append(dict(position=i, first=self.first, copies=self.copies, through_frames=self.frames,
                                  peer=live.Cluster.stats(self), nodes=nodes,
                                  transport_sha256=self.digest.hexdigest(),
                                  requests_sha256=self.requests.hexdigest(), replies_sha256=self.replies.hexdigest()))
            print(f"committed position {i} ({len(self.raw)} B)", file=sys.stderr, flush=True)
            self.begin()
        return data


def main():
    boot.check_guard()
    live.check_double()
    live.Console, live.Processor = boot.Linked, boot.xe.Measured
    cfg = json.loads((BASE/"config.json").read_bytes())
    require((cfg["model"], cfg["precision"], cfg["schedule"]) == ("smollm2", "w4a8", "paired"), "wrong plan")
    args = BASE/"siant-feedback-engine", BASE/"weights.bin", cfg, live.load_driver(BASE/"peer.so")
    reference = bytearray()

    class Capture(live.Cluster):
        def observe(self, address, size):
            data = super().observe(address, size)
            reference.extend(data)
            return data

    session = []

    def factory(*values):
        require(not session, "second M7 setup")
        session.append(Continuous(*values))
        return session[0]

    # Each child receives only its own present token. Run the M7 path first.
    with redirect_stdout(sys.stderr):
        arm = controller.execute(*args, factory)
        cpu, = session
        require(len(cpu.rows) == POSITIONS and not cpu.reads and not cpu.first, "missing boundary")
        host = controller.execute(*args, Capture)
    require(reference == cpu.raw and all(arm[k] == v for k, v in host.items()), "host C differs from M7")
    print(json.dumps(dict(arm=arm, c=host, positions=cpu.rows, raw=cpu.raw.hex()), allow_nan=False))


if __name__ == "__main__":
    main()
