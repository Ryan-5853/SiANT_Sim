"""Offline audit of a built bundle and optional synthetic flash + host-C self-test."""
from hashlib import sha256
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory
import zlib

from config import Invalid, choose, encode, publish
from h723 import check
from ioc import read_file
from mock_stage import identity as observe_identity
from project import SOURCE, build, enable_ram_selftest, generate, identity, run, toolchain, vectors
from verify import ImageError, affected_sectors, inspect_image

FAULTS = ("UID_MISMATCH", "RESERVED_SECTOR", "VERIFY_FAILED", "RESET_FAILED",
          "STARTUP_TIMEOUT", "BUILD_MISMATCH", "SELF_TEST_FAILED")
EXTENSIONS = ("bin", "hex", "map", "elf")


def require(condition, field, message="与重新生成的工程或实测校验结果不符"):
    if not condition:
        raise Invalid("BUNDLE", field, message, status=4)


def snapshot(source, expected, artifacts, image):
    """Read only known regular files. Do not run scripts from the supplied bundle."""
    for directory in (source, source / "project", source / "artifacts"):
        require(not directory.is_symlink() and directory.is_dir(), directory.name, "只接受普通目录")
    require({p.name for p in (source / "project").iterdir()} == {p.name for p in expected.iterdir()},
            "project", "缺少源码或存在未登记文件")
    for path in expected.iterdir():
        require(read_file(source / "project" / path.name, 1 << 20) == path.read_bytes(), path.name)
    artifacts.mkdir()
    names = {image + "." + ext for ext in EXTENSIONS} | {"build.log", "build.json"}
    require({p.name for p in (source / "artifacts").iterdir()} == names, "artifacts", "产物清单不符")
    for name in names:
        raw = read_file(source / "artifacts" / name, 8 << 20)
        (artifacts / name).write_bytes(raw)


# Absolute assembly source paths change these DWARF extents between build roots.
# Keep all other records, including the object names, ordering and duplicate rows.
DWARF_EXTENTS = re.compile(rb"^( ?\.debug_(?:line(?:_str)?|str))\n?[ \t]+"
                           rb"0x[0-9a-f]+[ \t]+0x[0-9a-f]+(?=[ \t]|$)", re.M)


def same_linked_elf(actual, trusted):
    """Compare two already inspected GNU ARM ELF32s without running tools on input."""
    # DWARF can change the section table offset, but not the other ELF header
    # fields, program headers (including permissions) or their order.
    table = struct.Struct("<10I")
    start, = struct.unpack_from("<I", actual, 32)
    reference, = struct.unpack_from("<I", trusted, 32)
    phoff, = struct.unpack_from("<I", trusted, 28)
    stride, programs, _, count, names = struct.unpack_from("<5H", trusted, 42)
    phend = phoff + programs * stride
    if (actual[:32] != trusted[:32] or actual[36:phend] != trusted[36:phend] or
            start + count * table.size != len(actual) or reference + count * table.size != len(trusted)):
        return False

    # Resolve names only from the trusted table. Compare the full non-debug
    # payloads, including .symtab, .strtab, .shstrtab and .ARM.attributes.
    strings = table.unpack_from(trusted, reference + names * table.size)[4]
    ranges = []
    for i in range(count):
        src = table.unpack_from(actual, start + i * table.size)
        ref = table.unpack_from(trusted, reference + i * table.size)
        name, kind, flags, _, offset, size, _, _, alignment, _ = src
        if src[:4] != ref[:4] or src[6:] != ref[6:]:
            return False
        if (flags & 2 or kind in (0, 8)) and src != ref:  # ALLOC, NULL or NOBITS
            return False
        if kind in (0, 8):
            continue
        if offset < phend or offset + size > start or offset % max(alignment, 1):
            return False
        if size:
            ranges.append((offset, offset + size))
        if kind == 1 and not (flags & 2) and trusted.startswith(b".debug_", strings + name):
            continue
        if size != ref[5] or actual[offset:offset + size] != trusted[ref[4]:ref[4] + size]:
            return False
    ranges.sort()
    return all(end <= begin for (_, end), (begin, _) in zip(ranges, ranges[1:]))


