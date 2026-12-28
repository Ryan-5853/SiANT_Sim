#!/usr/bin/env python3
"""Read-only 512-position cache cross-check on the pinned Linux archives."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

FULL = "f210894145bbb3a6a5982886ea17a7b5a86b699f6481fd24512e2539ff8ff590"
ATT = "5893210bed0bc94fb3e25a680c1afca3bf99fcc5a2ba4f1d382345d2a86eaba4"
PLANS = "2797ba59470d69fab3128b5a2cb789984bd0b5ec00b663ed1a4c4dac9d323cd6"
WAVE = {
    "w8a8": "7b80afbe123759d9b25f6c942f5248ecd16d142af44e29cf82051a9574f62c04",
    "w4a8": "f8a2fe809b76639da56aec43685b6d078ac0772e5f748f36aa8130c45a4e2601",
}
# Immutable page reviews only. Never inspect an active case directory listing.
W8_PREFIX = "5a07edc24a1230a8bc743b99ca69b4d4351ce086d89fa15766fffdeaa30f709d"
ROUTES = {
    "w8a8": [
        ("steady8p", "paired", "c", 512, "05234b2c9afc866ce685cc171b488e003a21caa24e980dc0db4c606bff7effe2"),
        ("steady8l", "pipeline", "c", 512, "0c5f53d133a646b44a7c3c22655cc37e50cacbd4fde7551fa32944c3453f3990"),
    ],
    "w4a8": [
        ("steady4c", "paired", "c", 512, "8ecb9d367caaca953f28fa78749778dd51fee8cbea3057688ab1e58fff6aaa47"),
        ("steady4l", "pipeline", "c", 512, "cc58101a76f8f20c1ce62e55ff66fd7b0152f315b97a9c330fcce68e7f4556b0"),
        ("steady4x", "paired", "rx2", 512, "b7c5543e47d77808210134ef2842040ad88c85a2fe48f4c12e70852b1b4071ff"),
    ],
}
ANCHORS = (0, 1, 127, 128, 255, 256, 383, 384, 511)
PROMPT = [504, 3575, 282, 4649, 314]
POOL_FILES = ("keys.bin", "values.bin")
N, P, ROW = 512, 16, 64 * 4
HIDDEN, SCORES = 576 * 4, 49152 * 4
KV_OFFSET = 2 * HIDDEN                         # q, q_rope
KV_LAYER = 6 * ROW                              # (K,V) for three heads
H_OFFSET = KV_OFFSET + KV_LAYER + HIDDEN        # plus heads
X_OFFSET = H_OFFSET + HIDDEN
LAYER = X_OFFSET + HIDDEN
WIDTH = 30 * LAYER + SCORES


def require(ok, why):
    if not ok:
        raise ValueError(why)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def same(left, right, message):
    require(canonical(left) == canonical(right), message)


def w8_route(through, trusted):
    """Only the W8 RX0 range is selectable. An old prefix never follows a moving 'latest'."""
    require(type(through) is int and through in range(P-1, N, P), "expected a closed 16-step page")
    if through == 255:
        require(trusted in (None, W8_PREFIX), "W8 position 255 is already pinned")
        trusted = W8_PREFIX
    require(type(trusted) is str and len(trusted) == 64 and all(c in "0123456789abcdef" for c in trusted),
            "other W8 RX0 ranges require an independently trusted --w8-review-sha256")
    return ("steady8x", "paired", "rx0", through+1, trusted)


def review_file(folder, case, count):
    suffix = "-complete" if count == N else f"-{count}"
    return folder/(case+suffix+".json")


def read(path, size=None):
    require(path.is_file() and not path.is_symlink(), f"{path} not a regular file")
    limit = size if size is not None else 4 << 20
    with path.open("rb") as src:
        raw = src.read(limit+1)
    require(0 < len(raw) <= limit and (size is None or len(raw) == size), f"{path} extent")
    return raw


def load(path, digest, size=None):
    raw = read(path, size)
    require(sha(raw) == digest, f"{path} SHA")
    return raw if size is not None else json.loads(raw)


def pool_row(pools, pos):
    # Physical cache order is [layer=30, head=3, position=512, channel=64]
    # in each of two files. Each layer contributes six alternating K,V rows.
    require(type(pos) is int and 0 <= pos < N, "invalid KV position")
    return b"".join(buf[(i*N+pos)*ROW:(i*N+pos+1)*ROW] for i in range(90) for buf in pools)


def snapshot_sha(pools, count):
    # Each reported prefix drops the uncommitted tail within EVERY head.
    require(type(count) is int and 0 <= count <= N, "invalid KV length")
    out = {}
    for name, data in zip(POOL_FILES, pools, strict=True):
        digest = hashlib.sha256()
        for i in range(90):
            digest.update(data[i*N*ROW:(i*N+count)*ROW])
        out[name] = digest.hexdigest()
    return out


def verify_row(raw, kv, expected, label):
    require(len(raw) == WIDTH and len(kv) == 180*ROW, label + " extent")
    actual = b"".join(raw[start:start+KV_LAYER]
                      for start in range(KV_OFFSET, 30*LAYER, LAYER))
    if actual != kv:
        b = next(j for j, (x, y) in enumerate(zip(actual, kv, strict=True)) if x != y)
        raise ValueError(f"{label} KV layer={b//KV_LAYER} head={b%KV_LAYER//(2*ROW)} "
                         f"field={'V' if b%(2*ROW) >= ROW else 'K'} col={b%ROW//4} byte={b%4}")
    require(sha(raw[-SCORES:]) == expected["logits_sha256"], label + " logits")
    require(sha(raw) == expected["sha256"], label + " checkpoint")


def reject(func, reason, tests):
    try:
        func()
    except ValueError as exc:
        require(reason in str(exc), "unexpected rejection: " + str(exc))
        tests.append(str(exc))
    else:
        raise ValueError("accepted mutation: " + reason)


def mutations(raw, kv, previous, expected, pos, zero_locations, tests):
    # Change unsigned bytes only in scratch copies. Compare against authentic
    # per-position data, independent of file hashes, to exercise localization.
    def check_bad(candidate, why):
        reject(lambda: verify_row(candidate, kv, expected, f"p={pos}"), why, tests)

    if pos in (128, 256, 384):
        # Replace a whole K/V pair with the previous position's pair.
        offset = next(i for i in range(0, len(kv), 512) if kv[i:i+512] != previous[i:i+512])
        j = (offset//KV_LAYER)*LAYER + KV_OFFSET + offset%KV_LAYER
        copy = bytearray(raw)
        copy[j:j+512] = previous[offset:offset+512]
        check_bad(copy, "KV layer=")
    for coordinate, scalar in zero_locations:
        if pos == coordinate:
            i = scalar*4
            require(raw[i:i+4] == b"\x00\x00\x00\x80", "lost negative zero")
            copy = bytearray(raw)
            copy[i+3] = 0
            check_bad(copy, "checkpoint")
    if pos != 511:
        return
    o = 29*LAYER + KV_OFFSET
    for left, right, extent, tag in ((o, o+512, 512, "layer=29 head=0"),
                                      (o+1024, o+1280, 256, "layer=29 head=2 field=K")):
        copy = bytearray(raw)
        copy[left:left+extent], copy[right:right+extent] = copy[right:right+extent], copy[left:left+extent]
        check_bad(copy, tag)
    for j, reason in ((o+1535, "layer=29 head=2 field=V col=63 byte=3"),
                      (30*LAYER-1, "checkpoint"), (WIDTH-1, "logits")):
        copy = bytearray(raw)
        copy[j] ^= 128
        check_bad(copy, reason)
    check_bad(raw[:-1], "extent")


class Residuals:
    """Aggregate each layer separately, in increasing position order."""

    def __init__(self):
        self.layers = [(hashlib.sha256(), hashlib.sha256()) for _ in range(30)]

    def update(self, point):
        require(len(point) == WIDTH, "residual checkpoint extent")
        for i, (h, x) in enumerate(self.layers):
            offset = i*LAYER
            h.update(point[offset+H_OFFSET:offset+X_OFFSET])
            x.update(point[offset+X_OFFSET:offset+LAYER])

    def digests(self):
        return [dict(layer=i, h=h.hexdigest(), x=x.hexdigest())
                for i, (h, x) in enumerate(self.layers)]


def page_profile(info, backend, schedule, name, image, first, label):
    # A page remains a snapshot, even the one containing position 511.
    rx = {"c": None, "rx0": 0, "rx2": 2}[backend]
    expected = dict(schema="siant-fw-steady-snapshot-v1", stream="snapshot", name=name,
                    mode="c" if rx is None else "hal", mmio="hooks" if rx is None else "pages",
                    rx=rx, physical_protocol=None, external_access=False, hardware_verified=False,
                    deployable=False, reference_compared=False, session_complete=False, restores=0,
                    sampling="host_greedy_cluster_ddr_f32le", schedule=schedule, norm_policy="stream",
                    image_sha256=image, past=first, count=P)
    same({key: info[key] for key in expected}, expected, label + " evidence type")


def session(folder, spec, name, full, host, pools, prefixes, residuals, tests):
    case, schedule, backend, count, review_hash = spec
    review = load(review_file(folder, case, count), review_hash)
    directory = folder/"cases"/case
    require(review["schema"] == "siant-steady-review-v1" and review["full_index_sha256"] == FULL
            and review["name"] == name and review["deployable"] is False and review["timed"] is False
            and review["full_context"] is (count == N) and review["restores"] == 0
            and review["hardware_verified"] is False and review["backend"] == backend
            and review["schedule"] == schedule and review["image_sha256"] == full["image_sha256"]
            and review["verified_binary32"] == count*147072 and review["positions"] == count
            and review["session_complete"] is (count == N) and review["generated"] == count-4
            and review["interval"] == P and len(review["snapshots"]) == count//P, f"{case} scope")
    whole, cache, logits = (hashlib.sha256() for _ in range(3))
    layerwise = Residuals()
    previous = None
    for idx, page in enumerate(review["snapshots"]):
        first = idx*P
        end = first + P
        label = f"{case} through-{end-1:03d}"
        require(page["past"] == first and page["count"] == P
                and page["folder"] == f"through-{end-1:03d}", label + " page range")
        part = directory/page["folder"]
        info = load(part/"report.json", page["report_sha256"])
        page_profile(info, backend, schedule, name, full["image_sha256"], first, label)
        same(info["steps"], host["steps"][first:end], label + " C rows")
        same(info["input_ids"], full["input_ids"][first:end], label + " feedback")
        same(info["generated_ids"], full["generated_ids"][max(first-4, 0):end-4], label + " greedy")
        same(info["initial_kv_sha256"], prefixes[first], label + " initial KV")
        same(info["final_kv_sha256"], prefixes[end], label + " final KV")
        # Check per-row bytes before checking the entire 9,412,608 B page
        # so a damaged KV entry reports coordinates, not just a file name.
        page_bytes = memoryview(read(part/"checkpoints.bin", WIDTH*P))
        for index in range(P):
            pos = first + index
            point = page_bytes[index*WIDTH:(index+1)*WIDTH]
            kv = pool_row(pools, pos)
            step = full["steps"][pos]
            verify_row(point, kv, step, f"{case} p={pos}")
            if schedule == "paired" and backend == "c":
                mutations(point, kv, previous, step, pos, full["negative_zero_locations"], tests)
            previous = kv
            whole.update(point)
            cache.update(kv)
            logits.update(point[-SCORES:])
            layerwise.update(point)
        require(sha(page_bytes) == info["checkpoints_sha256"], label + " page SHA")
        # The first host run supplies a prefix at each 16-step boundary.
        # Other routes, including a partial HAL capture, use the same prefix.
        values = layerwise.digests()
        same(residuals.setdefault(end, values), values, label + " layer h/x")
        require(info["cumulative"]["checkpoints_sha256"] == whole.hexdigest(), label + " prefix")
        del point, page_bytes
    require(review["checkpoints_sha256"] == whole.hexdigest() and
            review["final_kv_sha256"] == prefixes[count], f"{case} terminal")
    if count == N:
        require(full["logits_sha256"] == logits.hexdigest() and
                full["checkpoints_sha256"] == whole.hexdigest(), f"{case} full aggregate")
    return dict(schedule=schedule, backend=backend, positions=count, pages=count//P,
                review_sha256=review_hash, checkpoints_sha256=whole.hexdigest(),
                kv_sha256=cache.hexdigest(), logits_sha256=logits.hexdigest())


def feedback(full):
    ids, choices = full["input_ids"], full["generated_ids"]
    require(len(choices) == N-4 and all(type(t) is int and 0 < t < 49152 for t in choices), "EOS or count")
    same(ids, PROMPT+choices[:-1], "feedback length or linkage")
    same(choices, [row["top1"] for row in full["steps"][4:]], "selection mismatch")


def verify_case(runs, runtime, precision, full, attention, plans, rx0):
    name = "canonical-" + precision
    tests, hosts, sessions = [], {}, {}
    require(full["schedule"] == "pipeline" and full["norm_policy"] == "resident"
            and full["reference_differing_binary32"] == 0 and len(full["steps"]) == N, "Full profile")
    feedback(full)
    reject(lambda: feedback(dict(full, input_ids=full["input_ids"]+full["generated_ids"][-1:])),
           "feedback length", tests)
    reject(lambda: feedback(dict(full, generated_ids=full["generated_ids"][:-1]+[0])), "EOS", tests)
    for schedule in ("pipeline", "paired"):
        key = name+"-"+schedule
        pin = plans["cases"][key]["vintage_host_sha256"]
        report = load(runs/"dc076eb/long"/(key+".json"), pin)
        host = hosts[schedule] = report["host"]
        require(report["transport"] == "host" and report["norm_policy"] == "stream"
                and report["hardware_verified"] is False and host["schedule"] == schedule, key)
        for field in ("image_sha256", "input_ids", "generated_ids", "checkpoints_sha256"):
            same(host[field], full[field], key+" "+field)
        for p, (a, b) in enumerate(zip(host["steps"], full["steps"], strict=True)):
            expected = 9586+270*(p//128) if schedule == "paired" else 14218+450*(p//128)
            same(a, dict(b, batches=expected, checkpoints=333), f"{key} p={p} ledger")
    vectors = runs/"3c78dcc/attention/vectors"/name
    meta_sha = attention["cases"][name]["metadata_sha256"]
    meta = load(vectors/"metadata.json", meta_sha)
    require(meta["source"]["full512_sha256"] == FULL and meta["name"] == name and
            meta["byte_order"] == "little" and meta["dtype"] == "f32" and meta["order"] == "C"
            and meta["hardware_verified"] is False, "cache source or encoding")
    for field in ("image_sha256", "checkpoints_sha256", "logits_sha256"):
        same(meta["source"][field], full[field], name+" source "+field)
    for file in POOL_FILES:
        same(meta["shapes"][file], [30, 3, N, 64], name+" cache shape")
    pools = [memoryview(load(vectors/file, meta["sha256"][file], 90*N*ROW)) for file in POOL_FILES]
    prefixes = {count: snapshot_sha(pools, count) for count in range(0, N+1, P)}
    # Wave is a separate software scheduling study; it does not supply
    # either the cache bytes or the 5-token generation path.
    wave = load(runs/"ba4c83e"/precision/"52000000.json", WAVE[precision])
    require(wave["checkpoints_sha256"] == full["checkpoints_sha256"], "wave binding")
    kv, step_sha, selected = hashlib.sha256(), hashlib.sha256(), []
    for pos, (step, source) in enumerate(zip(wave["steps"], full["steps"], strict=True)):
        buf = pool_row(pools, pos)
        digest = hashlib.sha256(buf)
        require(step["kv_sha256"] == digest.hexdigest(), f"{name} wave KV p={pos}")
        for field in ("position", "input_id", "top1", "sha256", "logits_sha256"):
            same(step[field], source[field], f"{name} wave {field} p={pos}")
        kv.update(buf)
        step_sha.update(digest.digest())
        if pos in ANCHORS:
            selected.append(dict(position=pos, kv_sha256=digest.hexdigest()))
    require(wave["kv_sha256"] == kv.hexdigest(), "wave aggregate")
    residuals = {}
    routes = ROUTES[precision] + ([rx0] if precision == "w8a8" else [])
    for spec in routes:
        session_result = session(runtime, spec, name, full, hosts[spec[1]], pools, prefixes, residuals, tests)
        sessions[spec[0]] = session_result
        if spec[3] == N:
            require(session_result["kv_sha256"] == kv.hexdigest(), "cache all")
    return dict(positions=N, image_sha256=full["image_sha256"], checkpoints_sha256=full["checkpoints_sha256"],
                logits_sha256=full["logits_sha256"], metadata_sha256=meta_sha,
                keys_sha256=meta["sha256"]["keys.bin"], values_sha256=meta["sha256"]["values.bin"],
                kv_bytes=N*180*ROW, kv_sha256=kv.hexdigest(), kv_steps_sha256=step_sha.hexdigest(),
                anchors=selected, residual_sha256=residuals[N], wave_sha256=WAVE[precision],
                sessions=sessions, rejected=tests)


def audit(runs, runtime, rx0):
    full = load(runs/"dc076eb/long/full512.json", FULL)
    attention = load(runs/"3c78dcc/attention/summary.json", ATT)
    plans = load(runs/"f5277be/timing/sources/plans.json", PLANS)
    require(attention["full_sha256"] == FULL and not full["hardware_verified"], "archive binding")
    same(full["layer_order"], ["q", "q_rope", "k0", "v0", "k1", "v1", "k2", "v2", "heads", "h", "x"],
         "checkpoint order")
    result = dict(schema="siant-layer-kv-512-2", hardware_verified=False, simulated_timing=False,
                  w8_rx0_through=rx0[3]-1,
                  script_sha256=sha(Path(__file__).read_bytes()), full512_sha256=FULL,
                  attention_sha256=ATT, plans_sha256=PLANS, cases={})
    for p in ROUTES:
        key = "canonical-"+p
        result["cases"][key] = verify_case(
            runs, runtime, p, full["cases"][key]["full"], attention, plans, rx0)
    cases = list(result["cases"].values())
    streams = [session for case in cases for session in case["sessions"].values()]
    n = sum(session["positions"] for session in streams)
    result["totals"] = dict(routes=len(streams), pages=n//P, route_positions=n,
                            compared_kv_bytes=n*30*KV_LAYER, checkpoint_bytes=n*WIDTH,
                            rejected=sum(len(case["rejected"]) for case in cases))
    return result


def publish(path, data):
    # An atomic, no-replace link also protects a concurrently created output.
    with tempfile.TemporaryDirectory(prefix=".kv-", dir=path.parent) as tmp:
        candidate = Path(tmp)/"proof.json"
        candidate.write_bytes(data)
        os.link(candidate, path)


def verify_saved(path, data):
    require(path.is_file() and not path.is_symlink(), "invalid record")
    with path.open("rb") as src:
        require(src.read(len(data)+1) == data, "record changed")


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--runs", required=True, type=Path, help="directory with frozen archive revisions")
    cli.add_argument("--runtime", required=True, type=Path, help="steady-runtime with sealed pages")
    cli.add_argument("--through", required=True, type=int,
                     help="inclusive last W8 RX0 position, e.g. 255 or 511")
    cli.add_argument("--w8-review-sha256", help="trusted W8 RX0 review digest, required except at 255")
    target = cli.add_mutually_exclusive_group()
    target.add_argument("--output", type=Path, help="create a new file, default stdout")
    target.add_argument("--check", type=Path, help="compare an existing proof byte for byte")
    args = cli.parse_args()
    try:
        rx0 = w8_route(args.through, args.w8_review_sha256)
        if args.output:
            require(not os.path.lexists(args.output), "output already exists")
        result = audit(args.runs, args.runtime, rx0)
        raw = canonical(result)+b"\n"
        if args.output:
            publish(args.output, raw)
        elif args.check:
            verify_saved(args.check, raw)
        else:
            sys.stdout.buffer.write(raw)
            return
        print(canonical(dict(sha256=sha(raw), **result["totals"])).decode("ascii"))
    except (ValueError, OSError, KeyError, IndexError, TypeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
