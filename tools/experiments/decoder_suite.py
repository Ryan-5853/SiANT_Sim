#!/usr/bin/env python3
"""Check forced, greedy and Timing runs of locked SmolLM2 images (three precisions by default)."""
import argparse
from contextlib import contextmanager
import csv
import ctypes
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"tools/models"), str(Path(__file__).resolve().parent)]
from siant_image import REVISION, WEIGHTS, canonical, load_manifest, read_json, require

COUNTERS = ["past", "batch_count", "macs", "gemv_calls", "sim_time_ns", "ttft_ns",
            "tokens_per_second", "request_frames", "response_frames", "command_bytes",
            "control_bytes", "host_ddr_read_bytes", "ddr_read_bytes", "ddr_write_bytes",
            "data_read_bytes", "data_write_bytes", "kv_read_bytes", "kv_write_bytes",
            "ddr_busy_ns", "ddr_wait_ns", "cpu_busy_ns", "dma_busy_ns", "ddr_allocated_bytes"]


def ledger(path):
    digest = hashlib.sha256()
    n = 0
    with path.open("rb") as stream:
        while block := stream.read(4 << 20):
            n += block.count(b"\n")
            digest.update(block)
    return n, digest.hexdigest()


def check_pair(full, timing):
    require(full["generated_ids"] == timing["replayed_ids"] and not timing["generated_ids"],
            "replay trajectory")
    require(full["input_ids"] == timing["input_ids"] and full["ledger_sha256"] == timing["ledger_sha256"],
            "replay input or frame mismatch")
    if "workload_sha256" in full or "workload_sha256" in timing:
        for key in ("workload", "workload_sha256", "plan_sha256", "positions", "batches_bytes", "stop_reason"):
            require(full[key] == timing[key], f"compact replay mismatch: {key}")
    for key in COUNTERS:
        require(full[key] == timing[key], f"Timing mismatch: {key}")


