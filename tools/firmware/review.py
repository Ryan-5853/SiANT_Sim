"""Offline replay review for native H723 command bundles. Never makes a Host decision."""
import argparse
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from command_plan import OPS, acceptance, need, workload
from config import Invalid, encode, fields, parse_json, publish
from h723 import resolve
from ioc import read_file
from project import vectors
from rehearse import inspect_bundle
from verify import unpack_elf

HERE = Path(__file__).resolve().parent
TESTS = HERE.parents[1] / "tests/firmware"
sys.path.insert(0, str(TESTS))
from test_boot import DIGEST, WHEEL, run_isolated

# External state cannot be inferred from CPU observations or a caller-supplied record.
MISSING = ("actual_uid", "probe_id", "mapping_revision", "route_generation", "exclusive_ownership",
           "physical_readback_sha256", "device_reset", "device_startup", "device_self_test",
           "route_release", "host_generation", "observed_at_ms", "expires_ms")
SCOPE = dict(schema_version=1, simulated=True, hardware_verified=False, deployable=False,
             host_release_allowed=False, external_missing=list(MISSING))


def digest(obj):
    return sha256(encode(obj).encode()).hexdigest()


def same(expected, actual, field, code="MODEL"):
    """Strict types avoid accepting true for 1. Report only the first mismatch."""
    def match(condition, location):
        if not condition:
            raise Invalid(code, location, "与独立复核结果不符", status=4)

    match(type(expected) is type(actual), field)
    if isinstance(expected, dict):
        for name, value in expected.items():
            child = field + "." + name
            match(name in actual, child)
            same(value, actual[name], child, code)
        match(len(expected) == len(actual), field)
    elif isinstance(expected, list):
        match(len(expected) == len(actual), field)
        for i, (left, right) in enumerate(zip(expected, actual)):
            same(left, right, f"{field}[{i}]", code)
    else:
        match(expected == actual, field)


def snapshot_target(target, bundle, temp):
    """Keep the original relative references for FW1 hashing. Only snapshot three regular files."""
    def fetch(path):
        need(not path.resolve().is_relative_to(bundle), "SOURCE", "target", "目标配置须独立于待审查包")
        return read_file(path)

    raw = fetch(target)
    obj = fields(parse_json(raw, "target", target), "target", "schema_version target_id node_id board firmware")
    refs = []
    for key in ("board", "firmware"):
        ref = obj[key]
        need(type(ref) is str and 1 <= len(ref) <= 1024 and "\x00" not in ref and
             not Path(ref).is_absolute() and len(Path(ref).parts) <= 32,
             "PATH", "target." + key, "需要简短的相对路径")
        refs.append(Path(ref))
    # A private tree deep enough for every '..', with no symlinks.
    base = temp / "target"
    base = base.joinpath(*(["sub"] * max(len(r.parts) for r in refs)))
    base.mkdir(parents=True)
    (base / target.name).write_bytes(raw)
    for ref in refs:
        data = fetch(target.parent / ref)
        dest = base / ref
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as out:
            out.write(data)
    return base / target.name


def replay(tmp, args, trusted, actual, report, image, plans):
    _, _, sections, symbols = unpack_elf((trusted / (image + ".elf")).read_bytes())
    caps = report["capabilities"]
    node = caps["node_id"]
    fixtures = tmp / "fixtures"
    fixtures.mkdir()
    binary = (trusted / (image + ".bin")).read_bytes()
    image_hash = actual["sha256"][image + ".bin"]
    same(image_hash, sha256(binary).hexdigest(), "image_sha256")
    spec = dict(symbols=symbols, sections=sections, selftest=args.selftest,
                build_id=actual["build_id"], sha256=image_hash, resources=report["resources"],
                vectors=vectors(node))
    requests = {name: [dict(label=s["label"], command=s["command"], drop=s["response"] == "-")
                       for s in plan["steps"]] for name, plan in plans.items()}
    (fixtures / "node.bin").write_bytes(binary)
    (fixtures / "node.json").write_text(encode(spec), encoding="utf-8")
    (fixtures / "requests.json").write_text(encode(requests), encoding="utf-8")
    raw = run_isolated(args.wheel, fixtures, HERE / "review_model.py", capture=True, timeout=90)
    observed = parse_json(raw, "model", "stdout")
    startup = dict(magic=0x5349414e, node_id=node, stage=3, fault=0, self_test=3 if args.selftest else 1,
                   executions=0, link_errors=0, running_build=actual["build_id"],
                   ram_loop=[0, 36, 8, 8, 3, 1, 0x41100000, 0x41200000] if args.selftest else None)
    expected = {name: dict(cpu_model=10, diagnostic_address=actual["diagnostic_address"],
                           startup=startup, steps=p["steps"], pools=p["pools"],
                           model_flash_sha256=image_hash, validity_cleared=True)
                for name, p in plans.items()}
    same(expected, observed, "model")
    return observed