def inspect_bundle(tmp, target, source, *, ram=False):
    """Rebuild a trusted reference for measurement only. No deployment action."""
    report = check(target)
    if ram:
        enable_ram_selftest(report)
    image = "siant-selftest" if ram else "siant-command"
    build_id, hashes = identity(report)
    stage = tmp / "trusted"
    stage.mkdir()
    project = generate(stage, report, build_id, hashes)
    artifacts = tmp / "observed"
    snapshot(source, project, artifacts, image)
    try:
        actual = inspect_image(project, artifacts)
    except ImageError as exc:
        raise Invalid("IMAGE", "artifacts", str(exc), status=4) from exc
    cap = report["capabilities"]
    cap.update(status="linked", artifact_sha256=actual["sha256"])
    for key in ("hardware", "resources", "resolved", "capabilities"):
        require(read_file(source / (key + ".json")) == encode(report[key]).encode(), key)
    tools = toolchain()
    log_id = sha256((artifacts / "build.log").read_bytes()).hexdigest()
    recorded = dict(actual, tools=tools, log_sha256=log_id)
    require((artifacts / "build.json").read_bytes() == encode(recorded).encode(), "build.json")
    # Verify at the image level as well. Reconstruct from local templates, never from submitted CMake.
    reference = build(project, tools)
    for ext in ("bin", "hex"):
        name = image + "." + ext
        require(actual["sha256"][name] == reference["sha256"][name], name, "独立重建摘要不符")
    rebuilt = project.parent / "artifacts"
    name = image + ".map"
    require(DWARF_EXTENTS.sub(rb"\1", (artifacts / name).read_bytes()) ==
            DWARF_EXTENTS.sub(rb"\1", (rebuilt / name).read_bytes()), name, "独立重建的链接映射不符")
    name = image + ".elf"
    require(same_linked_elf((artifacts / name).read_bytes(), (rebuilt / name).read_bytes()),
            name, "独立重建的 ELF 装载属性、节或符号表不符")
    payload = (artifacts / (image + ".bin")).read_bytes()
    flash = report["resources"]["flash"]
    erase = affected_sectors(flash, [dict(base=actual["bin_base"], bytes=len(payload))])
    require(erase == actual["affected_sectors"], "flash", "BIN 平铺范围与 ELF 擦除范围不符")
    return project, payload, actual, report, tools


def audit(tmp, target, source):
    # Deliberately restricted to the command bundle, including rehearsals.
    project, payload, actual, report, tools = inspect_bundle(tmp, target, source)
    cap = report["capabilities"]
    build_id = actual["build_id"]
    flash = report["resources"]["flash"]
    erase = actual["affected_sectors"]
    result = dict(schema_version=1, ok=True, simulated=True, deployable=False, hardware_verified=False,
                  target_id=cap["target_id"], node_id=cap["node_id"], board_revision=cap["revision"],
                  board_id=cap["board_id"], part=report["resolved"]["board"]["device"]["part"],
                  profile=cap["profile"], build_id=build_id, flash=flash, affected_sectors=erase,
                  image_sha256=actual["sha256"]["siant-command.bin"], image_bytes=len(payload),
                  steps=[dict(phase="preflight", ok=True, code="OK", tools=tools, independently_rebuilt=True,
                              startup_observed=False, identity_pending=True, sha256=actual["sha256"])])
    return project, payload, actual, report["resources"]["memory"], result


