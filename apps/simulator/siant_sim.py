#!/usr/bin/env python3
"""Offline configuration and archive front end for the C++20 simulator."""

import argparse
import json
import platform
import subprocess
import sys
from functools import partial
from pathlib import Path

U32 = (1 << 32) - 1
U64 = (1 << 64) - 1
TINY = ("tiny-zero", "tiny-dense")
REAL = ("decoder", "smollm2-135m")
ADJUSTABLE = {
    18: (0,), 19: (0,), 32: (1, 2), 33: (1, 2), 34: (1, 2), 35: (1, 3),
    36: (1,), 37: (1,), 38: (1,), 39: (1,), 40: (1,), 41: (1,), 42: (2,),
    43: (2, 3), 44: (1,), 45: (1,), 46: (4,),
}
BUILD = {"version": "@PROJECT_VERSION@", "revision": "@SIANT_REVISION@",
         "compiler": "@CMAKE_CXX_COMPILER_ID@ @CMAKE_CXX_COMPILER_VERSION@",
         "type": "@CMAKE_BUILD_TYPE@", "platform": platform.system(),
         "architecture": platform.machine(), "python": platform.python_version()}


class ConfigError(ValueError):
    pass


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ConfigError(f"duplicate key {key!r}")
        obj[key] = value
    return obj


def reject_constant(value):
    raise ConfigError(f"non-JSON number {value!r}")


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique,
                          parse_constant=reject_constant)
    except (OSError, ValueError, RecursionError) as error:
        raise ConfigError(f"{path}: {error}") from error


def fields(obj, loc, required, optional=()):
    if type(obj) is not dict:
        raise ConfigError(f"{loc}: expected an object")
    problems = [f"missing {key}" for key in sorted(set(required) - obj.keys())]
    problems += [f"unknown {key}" for key in sorted(obj.keys() - set(required) - set(optional))]
    if problems:
        raise ConfigError(f"{loc}: {', '.join(problems)}")


def integer(value, loc, low=1, high=U32):
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{loc}: expected an integer in [{low}, {high}]")


def boolean(value, loc):
    if type(value) is not bool:
        raise ConfigError(f"{loc}: expected a boolean")


def string(value, loc, choices=None):
    if type(value) is not str or not value.strip() or "\x00" in value:
        raise ConfigError(f"{loc}: expected a non-empty string")
    try:
        value.encode("utf-8")
    except UnicodeError as error:
        raise ConfigError(f"{loc}: invalid Unicode") from error
    if choices is not None and value not in choices:
        raise ConfigError(f"{loc}: expected one of {choices}, got {value!r}")


def experiment(path):
    ex = load(path)
    cluster = type(ex) is dict and ex.get("workload") == "gemv-4096-w8a8"
    tiny = type(ex) is dict and ex.get("workload") in TINY
    real = type(ex) is dict and ex.get("workload") in REAL
    extra = ("precision", "kv_block", "tile_rows", "prompt_ids", "forced_ids",
             "replay_ids", "max_new_tokens", "eos_id", "schedule", "windows_per_node", "norm_policy")
    if real:
        extra += ("context", "sampling", "ledger")
    fields(ex, path, ("schema_version", "id", "hardware", "workload", "mode", "seed",
                      "repetitions", "timeout_ns", "max_retries", "trace",
                      *(("model",) if real else ())),
           ("rows", "schedule", "replan") if cluster else extra if tiny or real else ())
    string(ex["schema_version"], f"{path}.schema_version", ("0.1",))
    string(ex["id"], f"{path}.id")
    string(ex["hardware"], f"{path}.hardware")
    string(ex["workload"], f"{path}.workload", ("fill32", "gemv-2x3", "gemv-4096-w8a8", *TINY, *REAL))
    if cluster:
        integer(ex.setdefault("rows", 4096), f"{path}.rows")
        if ex["rows"] not in (4096, 4099):
            raise ConfigError(f"{path}.rows: W8A8 supports 4096 or 4099")
        string(ex.setdefault("schedule", "pipeline"), f"{path}.schedule", ("pipeline", "serial"))
        boolean(ex.setdefault("replan", False), f"{path}.replan")
    string(ex["mode"], f"{path}.mode", ("functional", "timing", "full"))
    integer(ex["seed"], f"{path}.seed", 0, U64)
    integer(ex["repetitions"], f"{path}.repetitions")
    integer(ex["timeout_ns"], f"{path}.timeout_ns", 1, U64)
    integer(ex["max_retries"], f"{path}.max_retries", 0)
    boolean(ex["trace"], f"{path}.trace")
    if tiny:
        language_options(ex, path, 16, 64)
    if real:
        string(ex["model"], f"{path}.model")
        if "ledger" in ex:
            string(ex["ledger"], f"{path}.ledger", ("full", "digest"))
        integer(ex.setdefault("context", 512), f"{path}.context", 512, 512)
        string(ex.setdefault("sampling", "greedy"), f"{path}.sampling", ("greedy",))
        ex.setdefault("kv_block", 128)
        ex.setdefault("tile_rows", 128)
        ex.setdefault("eos_id", 0)
        language_options(ex, path, 512, 49152)
    return ex


