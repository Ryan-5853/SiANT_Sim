#!/usr/bin/env python3
"""Export a local Git revision, run Linux CTest offline, and reconcile the test inventory."""
import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import time
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PRESETS = ("debug", "release", "offline", "cross", "sanitize")


def require(cond, detail):
    if not cond:
        raise ValueError(detail)


def emit(path, doc):
    with path.open("x", encoding="utf-8") as out:
        json.dump(doc, out, indent=2, allow_nan=False)
        out.write("\n")


def digest(path):
    with path.open("rb") as file:
        sha = hashlib.sha256()
        for part in iter(lambda: file.read(1 << 20), b""):
            sha.update(part)
    return sha.hexdigest()


def verify_pairs(settings):
    """Several browser tests deliberately compare old and current CubeMX reports."""
    paths = {k.removeprefix("SIANT_WEBUI_"): Path(v) for k, v in settings.items() if k.startswith("SIANT_WEBUI_")}
    if "CUBES" in paths:
        expected = paths["CUBES"]/"hal-command-rx0/SiANT_H723ZE/SiANT_H723ZE.ioc"
        require("CUBE_IOC" in paths and digest(paths["CUBE_IOC"]) == digest(expected),
                "CUBE_IOC must be the byte-exact RX0 project IOC from CUBES")
    for suffix in ("", "_ALT"):
        clock = "CLOCKS"+suffix
        suite = "SUITE"+suffix
        if clock in paths:
            info = json.loads(paths[clock].read_bytes())
            require(suite in paths and info["acceptance_sha256"] == digest(paths[suite]/"acceptance.json"),
                    f"{clock} is not bound to {suite}")


def assets(root, profile):
    """Map known CMake and WebUI inputs to one local lab. Never run an installation step here."""
    cfg = json.loads(profile.read_bytes())
    require(set(cfg) == {"cmake", "web"}, "expected cmake and web inputs")
    values = {}
    missing = []
    for kind, prefix in (("cmake", "SIANT_"), ("web", "SIANT_WEBUI_")):
        require(isinstance(cfg[kind], dict) and cfg[kind], "empty input table")
        for key, value in cfg[kind].items():
            require(re.fullmatch("[A-Z][A-Z0-9_]*", key) and prefix+key not in values
                    and isinstance(value, str) and value and not Path(value).is_absolute()
                    and ".." not in Path(value).parts and ";" not in value, f"invalid path for {key}")
            path = root/value
            checks = [path]
            if kind == "web" and key == "PAIRED":
                checks = [Path(str(path)+"-smol-4-w8a8")]
                checks.extend(Path(f"{path}-tiny-{n}-{fmt}") for n in (2, 4) for fmt in ("f32", "w8a8", "w4a8"))
            missing.extend(str(p) for p in checks if not p.is_dir() and not p.is_file())
            values[prefix+key] = str(path)
    require(not missing, "missing local assets\n"+"\n".join(missing))
    verify_pairs(values)
    return values


def node_counts(text):
    """Node 18 defaults to TAP, recent Node versions can also print the spec reporter."""
    counters = {}
    marks = set()
    for key in ("tests", "pass", "fail", "skipped", "cancelled", "todo"):
        matches = re.findall(r"(?m)^([#ℹ]) "+key+r" (\d+)[ \t\r]*$", text)
        require(len(matches) == 1, f"missing or repeated Node counter {key}")
        mark, value = matches[0]
        marks.add(mark)
        counters[key] = int(value)
    require(len(marks) == 1, "mixed Node reporter output")
    require(counters["tests"] == counters["pass"] > 0 and
            not any(counters[key] for key in ("fail", "skipped", "cancelled", "todo")),
            f"incomplete Node run {counters}")
    return counters


def reconcile(inventory, report, web):
    names = [row["name"] for row in inventory["tests"]]
    rows = report.findall("testcase")
    require(names and len(set(names)) == len(names) and sorted(names) == sorted(r.get("name") for r in rows),
            "planned and executed CTest names differ")
    require(all(r.get("status") == "run" and not any(r.find(tag) is not None
                for tag in ("skipped", "error", "failure")) for r in rows), "test failed or skipped")
    require(("webui.offline" in names) == web, "unexpected WebUI selection")
    totals = {"ctest_passed": len(rows)}
    if web:
        totals["node"] = node_counts(report.findtext("testcase[@name='webui.offline']/system-out", default=""))
    return totals