def review(args):
    bundle = args.input.resolve()
    if args.output is not None:
        need(not args.output.resolve().is_relative_to(bundle), "OUTPUT_CONFLICT", "output",
             "审查结果必须独立于待审查包")
    need(args.wheel.name == WHEEL and args.wheel.is_file() and not args.wheel.is_symlink(),
         "WHEEL", "wheel", "需要锁定版本的 Linux x86-64 Unicorn .whl 文件")
    with TemporaryDirectory(prefix="siant-review-") as temp:
        tmp = Path(temp)
        target = snapshot_target(args.target, bundle, tmp)
        project, payload, actual, report, tools = inspect_bundle(tmp, target, args.input, ram=args.selftest)
        caps = report["capabilities"]
        need(caps["profile"] == "command" and caps["isa"] == "0.1" and
             caps["ops"] == list(OPS.values()) and caps["max_batch"] == 16 and not caps["data_port"],
             "PROFILE", "capabilities", "仅支持 ISA 0.1 的六指令原生命令镜像")
        image = "siant-selftest" if args.selftest else "siant-command"
        plans = dict(acceptance=acceptance(caps, vectors(caps["node_id"])))
        plan_digest = digest([{k: step[k] for k in ("label", "command", "response")}
                              for step in plans["acceptance"]["steps"]])
        if args.plan is not None:
            plan_digest, plans["plan"] = workload(caps, args.plan)
        observed = replay(tmp, args, project.parent / "artifacts", actual, report, image, plans)
        # Hash the complete planned FW1 output, before adding linked-image metadata.
        revision = digest(resolve(deepcopy(report["resolved"])))
        summary = dict(SCOPE, kind="siant-command-cpu-review", ok=True, cpu_model=10,
                       method="unicorn-cortex-m7-synthetic-mmio", image=image,
                       target_id=caps["target_id"], node_id=caps["node_id"], board_id=caps["board_id"],
                       board_revision=caps["revision"], part=report["resolved"]["board"]["device"]["part"],
                       profile=caps["profile"], isa=caps["isa"], driver=caps["driver"],
                       firmware_revision=revision, plan_digest=plan_digest, build_id=actual["build_id"],
                       image_sha256=actual["sha256"][image + ".bin"], image_bytes=len(payload),
                       affected_sectors=actual["affected_sectors"], independently_rebuilt=True,
                       requirements={k: p["requirements"] for k, p in plans.items()})
        evidence = dict(summary, kind="siant-command-cpu-evidence", wheel_sha256=DIGEST,
                        tools=tools, pools=caps["pools"], supported_ops=caps["ops"], observed=observed,
                        artifact_sha256=actual["sha256"], flash=report["resources"]["flash"])
        if args.record is not None:
            record = parse_json(read_file(args.record, 1 << 20), "record", args.record)
            same(evidence, record, "record", "RECORD")
        summary.update(evidence_sha256=digest(evidence), matched_record=True if args.record else None)
        if args.output is not None:
            with publish(args.output) as out:
                (out / "evidence.json").write_text(encode(evidence), encoding="utf-8")
                (out / "review.json").write_text(encode(summary), encoding="utf-8")
        return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("target", "input", "wheel", "plan", "record", "output"):
        parser.add_argument("--" + key, type=Path, required=key in ("target", "input", "wheel"))
    parser.add_argument("--selftest", action="store_true", help="review build-selftest instead of build")
    args = parser.parse_args()
    try:
        sys.stdout.write(encode(review(args)))
        return 0
    except (Invalid, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        if not isinstance(exc, Invalid):
            exc = Invalid("REVIEW", "offline", str(exc), status=4)
        sys.stderr.write(encode(dict(SCOPE, ok=False, error=exc.error)))
        return exc.status


if __name__ == "__main__":
    sys.exit(main())