def language_options(ex, path, context, vocabulary):
    string(ex.setdefault("norm_policy", "stream"), f"{path}.norm_policy",
           ("stream", "distributed", "resident"))
    string(ex.setdefault("schedule", "row-sharded"), f"{path}.schedule",
           ("serial", "row-sharded", "batched", "pipeline", "paired"))
    windows = 2 if ex["schedule"] in ("batched", "pipeline", "paired") else 1
    integer(ex.setdefault("windows_per_node", windows), f"{path}.windows_per_node", 1, windows)
    string(ex.setdefault("precision", "f32"), f"{path}.precision", ("f32", "w8a8", "w4a8"))
    integer(ex.setdefault("kv_block", 2), f"{path}.kv_block", 1, context)
    integer(ex.setdefault("tile_rows", 16), f"{path}.tile_rows")
    integer(ex.setdefault("max_new_tokens", 0), f"{path}.max_new_tokens", 0, context)
    if "eos_id" in ex:
        integer(ex["eos_id"], f"{path}.eos_id", 0, vocabulary - 1)
    for key in ("prompt_ids", "forced_ids", "replay_ids"):
        ids = ex.setdefault(key, [])
        if type(ids) is not list or (key == "prompt_ids" and not ids):
            raise ConfigError(f"{path}.{key}: expected a token list and a non-empty prompt")
        for i, value in enumerate(ids):
            integer(value, f"{path}.{key}[{i}]", 0, vocabulary - 1)
    n = ex["max_new_tokens"]
    if len(ex["prompt_ids"]) + len(ex["forced_ids"]) + max(0, n - 1) > context:
        raise ConfigError(f"{path}: position count exceeds context {context}")
    replay, eos = ex["replay_ids"], ex.get("eos_id")
    if ex["mode"] == "timing" or replay:
        ended = replay and replay[-1] == eos
        if len(replay) > n or (len(replay) < n and not ended) or eos in replay[:-1]:
            raise ConfigError(f"{path}.replay_ids: replay must end at EOS or max_new_tokens")