class CommandScope:
    """Own only the children of the dedicated, single-threaded Linux CLI process."""
    def __init__(self):
        import ctypes
        # A test or a browser may start its own session. Orphans from these tests
        # must come back to this process before we can discard its private build.
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        self.children = Path("/proc/thread-self/children")
        self.children.read_text()
        self.requested = None
        for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, self.request)

    def request(self, signum, _frame):
        # Never unwind a Popen constructor or interrupt TemporaryDirectory cleanup.
        self.requested = self.requested or signum

    def finish(self):
        """Reap a stopped command, including detached workers adopted as it exits."""
        start = time.monotonic()
        sent = set()
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid:
                sent.discard(pid)
                continue
            elapsed = time.monotonic()-start
            if elapsed > 5:
                raise RuntimeError("test workers still running after cancellation")
            for ident in self.children.read_text().split():
                # Check parentage with waitpid, not a system-wide process search.
                # No other thread reaps this child between the check and signal.
                pid = int(ident)
                try:
                    if os.waitpid(pid, os.WNOHANG)[0]:
                        sent.discard(pid)
                        continue
                    if pid not in sent:
                        os.kill(pid, signal.SIGTERM)
                        sent.add(pid)
                    elif elapsed >= 1:
                        os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, ChildProcessError):
                    continue
            time.sleep(.025)
        if self.requested:
            raise SystemExit(128+self.requested)

    def run(self, command, **kwargs):
        if self.requested:
            self.finish()
        child = subprocess.Popen(command, start_new_session=True, **kwargs)
        try:
            while not self.requested:
                try:
                    return child.wait(timeout=.15)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            # Reap helpers before allowing the next step to use the workspace.
            try:
                self.finish()
            finally:
                child.poll()


def run(args):
    require(sys.platform == "linux", "Linux required")
    preset = args.preset
    ui = preset in ("cross", "offline")
    require(not args.assets or preset == "cross", "--assets needs --preset cross")
    require(not args.inputs or args.assets, "--inputs needs --assets")
    require(not args.rebuild or args.assets, "--rebuild needs explicit lab assets")
    require(1 <= args.jobs <= 32, "jobs must be in 1..32")
    output = args.output.absolute()
    output.mkdir(mode=0o700, parents=True)
    # Retain receipts and failure logs outside the optional scratch area.
    # Only a private, newly created directory is managed by TemporaryDirectory.
    scope = TemporaryDirectory(dir=output, prefix="work-") if args.compact else nullcontext(output)
    manager = getattr(args, "manager", None)
    with scope as work:
        try:
            summary = execute(args, output, Path(work), ui)
        finally:
            if manager is not None:
                manager.finish()
    if manager is not None and manager.requested:
        raise SystemExit(128+manager.requested)
    if args.compact:
        summary["compact"] = True
    emit(output/"acceptance.json", summary)
    print(summary["ctest_passed"], "CTest tests passed,", output/"acceptance.json")


def check_interpreter(inventory):
    """Record the interpreter supplied to CMake, keeping explicit model environments separate."""
    rows = [entry for entry in inventory["tests"] if entry["name"] == "p1.fill"]
    require(len(rows) == 1 and rows[0].get("command"), "p1.fill interpreter missing")
    # Preserve a virtualenv path. Matching the target inode alone would conflate venvs.
    chosen = os.path.abspath(sys.executable)
    require(os.path.abspath(rows[0]["command"][0]) == chosen, "unexpected CTest interpreter")
    return dict(executable=chosen, version=sys.version.split()[0])


