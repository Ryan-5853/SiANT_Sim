"""Private Linux namespace controller. Only this position's token goes to the planner."""
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory

BASE = Path("/fixtures")
sys.path.insert(0, str(BASE))
import fw_replay as fw
import firmware_512 as locked
import legacy_feedback as live
import siant_image as assets
from resume_wire import Wire, Step, restoration, require, ROW, ROWS, HEADS, ROPE_BYTES

NAMES = ("keys.bin", "values.bin")
ROPE_SHA256 = "d02d54e4868fde7af32368f98d7d70a0d7f67d080331eb9a618c55dea7bf809c"


def geometry(directory, ready, p, schedule, past):
    locked.same_marker(ready, dict(stream="ready", precision=p, schedule=schedule,
                                  norm_policy="stream", locals=ready["locals"]))
    layout, layout_hash = fw.read_config(directory/"layout.json")
    expected, offsets, seeds = locked.plan(assets.manifest(p, assets.DIGESTS[p]))
    require(layout == expected, "unexpected decoder geometry")
    local = {item["id"]: item["address"] for item in ready["locals"]}
    require(len(local) == len(ready["locals"]), "duplicate local name")
    high = layout["ddr_bytes"]
    if past:
        span = HEADS * past * ROW
        for _ in NAMES:
            layout["objects"].append(dict(offset=layout["ddr_bytes"], bytes=span, writable=False))
            layout["ddr_bytes"] += span
    require(layout["ddr_bytes"] <= 1 << 30, "external memory exceeded")
    return layout, layout_hash, offsets, local, seeds, high


def seed(peer, image, cfg, seeds, high):
    # Only read-only extents are seeded. The decoder's writable KV starts invalid.
    table = bytearray()
    for p in range(ROWS):
        for j in range(32):
            a = p * math.pow(100000, -2.0*j/64)
            table.extend(struct.pack("<ff", math.cos(a), math.sin(a)))
    require(len(table) == ROPE_BYTES and sha256(table).hexdigest() == ROPE_SHA256, "unexpected RoPE table")
    digest = sha256()
    with image.open("rb") as stream:
        for address, n, _ in locked.seed_records(seeds):
            if address < seeds[-1][1]:
                require(address == stream.tell(), "discontinuous weight extent")
                raw = stream.read(n)
                digest.update(raw)
            else:
                start = address-seeds[-1][1]
                raw = bytes(table[start:start+n])
            require(len(raw) == n, "short seed")
            peer.seed(address, raw)
        require(not stream.read(1) and digest.hexdigest() == cfg["image_sha256"], "staged weights differ")
    span = HEADS*cfg["past"]*ROW
    for i, filename in enumerate(NAMES):
        payload = (BASE/filename).read_bytes()
        require(len(payload) == span and sha256(payload).hexdigest() == cfg["sha256"][filename],
                "staged prefix differs")
        for j in range(0, span, fw.CHUNK):
            peer.seed(high+i*span+j, payload[j:j+fw.CHUNK])
    require(peer.idle(), "incomplete immutable extents")


def cache_hashes(peer, offsets, length):
    require(peer.idle(), "cache read while active")
    hashes = {}
    for filename, key in zip(NAMES, ("Kcache", "Vcache")):
        digest = sha256()
        for h in range(HEADS):
            at = offsets[key]+h*ROWS*ROW
            for j in range(0, length*ROW, fw.CHUNK):
                digest.update(peer.observe(at+j, min(fw.CHUNK, length*ROW-j)))
            if length < ROWS:
                try:
                    peer.observe(at+length*ROW, 1)
                except ValueError as error:
                    require(str(error) == "checkpoint rejected", "unrelated cache probe failure")
                else:
                    raise ValueError(f"future row visible in {key} head={h} at={length}")
        hashes[filename] = digest.hexdigest()
    return hashes


def exchange(child, wire, command, limit, marker, **channel):
    live.submit(child, command)
    for index in range(limit+1):
        line = live.line(child.stdout)
        if line.startswith(b'{"stream":'):
            locked.same_marker(fw.decode(line), dict(marker, frames=index))
            return index
        require(index < limit, "frame count exceeded")
        try:
            wire.send(fw.binary(line[:-1].decode("ascii"), 532), **channel)
        except Exception as exc:
            raise ValueError(f"{command}, frame {index+1}: {exc}") from exc
    raise ValueError("missing marker")