def shared_resources(hw, path, workload):
    """The GEMV plans have one MDMA per node and share one DDR and control server."""
    gemv = workload != "fill32"
    if gemv:
        for key in ("fabric", "ddr", "data", "control"):
            if key not in hw:
                raise ConfigError(f"{path}: missing {key} for {workload}")
    if "fabric" in hw:
        fields(hw["fabric"], f"{path}.fabric", ("window_count", "window_bytes"))
        for key, value in hw["fabric"].items():
            integer(value, f"{path}.fabric.{key}")
    for lane in ("data", "control", "ddr"):
        if lane not in hw:
            continue
        group = hw[lane]
        counter = "channels_per_node" if lane == "data" else "servers"
        required = ["bandwidth_Bps", "setup_ns", "turnaround_ns", counter]
        if lane == "ddr":
            required.append("capacity_bytes")
        fields(group, f"{path}.{lane}", required)
        for key, value in group.items():
            low = 0 if key.endswith("_ns") else 1
            high = U32 if key in (counter, "bandwidth_Bps") else U64
            integer(value, f"{path}.{lane}.{key}", low, 1 if gemv and key == counter else high)
    if "scheduler" in hw:
        fields(hw["scheduler"], f"{path}.scheduler", ("policy",))
        string(hw["scheduler"]["policy"], f"{path}.scheduler.policy", ("ready-fifo",))
    if "host" in hw:
        fields(hw["host"], f"{path}.host", ("dispatch_ns",))
        maximum = 1_000_000_000 if workload in ("gemv-4096-w8a8", *TINY, *REAL) else 0
        integer(hw["host"]["dispatch_ns"], f"{path}.host.dispatch_ns", 0, maximum)


def cpu_coefficients(path, hw, manifest):
    """Validate an external table before scheduling even the initial probe."""
    cost = hw["cost"]
    loc = f"{path}.cost"
    if type(cost) is dict and cost.get("profile") == "external-v0.1":
        fields(cost, loc, ("profile", "file"))
        string(cost["file"], f"{loc}.file")
    else:
        fields(cost, loc, ("profile", "dispatch_cycles"))
        string(cost["profile"], f"{loc}.profile", ("synthetic-v0.1",))
        integer(cost["dispatch_cycles"], f"{loc}.dispatch_cycles")
        return str(cost["dispatch_cycles"])

    ref = Path(cost["file"])
    path = path.parent / ref
    if ref.is_absolute():
        cost["file"] = ref.name
    if not path.is_file():
        raise ConfigError(f"{loc}.file: expected a regular CPU cost file")
    profile = load(path)
    pool_fields = ("axi_cycles_per_byte_ppm", "dtcm_cycles_per_byte_ppm")
    fields(profile, path, ("schema_version", "id", "source", "provenance",
                           "dispatch_cycles", *pool_fields, "ops"))
    string(profile["schema_version"], f"{path}.schema_version", ("0.1",))
    string(profile["source"], f"{path}.source", ("synthetic", "fitted"))
    for key in ("id", "provenance"):
        string(profile[key], f"{path}.{key}")
    integer(profile["dispatch_cycles"], f"{path}.dispatch_cycles")
    for key in pool_fields:
        integer(profile[key], f"{path}.{key}", 1, 100_000_000)
    entries = profile["ops"]
    if type(entries) is not list:
        raise ConfigError(f"{path}.ops: expected an array")
    values = [profile["dispatch_cycles"], *(profile[k] for k in pool_fields)]
    inherited = {(code, fmt) for code, formats in ADJUSTABLE.items() for fmt in formats}
    for i, row in enumerate(entries):
        at = f"{path}.ops[{i}]"
        fields(row, at, ("op", "fmt", "scale_ppm", "extra_cycles"))
        integer(row["op"], at + ".op", 0, 255)
        integer(row["fmt"], at + ".fmt", 0, 255)
        integer(row["scale_ppm"], at + ".scale_ppm", 1, 100_000_000)
        integer(row["extra_cycles"], at + ".extra_cycles", 0)
        pair = row["op"], row["fmt"]
        if pair not in inherited:
            raise ConfigError(f"{at}: duplicate or unsupported op/fmt {pair}")
        inherited.remove(pair)
        values.extend((*pair, row["scale_ppm"], row["extra_cycles"]))
    manifest["cost_profile"] = profile
    manifest["cost_defaults"] = dict(profile="synthetic-v0.1", scale_ppm=1_000_000,
        extra_cycles=0, ops=[dict(op=o, fmt=f) for o, f in sorted(inherited)])
    manifest["source"]["cpu"] = profile["source"]
    return ",".join(map(str, values))