def content_sha256(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            value.update(block)
    return value.hexdigest()


def compact_run(run, ex, hardware, manifest, summary):
    # The 512-position verifier imports COUNTERS from this module.
    from context_limit import coverage, generation

    plan = read_json((run/"plan.json").read_bytes())
    require(canonical(manifest["experiment"]) == canonical(ex) and
            canonical(manifest["hardware"]) == canonical(hardware) and
            manifest["model"] == plan["model"] and manifest["mode"] == ex["mode"] and
            plan["hardware_id"] == hardware["id"] and plan["workload"] == ex["workload"] and
            summary["id"] == ex["id"] and summary["repetition"] == ex["repetitions"] == 1,
            "compact workload identity")
    require(summary["executed_numeric"] is (ex["mode"] == "full") and
            summary["numeric_checked"] is False and summary["numeric_valid"] is None,
            "unexpected simulator numeric claim")
    n = len(summary["input_ids"])
    coverage(summary, n)
    require(not os.path.lexists(run/"batches.jsonl") and len(plan["positions"]) == n and
            all(plan[k] == summary[k] for k in ("batch_count", "batches_bytes", "batches_sha256",
                                                "ledger", "batches_file", "frame_replayable")) and
            all(plan[k] == summary[k] == ex[k] for k in ("schedule", "norm_policy", "windows_per_node")),
            "compact plan or ledger mismatch")
    keys = ("position", "phase", "input_id", "first_batch", "last_batch",
            "batch_count", "batches_bytes", "batches_sha256")
    for i, (step, planned) in enumerate(zip(summary["positions"], plan["positions"], strict=True)):
        require(step["input_id"] == summary["input_ids"][i] and
                all(step[k] == planned[k] for k in keys), "position or batch digest mismatch")
    if ex["forced_ids"]:
        require(summary["input_ids"] == ex["prompt_ids"] + ex["forced_ids"] and
                not summary["generated_ids"] and not summary["replayed_ids"] and
                summary["stop_reason"] == "prefix_complete" and
                [p["phase"] for p in summary["positions"]] ==
                ["prefill"]*len(ex["prompt_ids"]) + ["forced"]*len(ex["forced_ids"]), "forced prefix")
    else:
        generation(summary, ex["prompt_ids"], ex["max_new_tokens"], ex["replay_ids"] or None)
    # Drop ephemeral filesystem paths and the replay mechanism, keeping the common workload.
    workload = {k: v for k, v in ex.items() if k not in ("model", "hardware", "id", "mode", "replay_ids")}
    workload.update(hardware_sha256=hashlib.sha256(canonical(hardware).encode()).hexdigest(),
                    image_sha256=manifest["model"]["image"]["sha256"])
    return dict(workload=workload, workload_sha256=hashlib.sha256(canonical(workload).encode()).hexdigest(),
                ledger="digest", frame_replayable=False, batches_bytes=summary["batches_bytes"],
                positions=summary["positions"], plan_sha256=content_sha256(run/"plan.json"),
                ordered_bitwise_equal=None)


def compact_reference(run, ex, summary, image_digest, check):
    for name in ("manifest", "summary", "validation-summary", "validation"):
        require(check[name.replace("-", "_")+"_sha256"] == content_sha256(run/(name+".json")),
                "unbound reference: "+name)
    require(check["image_sha256"] == image_digest and check["revision"] == REVISION and
            all(check[k] == ex[k] for k in ("id", "precision", "prompt_ids", "forced_ids", "max_new_tokens",
                                              "mode", "workload")) and
            all(check[k] == summary[k] for k in ("input_ids", "generated_ids", "repetition")) and
            check["reference"] == "siant-numpy-ordered-binary32-v1" and check["measured_hardware"] is False,
            "reference workload mismatch")
    require(check["numeric_checked"] is check["numeric_valid"] is True and check["first_mismatch"] is None and
            check["elements"] == summary["past"]*147072 and len(check["positions"]) == summary["past"],
            "reference coverage")
    require(check["differing_binary32"] == check["max_abs_error"] == 0,
            "ordered comparison within tolerance but not bitwise equal")
    for i, pos in enumerate(check["positions"]):
        require(pos["position"] == i and pos["input_id"] == summary["input_ids"][i] and
                pos["elements"] == 147072 and pos["numeric_valid"] is True and
                pos["first_mismatch"] is None and pos["differing_binary32"] == 0 and
                all(error == 0 for error in pos["max_abs_by_field"].values()) and
                pos["greedy"] == pos["reference_greedy"], "position-level ordered comparison")
    start = len(ex["prompt_ids"]) - 1
    if ex["max_new_tokens"]:
        require(check["generated_ids"] == [p["greedy"]["id"] for p in check["positions"][start:]],
                "sampled top-1 mismatch")
    return dict(ordered_bitwise_equal=True, reference=check["reference"],
                implementation_version=check["implementation_version"], validation_sha256=check["validation_sha256"],
                atol=check["atol"], rtol=check["rtol"],
                top1=[p["reference_greedy"] for p in check["positions"]])


class CompactCommands:
    """One private session per command, including siant-sim's nested engine."""
    cancelled = 0

    def cancel(self, signum, frame):
        if not self.cancelled:
            self.cancelled = signum

    def check(self):
        if self.cancelled:
            raise SystemExit(128+self.cancelled)

    @staticmethod
    def drain(child):
        # waitpid(-pgid) can only see our own children in this group. A zero
        # result proves a live member, whose PID remains reserved until reaped.
        while True:
            try:
                pid, status = os.waitpid(-child.pid, os.WNOHANG)
            except ChildProcessError:
                return True
            if not pid:
                return False
            if pid == child.pid:
                child.returncode = os.waitstatus_to_exitcode(status)

    def stop(self, child):
        for signum in (signal.SIGTERM, signal.SIGKILL):
            if self.drain(child):
                break
            try:
                os.killpg(child.pid, signum)
            except ProcessLookupError:
                pass
            except OSError as exc:
                print(f"compact group {child.pid}: cleanup unconfirmed ({exc})", file=sys.stderr)
                return
            deadline = time.monotonic()+1
            while time.monotonic() < deadline and not self.drain(child):
                time.sleep(.02)
        if not self.drain(child) or child.returncode is None:
            print(f"compact group {child.pid}: cleanup unconfirmed", file=sys.stderr)

    def run(self, command, *, timeout):
        # Handlers only latch cancellation. Never interrupt Popen before we
        # know the session ID, or interrupt the cleanup that follows.
        self.check()
        child = subprocess.Popen(command, start_new_session=True)
        try:
            deadline = time.monotonic()+timeout
            while child.poll() is None:
                self.check()
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command, timeout)
                time.sleep(.03)
            self.check()
            if child.returncode:
                raise subprocess.CalledProcessError(child.returncode, command)
        except BaseException:
            self.stop(child)
            raise