def restore(child, wire, past, high, offsets, local):
    wire.phase()
    iterator = restoration(past, high, offsets, local)
    count = 900*((past+127)//128)
    frames = exchange(child, wire, "restore", count, dict(stream="restored", past=past), restore=iterator)
    require(next(iterator, None) is None and frames == count, "short restore")
    return wire.evidence()


def decode(child, wire, probe, cfg, offsets, local, high, arm):
    wire.phase()
    checks = bytearray()
    steps, generated = [], []
    token = cfg["input_id"]
    for pos in range(cfg["past"], cfg["past"]+cfg["count"]):
        arm(f"position {pos}", 600)
        phase = "prefill" if pos < len(locked.PROMPT) else "decode"
        probe.begin()
        audit = Step(offsets, high, local, pos, token, cfg["precision"], cfg["schedule"])
        batches = exchange(child, wire, f"step {token}", locked.BATCH_CAP,
                           dict(stream="step", position=pos, input_id=token), step=audit)
        audit.validate()
        for at, n, _ in locked.checkpoints(offsets, pos):
            checks.extend(probe.observe(at, n))
        state = probe.finish()
        steps.append(dict(position=pos, phase=phase, input_id=token, batches=batches, **state))
        locked.accept(pos, state, generated)
        token = locked.PROMPT[pos+1] if pos+1 < len(locked.PROMPT) else generated[-1]
        locked.progress("position", position=pos, batches=batches, sha256=state["sha256"], top1=state["top1"])
    return dict(steps=steps, generated_ids=generated, input_ids=[s["input_id"] for s in steps],
                checkpoints_sha256=sha256(checks).hexdigest(), _checkpoints_hex=checks.hex())


def accounting(stats, traffic, probe, cfg):
    def total(key, node=None):
        return sum((t if node is None else t["by_endpoint"][str(node)]).get(key, 0) for t in traffic.values())

    require(stats["prefetch_bytes"] == stats["load_bytes"] and stats["store_bytes"] == stats["flush_bytes"]
            and all(stats[k] == total(k) for k in ("load_bytes", "store_bytes", "dma_commits", "dma_segments")),
            "port transaction mismatch")
    if cfg["mode"] == "hal":
        require(stats["arm_probes"] == 3*total("dma_commits")
                and stats["uart_received"] == probe.counts()["received"]
                and stats["uart_replies"] == stats["arm_frames"] == total("mcu_frames")
                and stats["uart_wraps"] == probe.counts()["wraps"], "HAL accounting mismatch")
        for node, evidence in enumerate(stats["hal19"]["nodes"]):
            require(node == evidence["node_id"] and evidence["uart_rx_stream"] == cfg["rx"]
                    and evidence["uart_received"] == total("request_bytes", node)
                    and evidence["uart_replies"] == total("frames", node)
                    and evidence["hal_state"][11] == evidence["diagnostic"][5] == total("instructions", node)-2
                    and evidence["commits"] == total("dma_commits", node)
                    and evidence["segments"] == total("dma_segments", node)
                    and evidence["read_bytes"] == total("load_bytes", node)
                    and evidence["write_bytes"] == total("store_bytes", node), f"HAL mismatch at node {node}")


def execute(engine, image, config, driver, factory):
    require(not engine.exists() and image == BASE/"weights.bin", "unexpected engine or image")
    cfg = config
    past, count = cfg["past"], cfg["count"]
    require(0 <= past < ROWS and 1 <= count <= min(16, ROWS-past), "bad span")
    p, schedule = cfg["precision"], cfg["schedule"]
    args = [BASE/"siant-fw-resume-plan", p, schedule, str(past), str(count)]
    with locked.deadline(600*count, "start") as arm, TemporaryDirectory() as tmp, \
            locked.engine_child(args, tmp) as child:
        arm("restore", 600)
        ready = fw.decode(live.line(child.stdout))
        layout, layout_hash, offsets, local, seeds, high = geometry(Path(tmp), ready, p, schedule, past)
        peer = factory(driver, layout, ready["locals"])
        try:
            probe = live.Probe(peer, offsets["logits"], locked.VOCAB)
            wire = Wire(probe)
            traffic = dict(startup=wire.startup())
            seed(peer, image, cfg, seeds, high)
            cache_hashes(peer, offsets, 0)
            traffic["restore"] = restore(child, wire, past, high, offsets, local)
            initial = cache_hashes(peer, offsets, past)
            require(initial == cfg["sha256"], "restored KV mismatch")
            locked.progress("restore", past=past, frames=traffic["restore"]["frames"])
            result = decode(child, wire, probe, cfg, offsets, local, high, arm)
            traffic["decode"] = wire.evidence()
            live.submit(child, "stop")
            child.stdin.close()
            frames = traffic["restore"]["frames"] + traffic["decode"]["frames"]
            locked.same_marker(fw.decode(live.line(child.stdout)), dict(stream="done", past=past+count, frames=frames))
            require(not child.stdout.read(1) and child.wait(timeout=10) == 0, "planner exit failure")
            final = cache_hashes(peer, offsets, past+count)
            stats = peer.stats()
            accounting(stats, traffic, probe, cfg)
            return dict(result, traffic=traffic, observations=stats, initial_kv_sha256=initial,
                        final_kv_sha256=final, requests_sha256=wire.requests.hexdigest(),
                        replies_sha256=wire.replies.hexdigest(), layout_sha256=layout_hash,
                        prefix_offset=high, ddr_bytes=layout["ddr_bytes"], rope_sha256=ROPE_SHA256)
        finally:
            peer.close()


if __name__ == "__main__":
    cfg = fw.decode((BASE/"config.json").read_bytes())
    require(cfg["mode"] == "c", "expected host mode")
    output = execute(BASE/"siant-feedback-engine", BASE/"weights.bin", cfg, fw.load_driver(BASE/"peer.so"), fw.Cluster)
    print(json.dumps(output, allow_nan=False))