def hardware(path, workload):
    hw = load(path)
    gemv = workload == "gemv-2x3"
    cluster = workload in ("gemv-4096-w8a8", *TINY, *REAL)
    fields(hw, path, ("schema_version", "isa_version", "id", "node_count", "mcu",
                      "command", "cost"), ("fabric", "data", "control", "ddr", "scheduler", "host"))
    for key in ("schema_version", "isa_version"):
        string(hw[key], f"{path}.{key}", ("0.1",))
    string(hw["id"], f"{path}.id")
    integer(hw["node_count"], f"{path}.node_count", 1, 8 if cluster else 1)
    if cluster and hw["node_count"] not in (1, 2, 4, 8):
        raise ConfigError(f"{path}.node_count: {workload} supports 1, 2, 4 or 8")
    mcu = hw["mcu"]
    loc = f"{path}.mcu"
    fields(mcu, loc, ("device", "clock_hz", "vos", "boost", "tcm_axi_shared",
                      "axi_pool_bytes", "dtcm_pool_bytes", "dma_alignment_bytes"))
    string(mcu["device"], f"{loc}.device", ("STM32H723",))
    string(mcu["vos"], f"{loc}.vos", ("VOS0",))
    boolean(mcu["boost"], f"{loc}.boost")
    integer(mcu["clock_hz"], f"{loc}.clock_hz", 1, 550000000 if mcu["boost"] else 520000000)
    string(mcu["tcm_axi_shared"], f"{loc}.tcm_axi_shared", ("00", "01", "10", "11"))
    # 64 KiB AXI and 32 KiB DTCM are already reserved for firmware.
    axi_limit = (4 - int(mcu["tcm_axi_shared"], 2)) * 65536
    integer(mcu["axi_pool_bytes"], f"{loc}.axi_pool_bytes", 32, axi_limit)
    integer(mcu["dtcm_pool_bytes"], f"{loc}.dtcm_pool_bytes", 1, 98304)
    integer(mcu["dma_alignment_bytes"], f"{loc}.dma_alignment_bytes", 32, 32)

    command = hw["command"]
    loc = f"{path}.command"
    fields(command, loc, ("baud", "bits_per_byte", "max_records", "event_slots"))
    integer(command["baud"], f"{loc}.baud")
    integer(command["bits_per_byte"], f"{loc}.bits_per_byte", 10, 10)
    integer(command["max_records"], f"{loc}.max_records", 1, 16)
    integer(command["event_slots"], f"{loc}.event_slots", 8, 8)
    shared_resources(hw, path, workload)
    if cluster:
        for key in ("host", "scheduler"):
            if key not in hw:
                raise ConfigError(f"{path}: missing {key} for {workload}")
    if gemv:
        minimum = (("mcu", "axi_pool_bytes", 0x28000 + 32), ("command", "max_records", 4),
                   ("fabric", "window_count", 2), ("fabric", "window_bytes", 24),
                   ("ddr", "capacity_bytes", 0x1200 + 8))
        for section, key, limit in minimum:
            if hw[section][key] < limit:
                raise ConfigError(f"{path}.{section}.{key}: gemv-2x3 requires at least {limit}")
    return hw