@contextmanager
def compact_session():
    # Adopt the engine when its launcher exits first. Restore the caller's
    # settings; never wait for an unrelated child or signal the caller's group.
    require(sys.platform == "linux" and signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL,
            "compact mode requires Linux with normal child reaping")
    libc = ctypes.CDLL(None, use_errno=True)
    require(hasattr(libc, "renameat2"), "compact publication requires renameat2")
    # PR_GET_CHILD_SUBREAPER / PR_SET_CHILD_SUBREAPER
    prior = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(prior), 0, 0, 0) or libc.prctl(36, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "cannot enable child subreaper")
    commands = CompactCommands()
    handlers = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, commands.cancel)
        yield commands
    finally:
        libc.prctl(36, prior.value, 0, 0, 0)
        for sig, old in handlers.items():
            signal.signal(sig, old)
        commands.check()


def publish(source, target):
    # Linux renameat2(AT_FDCWD, ..., AT_FDCWD, ..., RENAME_NOREPLACE).
    if ctypes.CDLL(None, use_errno=True).renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def checked(args, command, *, timeout):
    if args.compact:
        args.commands.run(command, timeout=timeout)
    else:
        subprocess.run(command, check=True, timeout=timeout)


def invoke(args, base, precision, mode, replay):
    if args.compact:
        # Release even the numeric validation vectors before the next invocation.
        with TemporaryDirectory(dir=args.output, prefix="case-") as directory:
            return execute(args, base, precision, mode, replay, Path(directory))
    return execute(args, base, precision, mode, replay, args.output)


