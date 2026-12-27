#!/usr/bin/env python3
"""Audit one continuous session after execution or audit a named snapshot prefix.

An interval in this file does not decode anything. It checks the untrusted
readback against Full and the previously reviewed C run. An M7 audit also
requires the corresponding, independently checked live C transcript.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_resume as review
import resume_accounting as acc
import resume_reference as ref

require, equal = ref.need, acc.equal
EMPTY = ref.digest(b"")
PLANNER = "fixtures/siant-fw-steady-plan"
ROLE = dict(hardware_verified=False, deployable=False, physical_protocol=None,
            external_access=False, startup=False, sampling="host_greedy_cluster_ddr_f32le",
            reference_compared=False, restores=0)


def origin(folder, stamp, ctx, backend, name):
    acc.check_sha(stamp)
    doc = acc.read_document(folder/"origin.json", stamp)
    full, old, _, images = ctx
    cfg = doc.pop("config")
    rx = None if backend == "c" else int(backend[-1])
    require(backend in ("c", "rx2", "rx0") and type(cfg["interval"]) is int and cfg["interval"] in (8, 16)
            and type(cfg["positions"]) is int and 1 <= cfg["positions"] <= ref.LIMIT
            and type(cfg["profile"]) is bool and cfg["mmio"] in
            (("hooks",) if rx is None else ("audit", "hooks", "pages")), "invalid session bounds")
    common = dict(model="smollm2", name=name, precision=old["precision"], image_sha256=full["image_sha256"],
                  schedule=old["schedule"], norm_policy="stream", mode="c" if rx is None else "hal",
                  rx=rx, mmio=cfg["mmio"])
    equal(cfg, dict(common, positions=cfg["positions"], interval=cfg["interval"], past=0, profile=cfg["profile"],
                    sha256=dict.fromkeys(ref.MATRICES, EMPTY)), "nonempty starting prefix or unexpected inputs")
    require(set(doc) == {"header", "runtime_files", "runtime_sha256", "planner_sha256"}, "origin fields")
    inventory = doc["runtime_files"]
    for value in inventory.values():
        acc.check_sha(value)
    require(ref.digest(ref.encode(inventory)) == doc["runtime_sha256"] and
            inventory[PLANNER] == doc["planner_sha256"] and
            inventory["fixtures/config.json"] == ref.digest(ref.encode(cfg)) and
            inventory["fixtures/weights.bin"] == full["image_sha256"] and
            all(inventory["fixtures/"+k] == EMPTY for k in ref.MATRICES), "runtime or empty cache binding")
    peer = inventory["fixtures/peer.so"]
    if rx is None:
        equal(doc["header"], dict(firmware="host_c", peer_sha256=peer, external_access=False, deployable=False,
                                  hardware_verified=False, physical_protocol=None), "host role")
    else:
        image = images[str(rx)]
        equal(doc["header"], image, "archived HAL role")
        require(inventory["fixtures/port.elf"] == image["elf_sha256"] and
                peer == image["hal19"]["peer_sha256"], "HAL or peer changed")
    return cfg, doc, dict(common, **ROLE, runtime_sha256=doc["runtime_sha256"])


def mmio_counts(rows, prior):
    """Unsigned peripheral transactions. These do not reconstruct unaligned ARM instructions."""
    require(type(rows) is list and len(rows) == 4, "missing MMIO rows")
    for i, row in enumerate(rows):
        ctr = row["counts"]
        require(set(row) == {"counts", "accesses", "page_state_sha256", "guest_trace_sha256"} and
                set(ctr) <= {"r1", "r2", "r4", "w1", "w2", "w4"} and
                all(type(count) is int and count > 0 for count in ctr.values()) and
                type(row["accesses"]) is int and row["accesses"] == sum(ctr.values()) and
                ctr.get("r4", 0) > 0 and ctr.get("w4", 0) > 0, "invalid MMIO widths or counts")
        for k in ("page_state_sha256", "guest_trace_sha256"):
            acc.check_sha(row[k])
        if prior is not None:
            require(all(ctr.get(k, 0) >= v for k, v in prior[i]["counts"].items())
                    and row["accesses"] > prior[i]["accesses"]
                    and row["guest_trace_sha256"] != prior[i]["guest_trace_sha256"], "MMIO regressed")
    return rows


def cumulative(info, end, ctx, base, origin_doc, suite, checks, previous):
    full, old, short, images = ctx
    decode = acc.decoding(old, short, 0, end)
    seq = {k: v["frames"] for k, v in decode.items()}
    phases = dict(startup=acc.startup(), decode=decode)
    counts = acc.observations(phases)
    fields = dict(batches=sum(seq.values()), sequences=seq, steps=end, checkpoints_sha256=checks.hexdigest())
    for k in ("requests_sha256", "replies_sha256"):
        acc.check_sha(info[k])
        fields[k] = info[k]
    mmio = None
    if base["mmio"] != "hooks":
        mmio = fields["mmio"] = mmio_counts(info["mmio"], previous)
    if base["rx"] is None:
        equal(info["observations"], counts, "cumulative host transfers")
    else:
        data = dict(base, header=origin_doc["header"], observations=info["observations"], count=end)
        review.check_hal(data, base["rx"], suite, images, phases, counts)
    equal(info, dict(fields, observations=info["observations"]), "snapshot totals")
    if end == ref.LIMIT:
        # The old request digest also included text seed/read commands.
        # Only replies are directly comparable across the two encodings.
        equal(info["replies_sha256"], old["replies_sha256"], "prior 512-position replies")
        equal(seq, old["workload_by_endpoint"], "prior 512-position endpoints")
        equal(checks.hexdigest(), full["checkpoints_sha256"], "prior 512-position Full")
        for k in counts:
            equal(counts[k], old[k], "prior 512-position "+k)
    return mmio


def limits(cfg, end):
    cap, interval = cfg["positions"], cfg["interval"]
    if end is None:
        return cap, True
    require(type(end) is int and 0 < end <= cap and (end % interval == 0 or end == cap),
            "prefix must end at a complete snapshot")
    # Even the final snapshot alone does not certify a clean session exit.
    return end, False


def inspect(folder, stamp, raw, name, backend, ctx, suite=None, stop=None):
    require(folder.is_dir() and not folder.is_symlink(), "session directory")
    cfg, origin_doc, base = origin(folder, stamp, ctx, backend, name)
    end, closed = limits(cfg, stop)
    full, old, short, _ = ctx
    first_kv = dict.fromkeys(ref.MATRICES, EMPTY)
    checks, steps, tokens, rows, traces = sha256(), [], [], [], []
    previous = None
    for i in range(0, end, cfg["interval"]):
        count = min(cfg["interval"], end-i)
        last = i+count
        at = folder/f"through-{last-1:03d}"
        snap = review.report_file(at, last)
        actual = ref.exact_file(at/"checkpoints.bin", ref.ROW*count)
        scores = ref.check_rows(raw, full, i, count, actual)
        emitted = [row["top1"] for row in scores if row["position"] >= len(ref.PROMPT)-1]
        checks.update(actual)
        meta = None
        if last < ref.LIMIT:
            meta = ref.check_packet(at/"next", ref.packet(raw, name, full, last))
        final = review.kv_digest(raw, last)
        traffic, stats = snap["traffic"], snap["cumulative"]
        acc.confirmation(traffic, old, short, i, count, steady=True)
        previous = cumulative(stats, last, ctx, base, origin_doc, suite, checks, previous)
        expected = dict(base, schema="siant-fw-steady-snapshot-v1", session_complete=False, stream="snapshot",
                        past=i, count=count, steps=old["steps"][i:last], input_id=full["input_ids"][i],
                        input_ids=full["input_ids"][i:last], generated_ids=emitted, ddr_bytes=old["ddr_bytes"],
                        initial_kv_sha256=first_kv, final_kv_sha256=final, next_metadata_sha256=meta,
                        layout_sha256=old["layout_sha256"], rope_sha256=review.ROPE,
                        checkpoints_sha256=ref.digest(actual), traffic=traffic, cumulative=stats)
        equal(snap, expected, f"snapshot ending at {last-1}")
        first_kv = final
        tokens.extend(emitted)
        steps.extend(snap["steps"])
        rows.append(dict(folder=at.name, past=i, count=count, report_sha256=ref.digest(ref.encode(snap))))
        traces.append(dict(traffic=traffic, sequences=stats["sequences"], final_kv_sha256=final,
                           checkpoints_sha256=stats["checkpoints_sha256"], requests_sha256=stats["requests_sha256"],
                           replies_sha256=stats["replies_sha256"]))
    require(tokens == full["generated_ids"][:max(0, end-4)], "wrong generated sequence")
    final_digest = None
    if closed:
        files = {"report.json", "origin.json", *(s["folder"] for s in rows)}
        if end == ref.LIMIT:
            files.add("terminal")
            terminal = folder/"terminal"
            require(terminal.is_dir() and not terminal.is_symlink()
                    and {x.name for x in terminal.iterdir()} == set(ref.MATRICES), "terminal cache inventory")
            for which, key in enumerate(ref.MATRICES):
                actual = ref.exact_file(terminal/key, end*ref.LAYERS*ref.HV*ref.LANE)
                require(actual == ref.kv_rows(raw, end, which), "terminal "+key)
        require({item.name for item in folder.iterdir()} == files, "missing or extra session artifacts")
        report = acc.read_document(folder/"report.json")
        equal(report, dict(base, **origin_doc, schema="siant-fw-steady-v1", interval=cfg["interval"], positions=end,
                           input_ids=full["input_ids"][:end], generated_ids=tokens, steps=steps, session_complete=True,
                           full_context=end == ref.LIMIT, snapshots=rows, cumulative=stats,
                           final_kv_sha256=first_kv, checkpoints_sha256=checks.hexdigest()), "final session record")
        final_digest = ref.digest((folder/"report.json").read_bytes())
    summary = dict(backend=backend, positions=end, generated=len(tokens), snapshots=rows, restores=0,
                   interval=cfg["interval"], name=name, schedule=old["schedule"], mmio=cfg["mmio"],
                   session_complete=closed, full_context=closed and end == ref.LIMIT, origin_sha256=stamp,
                   report_sha256=final_digest, planner_sha256=origin_doc["planner_sha256"], cumulative=stats,
                   hardware_verified=False, timed=False, deployable=False, verified_binary32=end*ref.ROW//4,
                   image_sha256=full["image_sha256"], final_kv_sha256=first_kv, checkpoints_sha256=checks.hexdigest())
    return summary, traces


def audit(raw, name, backend, ctx, session, stamp, suite=None, peer=None, peer_stamp=None, stop=None):
    require(backend == "c" or (suite is not None and peer is not None and peer_stamp is not None),
            "HAL requires a separate C transcript and suite")
    selected, trace = inspect(session, stamp, raw, name, backend, ctx, suite, stop)
    if backend != "c":
        other, original = inspect(peer, peer_stamp, raw, name, "c", ctx, stop=stop)
        equal(selected["planner_sha256"], other["planner_sha256"], "planner image")
        equal(trace, original, "C and M7 per-interval and cumulative transcripts")
        selected["peer_origin_sha256"] = peer_stamp
        selected["peer_report_sha256"] = other["report_sha256"]
    else:
        require(peer is peer_stamp is suite is None, "unexpected extra inputs for host C")
    return dict(selected, schema="siant-steady-review-v1", full_index_sha256=ref.INDEX)


def main():
    args = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("runs", "reference", "session", "suite", "peer"):
        args.add_argument("--"+key, type=Path, required=key not in ("suite", "peer"))
    args.add_argument("--origin-sha256", required=True)
    args.add_argument("--peer-origin-sha256")
    args.add_argument("--case", choices=ref.NAMES, required=True)
    args.add_argument("--schedule", choices=("pipeline", "paired"), required=True)
    args.add_argument("--backend", choices=("c", "rx0", "rx2"), required=True)
    args.add_argument("--prefix", type=int, help="only check this many positions, without validating session close")
    opts = args.parse_args()
    ctx = acc.limits(opts.runs, opts.case, opts.schedule)
    with ref.reference(opts.reference, ctx[0]) as raw:
        checked = audit(raw, opts.case, opts.backend, ctx, opts.session, opts.origin_sha256, opts.suite,
                        opts.peer, opts.peer_origin_sha256, opts.prefix)
    sys.stdout.buffer.write(ref.encode(checked))


if __name__ == "__main__":
    main()