def native_arguments(ex, hw, image="-", *, coefficients):
    mcu, cmd = hw["mcu"], hw["command"]
    args = (ex["mode"], mcu["axi_pool_bytes"], mcu["dtcm_pool_bytes"], mcu["clock_hz"],
            cmd["baud"], cmd["bits_per_byte"], coefficients,
            cmd["max_records"], ex["timeout_ns"], ex["max_retries"], int(ex["trace"]),
            ex["workload"])
    if ex["workload"] in ("gemv-2x3", "gemv-4096-w8a8", *TINY, *REAL):
        args += (hw["ddr"]["capacity_bytes"], hw["fabric"]["window_count"],
                 hw["fabric"]["window_bytes"])
        for lane in ("data", "ddr", "control"):
            args += tuple(hw[lane][key] for key in ("bandwidth_Bps", "setup_ns", "turnaround_ns"))
    if ex["workload"] == "gemv-4096-w8a8":
        args += (hw["node_count"], ex["rows"], int(ex["schedule"] == "pipeline"), int(ex["replan"]))
    if ex["workload"] in (*TINY, *REAL):
        def ids(key):
            return ",".join(map(str, ex[key])) or "-"
        args += (hw["node_count"], ex["kv_block"], ex["tile_rows"], ex["precision"],
                 ids("prompt_ids"), ids("forced_ids"), ex["max_new_tokens"],
                 ids("replay_ids"), ex.get("eos_id", "-"), image, ex["schedule"],
                 ex["windows_per_node"], ex["norm_policy"])
    if hw.get("host", {}).get("dispatch_ns"):
        args += (hw["host"]["dispatch_ns"],)
    engine = Path(__file__).resolve().with_name("siant-sim-engine")
    return [engine, *map(str, args)]


def simulate(ex, hw, command):
    process = subprocess.run(command(ex, hw), capture_output=True, text=True)
    if process.returncode == 2:
        raise ConfigError(process.stderr.strip())
    if process.returncode not in (0, 3, 4):
        raise RuntimeError(process.stderr.strip() or f"simulator exit {process.returncode}")
    return process.returncode, json.loads(process.stdout)


def totals(result):
    batches = result["batches"]
    for key in ("request_frames", "response_frames", "request_bytes", "response_bytes",
                "instructions", "data_read_bytes", "data_write_bytes", "ddr_read_bytes",
                "ddr_write_bytes", "macs"):
        result[key] = sum(tx[key] for tx in batches)
    for prefix, flag in (("mcu", 0), ("control", 0x80)):
        for key in ("request_bytes", "response_bytes", "request_frames", "response_frames", "instructions"):
            result[f"{prefix}_{key}"] = sum(tx[key] for tx in batches if tx["endpoint"] & 0x80 == flag)
    result["command_bytes"] = result["mcu_request_bytes"] + result["mcu_response_bytes"]
    result["ddr_read_bytes"] += result.get("host_ddr_read_bytes", 0)
    result["control_bytes"] = result["control_request_bytes"] + result["control_response_bytes"]
    last = next((tx for tx in batches if tx["batch"] == result.get("failed_batch")),
                batches[-1] if batches else {})
    result["failed_index"] = last.get("failed_index")
    result["detail"] = last.get("detail")


def save(path, value):
    # Create exclusively so concurrent invocations cannot overwrite a run.
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, indent=2, sort_keys=True, ensure_ascii=False)
        file.write("\n")


