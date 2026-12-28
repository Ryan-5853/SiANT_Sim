#!/usr/bin/env python3
"""Exercise the two experimental schedules on the original four-node C runtime.

Record each endpoint's instruction bytes separately from the physical frames.
Only after closing the live process do we open a reference and run an older
planner. The older planner sees the observed IDs, never the new frame layout.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from struct import Struct
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from zlib import crc32

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent/"simulator")]
import firmware_512 as run
import norm_check as planner
import norm_host as norm
import packed_host as peer
from check_packed_host import same
from firmware_512 import require

HEAD = Struct("<4sBBHII")
TAIL = Struct("<I")
SUCCESS = Struct("<HHI24x")
BASES = {
    "w4a8": ("046e563", "packed", 48, "5d2fe56d0925ed8541e503971d9fdb0e680f68b45edf79b0c34de564bd0362c5"),
    "w8a8": ("8731d7d", "norm", 108, "418d7a256ea1997bdf49fca1cb97e7f5a78f2663db198d7e430497bbb13854bd"),
}
FIRST = {
    "w4a8": ("7f645d14d46b6678072e060158280ec3fd4d23a1eab73e440f6ee5265a794447",
             "ec68aebe61603f1f2efc76dad576dcb89b983f0479f8af9f78ad2f3074f59e5b"),
    "w8a8": ("8535ab1b9bb0efd199853eef548f48a39a2d0e2d0e5b57640f39373efa861dae",
             "f01cc06e271457cfa91cdef4753bd3a364f699fb7dab03d44ccddc7fd53c27c0"),
}


class Records:
    """All live and reference batches after REPORT and RESET, epoch one."""
    def __init__(self):
        self.sequence = dict.fromkeys(peer.ROUTES, 1)
        self.reset()

    def reset(self):
        self.sums = {ep:sha256() for ep in peer.ROUTES}
        self.words = dict.fromkeys(peer.ROUTES, 0)

    def pair(self, request, reply):
        magic, tag, ep, n, epoch, seq = HEAD.unpack_from(request)
        require(magic == b"SA\0\1" and tag == 1 and epoch == 1 and ep in self.sequence and
                seq == self.sequence[ep] and 1 <= n <= (16 if ep < 128 else 1) and
                len(request) == 20+32*n and len(reply) == 52, "incorrect work frame")
        require(reply[:16] == HEAD.pack(magic, 129, ep, 1, epoch, seq) and
                reply[16:-4] == SUCCESS.pack(0, 0xffff, n), "invalid result")
        for frame in (request, reply):
            require(TAIL.unpack_from(frame, len(frame)-4)[0] == crc32(frame[:-4]), "bad CRC")
        self.sequence[ep] += 1
        self.sums[ep].update(request[16:-4])
        self.words[ep] += n

    def finish(self):
        require(all(self.words.values()), "missing endpoint")
        result = {str(ep):[self.words[ep], group.hexdigest()] for ep,group in self.sums.items()}
        self.reset()
        return result


class Watch:
    def __init__(self, recorder):
        self.recorder = recorder
        self.inspector = Records()

    def __getattr__(self, name):
        return getattr(self.recorder, name)

    def frame(self, data):
        active = self.recorder.boot == 16
        reply = self.recorder.frame(data)
        if active:
            self.inspector.pair(data, reply)
        return reply

    def observe(self, address, size):
        data = self.recorder.observe(address, size)
        if not self.recorder.reads:
            step = self.recorder.result["steps"][-1]
            step["endpoint_records"] = self.inspector.finish()
            require(step["records"] == sum(v[0] for v in step["endpoint_records"].values()),
                    "wrong per-endpoint instruction counts")
        return data


def live(build, manifest, count):
    require(count in (7,512), "invalid position count")
    build, manifest = (p.resolve(strict=True) for p in (build, manifest))
    engine = build/"bin/siant-wave-feedback"
    library = build/"tests/firmware/libsiant-fw-replay.so"
    image = manifest.parent/"weights.bin"
    provenance, traffic = {}, {}
    started = time.monotonic()
    with run.deadline(43200, "bootstrap") as arm:
        arm("bootstrap", 600)
        assets, fw, client = run.modules(HERE.parents[1], provenance)
        spec = assets.load_manifest(manifest, verify_image=True)
        config = run.configuration(spec, "paired", count)
        fmt = config["precision"]
        require(fmt in BASES and spec["converter"] == run.CANON, "not the locked canonical image")
        paths = dict(manifest=manifest, engine=engine, library=library, runner=Path(__file__),
                     host=Path(run.__file__), recorder=Path(peer.__file__), residuals=Path(norm.__file__))
        for key,path in paths.items():
            provenance[key+"_sha256"] = run.file_hash(path)
        _, offsets, _ = run.plan(spec)
        series = ()
        if fmt == "w8a8":
            with image.open("rb") as src:
                series = tuple(norm.norms(offsets, src))

        def cluster(*args):
            base = fw.Cluster(*args)
            obs = (norm.Recorder(base, offsets, count, traffic, series) if series else
                   peer.Recorder(base, offsets, count, traffic))
            return Watch(obs)

        driver = fw.load_driver(library)
        proxy = SimpleNamespace(**vars(fw))
        proxy.Cluster = cluster
        command = [engine, "smollm2", fmt, "paired", "stream", image]
        run.progress("starting", positions=count, **config)
        with TemporaryDirectory(prefix="wave-c-") as d, run.engine_child(command, d) as proc:
            host = run.drive(proc, Path(d), proxy, client, driver, spec, config, count, arm, started)
    require(all(run.file_hash(path) == provenance[key+"_sha256"] for key,path in paths.items()),
            "asset or binary changed during execution")
    return dict(schema="siant-wave-c-v1", host=host, transport="host", timed=False, hardware_verified=False,
                deployable=False, norm_policy="stream", converter=spec["converter"], config=config,
                traffic=traffic, provenance=provenance, baseline_sha256=BASES[fmt][3],
                extra_ddr_observations=(122*count if series else 0))


def original(runs, fmt):
    name, _, _, pin = BASES[fmt]
    raw = (runs/name/"host.json").read_bytes()
    require(sha256(raw).hexdigest() == pin, "wrong baseline capture")
    return json.loads(raw)


def compare(session, old, count):
    host, tx = session["host"], session["traffic"]
    baseline, first = old["host"], old["traffic"]
    fmt = host["precision"]
    extra = BASES[fmt][2]
    plus = 4*extra
    require(count in (7,512) and host["positions"] == len(tx["steps"]) == len(host["steps"]) == count
            and session["timed"] is session["hardware_verified"] is session["deployable"] is False
            and session["converter"] == run.CANON and session["transport"] == "host"
            and session["norm_policy"] == "stream" and session["baseline_sha256"] == BASES[fmt][3]
            and session["extra_ddr_observations"] == (122*count if fmt == "w8a8" else 0)
            and same(session["config"], dict(old["config"], max_new_tokens=count-4)),
            "wrong C run")
    require(host["ok"] is True and host["hardware_verified"] is host["deployable"] is False
            and host["input_ids"] == baseline["input_ids"][:count]
            and host["generated_ids"] == baseline["generated_ids"][:count-4]
            and host["input_ids"] == list(run.PROMPT)+host["generated_ids"][:-1]
            and host["workload_batches"] == host["frames"]-16 == tx["work"]["frames"]
            and host["commands"] == host["frames"]+host["checkpoints"]+(1578 if fmt == "w4a8" else 2448)
            and tx["kv_bytes"] == count*peer.KV_BYTES, "changed feedback or startup")
    for k in ("model_id", "layout_sha256", "image_sha256", "ddr_bytes", "windows", "objects", "nodes",
              "precision", "schedule", "seed_bytes", "vocab", "logits_address", "stop_reason", "sampling"):
        require(same(host[k], baseline[k]), "changed "+k)
    for i, (now, was) in enumerate(zip(tx["steps"], first["steps"][:count], strict=True)):
        prior = baseline["steps"][i]
        require(same(host["steps"][i],dict(prior,batches=prior["batches"]+plus)), f"output at {i}")
        for name in ("frames","mcu_frames","request_bytes","reply_bytes","mcu_request_bytes"):
            size = (52 if name=="reply_bytes" else 20) if "bytes" in name else 1
            require(now[name] == was[name]+size*plus, f"{name} changed at {i}")
        require(now["records"] == was["records"] and now["kv_sha256"] == was["kv_sha256"] and
                1 <= now["peak"] <= 16 and now["by_endpoint"] ==
                {ep:n+(extra if int(ep)<4 else 0) for ep,n in was["by_endpoint"].items()},
                f"records, KV or routing changed at {i}")
        if fmt == "w8a8":
            for k in ("independent_norms","source_sha256","norm_sha256"):
                require(now[k] == was[k], f"{k} changed at {i}")
    require((tx["steps"][0]["requests_sha256"],tx["steps"][0]["replies_sha256"]) == FIRST[fmt],
            "first wave wire")
    if count == 512:
        for k in ("load_bytes", "store_bytes", "prefetch_bytes", "flush_bytes", "dma_commits",
                  "dma_segments", "checkpoint_bytes", "checkpoints", "checkpoints_sha256"):
            require(host[k] == baseline[k], "changed "+k)
        require(tx["kv_sha256"] == first["kv_sha256"], "changed final KV")
        uart = baseline["mcu_bytes"]
        sent = [n+20*extra*count for n in uart["by_node"]]
        require(host["mcu_bytes"] == dict(received=sum(sent), replies=uart["replies"]+plus*count,
                by_node=sent, wraps=sum(n//2048 for n in sent)), "UART balance")


def crosscheck(checker, result, old):
    # Regenerate the *previous* requests using the previous binary. Route
    # payload hashes here are independent of the new planner's boundary table.
    expected = Records()
    ids = result["host"]["input_ids"]
    # Both older checkers accept lengths 16 or 512. Only this offline
    # cross-check sees the nine extra reference IDs after a seven-step smoke.
    # Drain and verify their old frames too, but claim only the live prefix.
    reference_ids = old["host"]["input_ids"][:max(len(ids), 16)]
    require(ids == reference_ids[:len(ids)], "different inputs in prefix")
    stream = planner.stream(checker.resolve(strict=True), 52_000_000, reference_ids)
    for i, ((request, reply), _) in enumerate(zip(stream, reference_ids, strict=True)):
        was = old["traffic"]["steps"][i]
        require(len(request) == was["request_bytes"] and len(reply) == was["reply_bytes"] and
                sha256(request).hexdigest() == was["requests_sha256"] and
                sha256(reply).hexdigest() == was["replies_sha256"], f"wrong old plan at {i}")
        cursor = 0
        for pos in range(0, len(reply), 52):
            count = HEAD.unpack_from(request, cursor)[3]
            stop = cursor+20+32*count
            expected.pair(request[cursor:stop], reply[pos:pos+52])
            cursor = stop
        require(cursor == len(request), "old trailing work")
        endpoints = expected.finish()
        if i < len(ids):
            require(endpoints == result["traffic"]["steps"][i]["endpoint_records"],
                    f"changed endpoint payload or order at {i}")
    return run.file_hash(checker)


def main():
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("build","manifest","output","runs"):
        cli.add_argument("--"+name, type=Path, required=True)
    cli.add_argument("--smoke", action="store_true")
    opts = cli.parse_args()
    run.available(opts.output)
    count = 7 if opts.smoke else 512
    result = live(opts.build, opts.manifest, count)
    fmt = result["host"]["precision"]
    base = original(opts.runs,fmt)
    compare(result,base,count)
    _, label, extra, _ = BASES[fmt]
    checker = opts.build/"bin"/("siant-"+label+"-check")
    result["provenance"]["previous_planner_sha256"] = crosscheck(checker,result,base)
    run.publish(opts.output, result)
    print(json.dumps(dict(ok=True, positions=count, precision=fmt, sha256=run.file_hash(opts.output),
                          batches=result["host"]["workload_batches"], added_uart_bytes=72*4*extra*count)))


if __name__ == "__main__":
    main()