def execute(args, output, work, ui):
    preset = args.preset
    src, build, archive = work/"source", work/"build", work/"source.tar"
    src.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SIANT_", "CTEST_"))}
    env.pop("FORCE_COLOR", None)
    env.update(NO_COLOR="1", PYTHONDONTWRITEBYTECODE="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="2",
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", npm_config_offline="true",
               npm_config_audit="false", npm_config_fund="false")

    def step(name, command):
        print(name, flush=True)
        with (output/(name+".log")).open("xb") as log:
            options = dict(cwd=src, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            manager = getattr(args, "manager", None)
            code = (manager.run(command, **options) if manager is not None else
                    subprocess.run(command, **options).returncode)
        require(code == 0, f"{name} failed ({code}), see {output}/{name}.log")

    git = ["git", "-C", str(ROOT)]
    require((ROOT/".git").exists(), "run from a local SiANT Git checkout")
    head = subprocess.check_output([*git, "rev-parse", "--verify", "HEAD^{commit}"], text=True).strip()
    print("Testing committed revision", head, flush=True)
    step("archive", [*git, "archive", "--format=tar", "--output", archive, head])
    step("export", ["tar", "--no-same-owner", "-xf", archive])
    summary = dict(schema_version=1, revision=head, source_sha256=digest(archive), preset=preset,
                   laboratory=bool(args.assets), cubemx_rebuild=args.rebuild, measured_hardware=False,
                   flashed=False, deployable=False)
    flags = ["-DSIANT_REVISION="+head[:12], "-DPython3_EXECUTABLE:FILEPATH="+os.path.abspath(sys.executable)]
    if args.assets:
        default = src/"configs/acceptance/linux-lab.json"
        profile = args.inputs or default
        settings = assets(args.assets.absolute(), profile)
        required = json.loads(default.read_bytes())
        required_keys = {"SIANT_"+key for key in required["cmake"]} | {"SIANT_WEBUI_"+key for key in required["web"]}
        require(settings.keys() == required_keys, "the custom profile must cover the full Linux lab input set")
        summary["inputs_sha256"] = digest(profile)
        flags.extend(["-DSIANT_RELEASE_REVISION:STRING="+head,
                      "-DSIANT_LAB_ASSETS:PATH="+str(args.assets.absolute()),
                      "-DSIANT_LAB_INPUTS:FILEPATH="+str(profile.absolute())])
        flags.append("-DCMAKE_BUILD_TYPE=Release")
        flags.append("-DSIANT_STREAM_PLAN_SHA256=2797ba59470d69fab3128b5a2cb789984bd0b5ec00b663ed1a4c4dac9d323cd6")
        for key, value in settings.items():
            if key.startswith("SIANT_WEBUI_"):
                env[key] = value
            else:
                flags.append("-D"+key+"="+value)
    if preset == "sanitize":
        flags += ["-DCMAKE_CXX_FLAGS=-O1 -fsanitize=address,undefined -fno-omit-frame-pointer -fno-pie "
                  "-funsigned-char -D_GLIBCXX_ASSERTIONS", "-DCMAKE_EXE_LINKER_FLAGS=-fsanitize=address,undefined -no-pie"]
        env.update(ASAN_OPTIONS="detect_leaks=1:halt_on_error=1", UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")
    if ui:
        step("npm", ["npm", "ci", "--prefix", "apps/manager", "--offline", "--ignore-scripts",
                     "--no-audit", "--no-fund"])
    step("configure", ["cmake", "--preset", "debug" if preset == "sanitize" else preset, "-B", build, *flags])
    require("Manually-specified variables were not used" not in (output/"configure.log").read_text(),
            "unused CMake option, check configure.log")
    step("build", ["cmake", "--build", build, "-j", str(args.jobs)])
    cli = ["ctest", "--test-dir", build]
    step("inventory", [*cli, "--show-only=json-v1"])
    tests = json.loads((output/"inventory.log").read_bytes())
    summary["python"] = check_interpreter(tests)
    if args.assets:
        names = {r["name"] for r in tests["tests"]}
        required = {"integration.board_suite", "integration.cubemx_bind", "integration.arm_replay",
                    "integration.cluster_replay_assets", "p5.reference_decoder", "p6.row_image",
                    "p5.channel_images", "p6.qwen_quant_weights", "p6.design_report", "webui.offline",
                    "firmware.routes", "firmware.routes_exact", "firmware.image_audit",
                    "integration.pin_review_suite", "integration.feedback_arm", "integration.service_archive",
                    "integration.feedback_hal_rx0", "integration.feedback_hal_rx2",
                    "integration.feedback_512_guards", "integration.feedback_512_prefix",
                    "firmware.resume", "firmware.resume_mmio", "firmware.steady", "firmware.ospi_reset19", "firmware.ospi_handoff19",
                    "p7.link_trace", "p7.link_ambiguity", "integration.link_trace_archive",
                    "p6.packed_load", "integration.packed_guards", "integration.packed_archive",
                    "integration.packed_replay", "p6.norm_reuse", "integration.norm_guards",
                    "integration.norm_archive", "integration.norm_replay",
                    "p6.stream_timing", "integration.stream_comparison",
                    "p6.stream_timing_evidence", "integration.stream_archive",
                    "firmware.vector_feedback19", "firmware.limit19", "firmware.auto19",
                    "integration.autoboot_limits", "firmware.steady_mmio",
                    "integration.board_sensitivity", "integration.board_sensitivity_archive",
                    "integration.board_sensitivity_independent", "p5.f32_rows", "p5.f32_rows_m7", "integration.feedback_routes_archive",
                    "integration.resume_reference", "integration.resume_accounting", "integration.resume_c",
                    "p5.ordered_ops", "integration.ordered_hooks", "integration.ordered_archive",
                    "integration.irq19", "p6.wave_overlap", "integration.wave_guards",
                    "integration.startup_ui", "p6.ack_samples", "integration.export_interrupt", "integration.f32_witness",
                    "integration.combined_w4_guards", "integration.combined_w4_replay_guards",
                    "integration.combined_w4_archive", "integration.combined_w4_replay",
                    "p6.wave_gap_controls", "integration.wave_gap_guards",
                    "integration.wave_gap_archive", "integration.wave_gap_replay",
                    "integration.wave_archive", "integration.wave_replay",
                    "integration.sequential_guards", "integration.sequential_archive", "integration.sequential_replay",
                    "integration.quality_restore_guards", "integration.quality_restore",
                    "integration.raw_input_guards", "integration.delivery_guards",
                    "integration.generation_archive", "integration.kv_cross_512",
                    "integration.raw_inputs", "integration.lab_review",
                    "integration.rebuild_cleanup", "integration.layer24_guards", "integration.layer24_replay",
                    "integration.generation_replay_guards", "integration.generation_replay",
                    "integration.native_phase_guards", "integration.native_phase_inputs", "integration.native_phases",
                    "integration.sampling_guards", "integration.sampling_history", "integration.sampling_runs",
                    "integration.quality_guards", "integration.quality_archive", "integration.quality_replay",
                    "integration.acceptance_cancel", "integration.offline_review_guards",
                    "integration.release_guards", "p5.kv_cross", "integration.ordered_greedy_guards",
                    "p5.kv_f32", "integration.kv_f32", "integration.ordered_f32_guards",
                    "integration.ordered_greedy_f32", "integration.ordered_greedy_w8a8", "integration.ordered_greedy_w4a8",
                    "p5.layer0_probe", "integration.quant_layer0_guards", "integration.quant_layer0",
                    "p5.attention_all_probe", "integration.quant_attention_all_guards", "integration.quant_attention_all",
                    "p5.attention_probe", "integration.quant_attention_guards", "integration.quant_attention",
                    "p5.quant_probe", "integration.quant_projection_guards", "integration.quant_projection",
                    "integration.qwen_replay_guards", "integration.qwen_resource_guards",
                    "integration.qwen_delivery_guards",
                    "integration.qwen_greedy_guards", "integration.qwen_greedy_w8a8", "integration.qwen_greedy_w4a8",
                    "integration.qwen_resources_w8a8", "integration.qwen_resources_w4a8",
                    "integration.qwen_greedy_replay_w8a8", "integration.qwen_greedy_replay_w4a8",
                    "integration.qwen_staging", "integration.decoder_compact_guards",
                    "integration.decoder_history_guards", "integration.decoder_digest_archive",
                    "integration.decoder_digest_replay",
                    "integration.ordered_replay",
                    "integration.double_archive", "integration.double_replay",
                    "integration.native_report", "integration.native_capture", "integration.native_witness",
                    "firmware.steady_ingress", "integration.generation_review", "integration.flash_range"}
        require(required <= names, f"missing lab tests {sorted(required-names)}")
    xml = output/"ctest.xml"
    step("ctest", [*cli, "--output-on-failure", "--no-tests=error", "--output-junit", xml,
                   "--test-output-size-passed", "1048576", "-j", str(min(2, args.jobs))])
    summary.update(reconcile(tests, ET.parse(xml).getroot(), ui))
    if args.rebuild:
        env["SIANT_WEBUI_REBUILD"] = settings["SIANT_FW_ST_ROOT"]
        step("rebuild", ["node", "--test", "--test-concurrency=1",
                         *["tests/webui/rebuild-"+key+".mjs" for key in ("linux", "browser", "interrupt")]])
        summary["rebuild_tests"] = node_counts((output/"rebuild.log").read_text())
        require(summary["rebuild_tests"]["tests"] == 3, "incomplete CubeMX lab")
    summary["sha256"] = {f.name: digest(f) for f in (xml, *sorted(output.glob("*.log")))}
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--preset", choices=PRESETS, default="debug")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--output", type=Path, required=True, help="new directory for the acceptance report and test logs")
    p.add_argument("--compact", action="store_true",
                   help="discard the temporary export, dependencies and build even on failure, retaining test receipts")
    p.add_argument("--assets", type=Path, help="use the prepared lab layout with cross, includes external binaries")
    p.add_argument("--inputs", type=Path, help="override configs/acceptance/linux-lab.json with a trusted local map")
    p.add_argument("--rebuild", action="store_true", help="also run three serial Linux CubeMX generation tests")
    try:
        args = p.parse_args()
        require(sys.platform == "linux", "Linux required")
        args.manager = CommandScope()
        run(args)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, ET.ParseError, subprocess.SubprocessError) as exc:
        sys.exit(f"acceptance: {exc}")