def execute(args):
    directory = args.output
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        print(f"{directory}: expected a new or empty output directory", file=sys.stderr)
        return 2
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {"schema_version": "0.1", "build": BUILD,
                "units": {"time": "ns", "clock": "Hz", "storage": "B", "cpu": "cycles"},
                "source": {"cpu": "synthetic", "command": "synthetic",
                           "data": "synthetic", "control": "synthetic", "ddr": "synthetic",
                           "memory_limits": "STM32H723 with firmware reserves",
                           "measured_hardware": False},
                "measurement": "first workload bit through drain, excluding setup, probe and RESET"}
    try:
        ex = experiment(args.experiment)
        ref = Path(ex["hardware"])
        hw = hardware(args.experiment.parent / ref, ex["workload"])
        coefficients = cpu_coefficients(args.experiment.parent / ref, hw, manifest)
        command = partial(native_arguments, coefficients=coefficients)
        manifest.update({"experiment": dict(ex, hardware=ref.name if ref.is_absolute() else str(ref)),
                         "hardware": hw, "mode": ex["mode"]})
        if ex["workload"] in REAL:
            from siant_decoder import run_decoder
            model = Path(ex["model"])
            if model.is_absolute():
                manifest["experiment"]["model"] = model.name
            try:
                return run_decoder(directory, args.experiment.parent / model, manifest,
                                   command, save)
            except ValueError as error:
                raise ConfigError(str(error)) from error
        language = ex["workload"] in TINY
        if not language:
            save(directory / "manifest.json", manifest)
        runs = []
        validations = []
        chrome = []
        result_code = 0
        for index in range(1, ex["repetitions"] + 1):
            result_code, result = simulate(ex, hw, command)
            if language:
                from siant_language import unpack
                model, steps = unpack(result)
                if index == 1:
                    manifest.update(model=model,
                        measurement="device and shared DDR through logits read, synthetic host sampling 0 ns")
                    save(directory / "manifest.json", manifest)
            events = result.pop("events")
            if "plan" in result:
                raw_plan = result.pop("plan")
                if index == 1:
                    raw_plan.update({"isa_version": hw["isa_version"], "hardware_id": hw["id"]})
                    if ex["workload"] == "gemv-4096-w8a8":
                        from siant_profile import describe_plan
                        describe_plan(raw_plan, result["nodes"])
                    save(directory / "plan.json", raw_plan)
                totals(result)
                if ex["workload"] == "gemv-4096-w8a8" or language:
                    from siant_profile import summarize
                    chrome.extend(summarize(result, events, raw_plan, index, ex["trace"]))
                if language:
                    from siant_reference import validate
                    report = validate(model, steps, result, raw_plan, ex["mode"] != "timing")
                    report.update(repetition=index, id=ex["id"], precision=ex["precision"])
                    validations.append(report)
                    if result["status"] == "MISMATCH":
                        result_code = 4
            result.update({"id": ex["id"], "mode": ex["mode"], "repetition": index})
            runs.append(result)
            if ex["trace"]:
                if result_code and ex["workload"] in ("fill32", "gemv-2x3"):
                    from siant_profile import clip_service
                    for event in events:
                        clip_service(event, result["sim_time_ns"])
                with (directory / "events.jsonl").open("x" if index == 1 else "a",
                                                       encoding="utf-8") as trace:
                    for event in events:
                        trace.write(json.dumps(dict(event, repetition=index), sort_keys=True) + "\n")
            if result_code:
                print(f"{ex['id']}: {result['stage']} {result['status']}", file=sys.stderr)
                break
        summary = runs[-1] if ex["repetitions"] == 1 else dict(runs[-1], repetitions=runs)
        save(directory / "result.json", summary)
        if language:
            from siant_language import compact, compact_validation
            report = validations[-1] if ex["repetitions"] == 1 else dict(
                validations[-1], repetitions=validations)
            save(directory / "validation.json", report)
            save(directory / "validation-summary.json", compact_validation(report))
            save(directory / "summary.json", compact(summary))
        if ex["trace"] and (ex["workload"] == "gemv-4096-w8a8" or language):
            save(directory / "trace.json", {"displayTimeUnit": "ns", "traceEvents": chrome})
        print(f"{ex['id']} {ex['mode']} {summary['status']} {summary['sim_time_ns']} ns")
        return result_code
    except ConfigError as error:
        if not (directory / "manifest.json").exists():
            save(directory / "manifest.json", manifest)
        save(directory / "result.json", {"status": "CONFIG", "error": str(error)})
        print(error, file=sys.stderr)
        return 2


def main():
    parser = argparse.ArgumentParser(description="SiANT-Sim offline fill32, GEMV, Tiny and SmolLM2 decoder",
                                     allow_abbrev=False)
    parser.add_argument("--experiment", type=Path, required=True, help="experiment JSON")
    parser.add_argument("--output", type=Path, required=True, help="new or empty output directory")
    args = parser.parse_args()
    try:
        return execute(args)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"siant-sim: {error}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
