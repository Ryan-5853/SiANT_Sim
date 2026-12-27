"""One live session from position zero. Periodic observations never reset a peer."""
from collections import Counter
from hashlib import sha256
import json
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from pathlib import Path

sys.path.insert(0, "/fixtures")
import resume_entry as segment
from resume_wire import Wire, require

BASE, live, fw, locked = segment.BASE, segment.live, segment.fw, segment.locked


class MeasuredWire(Wire):
    """Optional host wall-time breakdown. Never part of the target cost model."""
    def phase(self):
        super().phase()
        self.elapsed, self.samples = Counter(), Counter()

    def send(self, raw, **kwargs):
        start = perf_counter_ns()
        super().send(raw, **kwargs)
        ns = perf_counter_ns()-start
        if raw[5] >= 128:
            key = "control"
        else:
            ops = sorted(set(op for op in raw[16:-4:32] if op >= 32))
            key = "+".join(f"{op:02x}" for op in ops) or "mcu_other"
        self.elapsed[key] += ns
        self.samples[key] += 1


def emit(record):
    # HAL's entry redirects ordinary diagnostic stdout to stderr. Use the
    # original binary output pipe for the bounded, one-way observation stream.
    data = json.dumps(record, allow_nan=False, separators=(",", ":")).encode("ascii")
    sys.__stdout__.buffer.write(data+b"\n")
    sys.__stdout__.buffer.flush()


def collect(child, peer, cfg, arm, offsets, local, seeds, high, layout_hash):
    total = cfg["positions"]
    size = cfg["interval"]
    profile = cfg["profile"]
    probe = live.Probe(peer, offsets["logits"], locked.VOCAB)
    wire = (MeasuredWire if profile else Wire)(probe)
    startup = wire.startup()
    traffic = dict(startup=startup)
    segment.seed(peer, BASE/"weights.bin", cfg, seeds, high)
    initial = segment.cache_hashes(peer, offsets, 0)
    require(initial == cfg["sha256"], "nonempty initial state")
    token = locked.PROMPT[0]
    all_checks = sha256()
    batches = 0
    for first in range(0, total, size):
        count = min(size, total-first)
        end = first+count
        current = dict(cfg, past=first, input_id=token, count=count)
        result = segment.decode(child, wire, probe, current, offsets, local, high, arm)
        batches += wire.counts["frames"]
        final = segment.cache_hashes(peer, offsets, end)
        traffic[end] = wire.evidence()
        stats = peer.stats()
        segment.accounting(stats, traffic, probe, cfg)
        require(sum(wire.seq.values()) == batches, "sequence reset")
        all_checks.update(bytes.fromhex(result["_checkpoints_hex"]))
        current_traffic = dict(decode=traffic[end])
        if first == 0:
            current_traffic["startup"] = startup
        result.update(stream="snapshot", past=first, count=count, input_id=token, traffic=current_traffic,
                      layout_sha256=layout_hash, ddr_bytes=high, rope_sha256=segment.ROPE_SHA256,
                      initial_kv_sha256=initial, final_kv_sha256=final,
                      cumulative=dict(observations=stats, steps=end, batches=batches,
                                      sequences={str(k): v for k, v in wire.seq.items()},
                                      checkpoints_sha256=all_checks.hexdigest(),
                                      requests_sha256=wire.requests.hexdigest(), replies_sha256=wire.replies.hexdigest()))
        if cfg["mmio"] != "hooks":
            result["cumulative"]["mmio"] = [m.m.evidence() for m in peer.mcus]
        if profile:
            locked.progress("host_frame_wall_ns", start=first, end=end, elapsed=wire.elapsed, samples=wire.samples)
        emit(result)
        token = locked.PROMPT[end] if end < len(locked.PROMPT) else result["generated_ids"][-1]
        initial = final
    arm("finish", 30)
    live.submit(child, "stop")
    child.stdin.close()
    locked.same_marker(fw.decode(live.line(child.stdout)), dict(stream="done", positions=total, frames=batches))
    require(not child.stdout.read(1) and child.wait(timeout=10) == 0 and peer.idle(), "bad final state")
    return dict(stream="done", positions=total, batches=batches, checkpoints_sha256=all_checks.hexdigest(),
                requests_sha256=wire.requests.hexdigest(), replies_sha256=wire.replies.hexdigest(),
                final_kv_sha256=initial, sequences={str(k): v for k, v in wire.seq.items()})


def execute(engine, image, config, driver, factory):
    cfg = config
    require(not engine.exists() and image == BASE/"weights.bin", "unexpected engine or image")
    require(cfg["past"] == 0 and cfg["sha256"] == {f: sha256(b"").hexdigest() for f in segment.NAMES}
            and all((BASE/key).stat().st_size == 0 for key in segment.NAMES), "external prefix prohibited")
    require(cfg["interval"] in (8, 16) and 1 <= cfg["positions"] <= locked.CAPACITY, "bad session shape")
    p, schedule = cfg["precision"], cfg["schedule"]
    args = [BASE/"siant-fw-steady-plan", p, schedule, str(cfg["positions"])]
    with locked.deadline(600*cfg["positions"], "start") as arm, TemporaryDirectory() as tmp, \
            locked.engine_child(args, tmp) as child:
        arm("bootstrap", 600)
        ready = fw.decode(live.line(child.stdout))
        layout, layout_hash, offsets, local, seeds, high = segment.geometry(Path(tmp), ready, p, schedule, 0)
        require(layout["ddr_bytes"] == high, "unexpected staging allocation")
        if cfg["mmio"] == "hooks":
            peer = factory(driver, layout, ready["locals"])
        else:
            from steady_mmio import observed
            with observed(cfg["mmio"]):
                peer = factory(driver, layout, ready["locals"])
        try:
            return collect(child, peer, cfg, arm, offsets, local, seeds, high, layout_hash)
        finally:
            peer.close()


if __name__ == "__main__":
    config = fw.decode((BASE/"config.json").read_bytes())
    require(config["mode"] == "c", "expected C backend")
    emit(execute(BASE/"siant-feedback-engine", BASE/"weights.bin", config,
                 fw.load_driver(BASE/"peer.so"), fw.Cluster))