def execute(args, base, precision, mode, replay, directory):
    key = precision+"-"+mode
    work = directory/key
    work.mkdir()
    model = args.images/precision/"manifest.json"
    source = load_manifest(model, verify_image=False)
    ex = dict(base, id="smollm2-"+key, precision=precision,
              model=os.path.relpath(model, work), hardware=os.path.relpath(args.hardware, work),
              replay_ids=replay, mode="timing" if mode == "replay" else "full")
    if mode != "forced":
        ex.update(forced_ids=[], max_new_tokens=4)
    if args.compact:
        ex.update(ledger="digest", trace=False, schedule="row-sharded", windows_per_node=1, norm_policy="stream")
    exp = work/"experiment.json"
    exp.write_text(json.dumps(ex, indent=2)+"\n", encoding="utf-8")
    run = work/"run"
    checked(args, [args.simulator, "--experiment", exp, "--output", run], timeout=1800)
    summary = read_json((run/"summary.json").read_bytes())
    manifest = read_json((run/"manifest.json").read_bytes())
    require(manifest["model"]["revision"] == REVISION and summary["precision"] == precision and
            summary["mode"] == ex["mode"] and summary["status"] == "OK", f"{key}: run identity")
    require(manifest["model"]["converter"] == source["converter"] and
            manifest["model"]["image"] == source["image"], "execution not bound to the supplied image")
    require(summary["node_count"] == 4 and summary["past"] == len(summary["input_ids"]), "session")
    require(summary["kv_write_bytes"] == summary["past"]*46080, "KV accounting")
    require(summary["host_ddr_read_bytes"] == summary["past"]*196608, "logit read")
    if args.compact:
        evidence = compact_run(run, ex, read_json(args.hardware.read_bytes()), manifest, summary)
        sha = summary["batches_sha256"]
    else:
        count, sha = ledger(run/"batches.jsonl")
        require(count == summary["batch_count"] > 0, "ledger count")
    row = {k: summary[k] for k in COUNTERS}
    row.update(key=key, precision=precision, mode=mode, image_bytes=WEIGHTS[precision],
               build=manifest["build"], ledger_sha256=sha, numeric_checked=False, numeric_valid=None,
               converter=source["converter"], image_sha256=source["image"]["sha256"],
               input_ids=summary["input_ids"], generated_ids=summary["generated_ids"],
               replayed_ids=summary["replayed_ids"], stop_reason=summary["stop_reason"])
    if args.compact:
        row.update(evidence)
    if mode == "replay":
        require(not summary["executed_numeric"] and summary["numeric_valid"] is None, "Timing metadata")
    else:
        checked(args, [sys.executable, "-B", ROOT/"tools/reference/smollm2_cpu.py",
                       "--model", model, "--run", run], timeout=900)
        check = read_json((run/"reference-check.json").read_bytes())
        require(check["numeric_valid"] and check["elements"] == 147072*summary["past"],
                "reference coverage")
        if args.compact:
            row.update(compact_reference(run, ex, summary, source["image"]["sha256"], check))
        row.update(numeric_checked=True, numeric_valid=True, max_abs_error=check["max_abs_error"],
                   differing_binary32=check["differing_binary32"], elements=check["elements"])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulator", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--hardware", type=Path, default=ROOT/"configs/hardware/lab-4.json")
    parser.add_argument("--output", type=Path, required=True, help="new directory (full ledgers need 4 GiB)")
    parser.add_argument("--compact", action="store_true",
                        help="save digests only and require bitwise equality to ordered CPU arithmetic")
    parser.add_argument("--precisions", nargs="+", choices=tuple(WEIGHTS), default=("w8a8", "f32", "w4a8"))
    args = parser.parse_args()
    require(len(set(args.precisions)) == len(args.precisions), "repeated precision")
    args.simulator = args.simulator.resolve()
    if not args.compact:
        args.output.mkdir(parents=True)
        return suite_run(args)
    target = args.output.absolute()
    require(not os.path.lexists(target), "output must be a new directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    with compact_session() as args.commands, TemporaryDirectory(dir=target.parent, prefix=".siant-suite-") as scratch:
        args.output = Path(scratch)/"results"
        args.output.mkdir()
        suite_run(args)
        require(not os.path.lexists(target), "output already exists")
        args.commands.check()
        publish(args.output, target)


def suite_run(args):
    rows = []
    for precision in args.precisions:
        base = read_json((ROOT/f"configs/experiments/p5-smollm2-{precision}.json").read_bytes())
        require(base["prompt_ids"] == [504, 3575, 282, 4649, 314] and base["forced_ids"] == [7042, 30],
                "unexpected token fixture")
        forced = invoke(args, base, precision, "forced", [])
        greedy = invoke(args, base, precision, "greedy", [])
        timing = invoke(args, base, precision, "replay", greedy["generated_ids"])
        check_pair(greedy, timing)
        rows.extend((forced, greedy, timing))
        print(f"{precision} generation and replay share {greedy['batch_count']} identical batches", flush=True)
    require(len({canonical(r["build"]) for r in rows}) == 1, "inconsistent builds")
    suite = dict(schema_version=1, revision=REVISION, measured_hardware=False, replay_identical=True,
                 independently_checked=sum(r.get("elements", 0) for r in rows), results=rows)
    if args.compact:
        suite.update(ledger="digest", frame_replayable=False, ordered_bitwise_equal=True,
                     native_f32_checked=False, native_f32_valid=None,
                     ordered_reference_sha256=content_sha256(ROOT/"tools/reference/smollm2_cpu.py"))
    (args.output/"suite.json").write_text(canonical(suite)+"\n", encoding="utf-8")
    with (args.output/"metrics.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, ["precision", "mode", "image_bytes", "converter", "image_sha256",
                                         *COUNTERS, "numeric_checked",
                                         "numeric_valid", "elements", "differing_binary32", "max_abs_error"],
                                extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