def host_test(project, node, pools, fault):
    """Only compile sources assembled anew from local trusted templates."""
    program = project.parent / "self-test"
    run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", project,
         SOURCE / "runtime/self_test.c", project / "command.c", "-o", program])
    fixture = vectors(node)["samples"]
    request = [bytes.fromhex(v["request"]) for v in fixture]
    reply = [bytes.fromhex(v["response"]) for v in fixture]

    def probe(kind, body):
        raw = struct.pack("<2sBBBBHII", b"SA", 0, 1, kind, node, 1, 0, 0) + body
        return raw + struct.pack("<I", zlib.crc32(raw))

    def report(ready):
        body = struct.pack("<HH7I", 0, 0xffff, 1, 0, ready, ready, 3 * ready,
                           pools["axi"]["bytes"], pools["dtcm"]["bytes"])
        return probe(0x81, body)

    query = probe(1, b"\x03" + bytes(31))
    damaged = bytearray(request[-1])
    damaged[24] ^= 1
    tx = [query, *request, request[-1], damaged, request[-1], query]
    expected = [report(0), *reply, reply[-1], None, reply[-1], report(1)]
    if fault == "SELF_TEST_FAILED":
        tx[2] = damaged
    try:
        test = subprocess.run([program], input=b"".join(tx), capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Invalid("TOOL", "host-test", "宿主自检进程失败", status=3) from exc
    lines = test.stdout.decode("ascii").splitlines()
    expected_lines = [f"{v.hex() if v else '-'} {n}" for v, n in zip(expected, (0, 0, 1, 2, 2, 2, 2, 2))]
    detail = dict(method="host-c", arm_executed=False, process_exit=test.returncode,
                  expected=expected_lines, observed=lines)
    return test.returncode == 0 and lines == expected_lines, detail


def simulate(project, payload, actual, memory, result, fault):
    def step(phase, success=True, code=None, **extra):
        result["ok"] = bool(success)
        result["steps"].append(dict(phase=phase, ok=bool(success), code="OK" if success else code, **extra))
        return success

    flash = result["flash"]
    expected = f"DEMO-NODE-{result['node_id']}"
    code, device = observe_identity(dict(expected_uid=expected, actual_uid=expected), result, memory, fault)
    if not step("identity", code == "OK", code, **device):
        return
    # A protected byte anywhere in an erase sector must abort before constructing mock memory.
    protected = [dict(base=flash["origin"] + flash["sector_bytes"] - 1, bytes=1)] if fault == "RESERVED_SECTOR" else []
    try:
        sectors = affected_sectors(flash, actual["loads"], protected)
    except ImageError:
        step("partition", False, "RESERVED_SECTOR", protected=protected)
        return
    step("partition", affected_sectors=sectors)
    storage = bytearray(b"\x55") * flash["device_bytes"]
    for sector in sectors:
        start = sector * flash["sector_bytes"]
        storage[start:start + flash["sector_bytes"]] = b"\xff" * flash["sector_bytes"]
    storage[:len(payload)] = payload
    step("writing", method="bytearray", bytes_written=len(payload))
    if fault == "VERIFY_FAILED":
        storage[0] ^= 1
    digest = sha256(storage[:len(payload)]).hexdigest()
    if not step("verify", digest == result["image_sha256"], "VERIFY_FAILED", readback_sha256=digest):
        return
    if not step("reset", fault != "RESET_FAILED", "RESET_FAILED", method="simulated"):
        return
    offset = actual["sections"][".identity"]["base"] - flash["origin"]
    observed = bytes(storage[offset:offset + 64]).decode("ascii")
    sp, pc = struct.unpack_from("<II", storage)
    if fault == "BUILD_MISMATCH":
        observed = "different"
    if fault == "STARTUP_TIMEOUT":
        step("startup", False, fault, method="simulated", startup_observed=False)
        return
    valid = (sp, pc, observed) == (actual["initial_stack"], actual["entry"], result["build_id"])
    if not step("startup", valid, "BUILD_MISMATCH", method="vector-and-id", startup_observed=False,
                arm_executed=False, sp=sp, pc=pc, image_build_id=observed):
        return
    passed, evidence = host_test(project, result["node_id"], memory["pools"], fault)
    step("self_test", passed, "SELF_TEST_FAILED", **evidence)


def rehearse(target, source, output, execute, fault):
    if not target or not source:
        raise Invalid("ARGUMENT", "rehearse", "需 --target 及 --input 已构建目录")
    choose(fault, "fault", None, *(FAULTS if execute else ()))
    with TemporaryDirectory() as workspace:
        state = audit(Path(workspace), target, source)
        result = state[-1]
        if execute:
            simulate(*state, fault)
        result["code"] = result["steps"][-1]["code"]
        result["phase"] = result["steps"][-1]["phase"]
        if output:
            with publish(output) as folder:
                (folder / "evidence.json").write_text(encode(result), encoding="utf-8")
        return result
