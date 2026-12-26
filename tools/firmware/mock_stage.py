"""Stateless, mock-only FW3 stages. No device discovery, external commands or image paths."""
from hashlib import sha256
from pathlib import Path
import struct
import zlib

from config import Invalid, choose, encode, fields, number, parse_json
from h723 import check
from project import vectors
from verify import ImageError, affected_sectors

SAMPLE = Path(__file__).resolve().parents[2] / "configs/targets/node0.json"
TARGETS = {"sim-a": (0, "DEMO-UID-A"), "sim-b": (1, "DEMO-UID-B"),
           "sim-c": (2, "DEMO-UID-C"), "sim-d": (3, "DEMO-UID-D"),
           "sim-e": (4, "DEMO-UID-E")}
PHASES = ("preflight", "identity", "writing", "verify", "reset", "startup", "self_test")
FAULTS = {
    "preflight": ("BUILD_FAILED", "BAD_DIGEST", "RESERVED_SECTOR", "OUT_OF_RANGE"),
    "identity": ("PROBE_MISSING", "PROBE_AMBIGUOUS", "UID_MISMATCH", "PART_MISMATCH",
                 "REVISION_MISMATCH", "FLASH_MISMATCH", "PARTITION_MISMATCH", "BOOST_MISMATCH"),
    "writing": ("WRITE_FAILED", "WRITE_TIMEOUT"),
    "verify": ("VERIFY_FAILED",),
    "reset": ("RESET_FAILED",),
    "startup": ("STARTUP_TIMEOUT", "BUILD_MISMATCH"),
    "self_test": ("SELF_TEST_FAILED", "REPORT_MISMATCH", "REPLAY_FAILED", "CRC_FAILED"),
}


def read_stage(stream):
    raw = stream.read(65537)
    if len(raw) > 65536:
        raise Invalid("SIZE", "mock-stage", "模拟请求上限 65536 B")
    return stage(parse_json(raw, "mock-stage", "stdin"))


def validate(request):
    fields(request, "mock-stage", "schema_version simulated phase target artifact previous fault")
    choose(request["schema_version"], "schema_version", 1)
    choose(request["simulated"], "simulated", True)
    phase = choose(request["phase"], "phase", *PHASES)
    choose(request["fault"], "fault", None, *FAULTS[phase])
    t = fields(request["target"], "target",
               "target_id node_id part board_revision expected_uid actual_uid generation")
    choose(t["target_id"], "target.target_id", *TARGETS)
    number(t["node_id"], "target.node_id", 0, 31)
    for key in ("part", "board_revision", "expected_uid", "actual_uid"):
        if key == "actual_uid" and t[key] is None:
            continue
        if type(t[key]) is not str or not t[key] or len(t[key]) > 64:
            raise Invalid("TYPE", "target." + key, "需要模拟清单字符串")
    if phase == "preflight":
        choose(t["generation"], "target.generation", 0)
        choose(t["actual_uid"], "target.actual_uid", None)
        choose(request["artifact"], "artifact", None)
        choose(request["previous"], "previous", None)
    else:
        number(t["generation"], "target.generation", 1, 2**53 - 1)
    return t, phase, request["fault"]


def descriptor(t, board, resolved):
    """Fingerprint a text fixture, never an executable or a programming image."""
    selected = dict(resolved, target=dict(resolved["target"], target_id=t["target_id"], node_id=t["node_id"]))
    desc = dict(target_id=t["target_id"], node_id=t["node_id"], part=board["device"]["part"],
                board_id=board["board_id"], board_revision=board["revision"],
                profile="command", build_id="cmd.043", simulated=True, deployable=False,
                format="siant-mock-text-v1", input_sha256=sha256(encode(selected).encode()).hexdigest())
    payload = b"SIANT OFFLINE FIXTURE\n" + encode(desc).encode("utf-8")
    return desc, payload


def basic_evidence(t, artifact, phase):
    return dict(simulated=True, hardware_verified=False, phase=phase, target_id=t["target_id"],
                node_id=t["node_id"], generation=0 if phase == "preflight" else t["generation"],
                image_sha256=artifact["image_sha256"], build_id=artifact["build_id"])


def identity(t, artifact, memory, fault):
    # In-memory tool replies. Only a unique match of the registered mock probe is accepted.
    serial = "DEMO-PROBE"
    probes = [serial, "DEMO-OTHER"]
    if fault == "PROBE_MISSING":
        probes.remove(serial)
    if fault == "PROBE_AMBIGUOUS":
        probes.append(serial)
    matches = probes.count(serial)
    result = dict(probe=serial, matches=matches, expected_uid=t["expected_uid"], actual_uid=t["actual_uid"])
    if matches != 1:
        return ("PROBE_AMBIGUOUS" if matches else "PROBE_MISSING"), result
    if fault == "UID_MISMATCH":
        result["actual_uid"] = "DEMO-UID-MISMATCH"
    if result["actual_uid"] != result["expected_uid"]:
        return "UID_MISMATCH", result
    for field, expected, incorrect, error in (
        ("part", artifact["part"], "STM32H743", "PART_MISMATCH"),
        ("board_revision", artifact["board_revision"], "B", "REVISION_MISMATCH"),
        ("flash_bytes", artifact["flash"]["device_bytes"], 1048576, "FLASH_MISMATCH"),
        ("partition", memory["partition"], "11", "PARTITION_MISMATCH"),
        ("boost", False, True, "BOOST_MISMATCH"),
    ):
        result[field] = incorrect if fault == error else expected
        if result[field] != expected:
            result["expected"] = expected
            return error, result
    return "OK", result


def mock_self_test(node, pools, fault):
    """An intentionally limited device double. Exercise known command vectors on mock SRAM."""
    fixture = vectors(node)
    axi, dtcm = bytearray(32), bytearray(32)
    sample = fixture["samples"]
    tx = [bytes.fromhex(item["request"]) for item in sample]
    report = dict(state="IDLE", node_id=node, axi_bytes=262144, dtcm_bytes=98304)
    if fault == "REPORT_MISMATCH":
        report["axi_bytes"] -= 32
    evidence = dict(report=report, method="mock-sram", fill_copy_ok=False)
    if (report["axi_bytes"], report["dtcm_bytes"]) != (pools["axi"]["bytes"], pools["dtcm"]["bytes"]):
        return "REPORT_MISMATCH", evidence
    def valid(frame):
        return (len(frame) == 52 and frame[5] == node and
                zlib.crc32(frame[:-4]) == int.from_bytes(frame[-4:], "little"))

    if (not all(valid(frame) for frame in tx)
            or [frame[16] for frame in tx] != [2, 0x13, 0x12]
            or [struct.unpack_from("<II", frame, 8) for frame in tx] != [(1, 0), (1, 1), (1, 2)]):
        return "VECTOR_MISMATCH", evidence
    base, n, byte = struct.unpack_from("<III", tx[1], 20)
    dest, source, count = struct.unpack_from("<III", tx[2], 20)
    if (base, n, byte, dest, source, count) != (0x01000000, 32, 0xa5, 0x02000000, 0x01000000, 32):
        return "VECTOR_MISMATCH", evidence
    # Play only the fixed test sequence against an isolated byte-array double.
    # The production wire parser is exercised separately in firmware.runtime.
    executions = 0
    cached = tx[0]

    def transfer(frame):
        nonlocal cached, executions
        if not valid(frame):
            return fault == "CRC_FAILED"
        if frame == cached and fault != "REPLAY_FAILED":
            return True
        if frame == tx[1]:
            axi[:] = bytes([byte]) * n
        elif frame == tx[2]:
            dtcm[:] = axi[:count]
        else:
            return False
        executions += 1
        cached = frame
        return True

    transfer(tx[1])
    transfer(tx[2])
    if fault == "SELF_TEST_FAILED":
        dtcm[-1] ^= 1
    evidence.update(source_hex=axi.hex(), destination_hex=dtcm.hex(),
                    fill_copy_ok=axi.hex() == dtcm.hex() == fixture["expected_copy_hex"])
    if not evidence["fill_copy_ok"]:
        return "SELF_TEST_FAILED", evidence
    transfer(tx[2])
    evidence["executions_after_retry"] = executions
    if evidence["executions_after_retry"] != 2:
        return "REPLAY_FAILED", evidence
    damaged = bytearray(tx[2])
    damaged[20] ^= 1
    evidence["bad_crc_dropped"] = not transfer(damaged)
    evidence["next_frame_accepted"] = transfer(tx[2]) and executions == 2
    if not evidence["bad_crc_dropped"] or not evidence["next_frame_accepted"]:
        return "CRC_FAILED", evidence
    evidence.update(command_passed=True, profile="command")
    return "OK", evidence


def stage(request):
    """Recreate prior mock state without touching the router. The manager owns the lease."""
    target, phase, fault = validate(request)
    sample = check(SAMPLE)
    board, resources = sample["resolved"]["board"], sample["resources"]
    artifact, payload = descriptor(target, board, sample["resolved"])
    flash = resources["flash"].copy()
    digest = sha256(payload).hexdigest()
    artifact.update(flash=flash, image_sha256=digest, image_bytes=len(payload), affected_sectors=[])
    index = PHASES.index(phase)

    def result(code, **extra):
        record = basic_evidence(target, artifact, phase)
        record.update(extra, ok=code == "OK", code=code)
        return dict(schema_version=1, simulated=True, hardware_verified=False, ok=code == "OK",
                    phase=phase, code=code, artifact=artifact, evidence=record)

    if (target["node_id"], target["expected_uid"]) != TARGETS[target["target_id"]]:
        return result("BINDING_MISMATCH")
    if target["part"] != artifact["part"] or target["board_revision"] != artifact["board_revision"]:
        return result("BOARD_MISMATCH")
    if fault == "BUILD_FAILED":
        return result("BUILD_FAILED")
    if fault == "BAD_DIGEST":
        payload += b"!"
    if sha256(payload).hexdigest() != digest:
        return result("BAD_DIGEST")
    if fault == "RESERVED_SECTOR":
        flash["reserved_sectors"] = [0]
    origin = flash["origin"] + (flash["bytes"] if fault == "OUT_OF_RANGE" else 0)
    try:
        artifact["affected_sectors"] = affected_sectors(flash, [dict(base=origin, bytes=len(payload))])
    except ImageError as exc:
        return result(fault or "PARTITION", reason=str(exc))
    if index and encode(request["artifact"]) != encode(artifact):
        return result("ARTIFACT_MISMATCH")

    # Each invocation is pure. Compare the whole preceding successful evidence record.
    # No stale generation, failed stage or target substitution may advance this simulation.
    def step(name, **extra):
        evidence = basic_evidence(target, artifact, name)
        evidence.update(extra, ok=True, code="OK")
        return evidence

    previous = step("preflight", identity_pending=True, affected_sectors=artifact["affected_sectors"])
    if phase == "preflight":
        return result("OK", identity_pending=True, affected_sectors=artifact["affected_sectors"])
    if phase == "identity" and encode(request["previous"]) != encode(previous):
        return result("PREVIOUS_MISMATCH")
    code, observed = identity(target, artifact, resources["memory"], fault)
    if phase == "identity" or code != "OK":
        return result(code, **observed)
    previous = step("identity", **observed)
    # Independent mock RAM only. Reconstruct the already verified prefix for this stateless call.
    storage = bytearray(b"\xff") * flash["sector_bytes"]
    for name in PHASES[2:]:
        if phase == name and encode(request["previous"]) != encode(previous):
            return result("PREVIOUS_MISMATCH")
        if name == "writing":
            if fault in ("WRITE_TIMEOUT", "WRITE_FAILED"):
                return result(fault, write_started=True, write_completed=False,
                              requires_review=fault == "WRITE_TIMEOUT")
            storage[:len(payload)] = payload
            record = dict(write_started=True, write_completed=True, bytes_written=len(payload),
                          affected_sectors=artifact["affected_sectors"])
        elif name == "verify":
            if fault == "VERIFY_FAILED":
                storage[0] ^= 1
            readback = sha256(storage[:len(payload)]).hexdigest()
            record = dict(readback_sha256=readback, content_verified=readback == digest)
            if readback != digest:
                return result("VERIFY_FAILED", **record)
        elif name == "reset":
            record = dict(reset_completed=fault != "RESET_FAILED")
            if not record["reset_completed"]:
                return result("RESET_FAILED", **record)
        elif name == "startup":
            if fault == "STARTUP_TIMEOUT":
                return result(fault, startup_observed=False)
            observed_id = "cmd.042" if fault == "BUILD_MISMATCH" else artifact["build_id"]
            record = dict(startup_observed=True, running_build=observed_id)
            if observed_id != artifact["build_id"]:
                return result("BUILD_MISMATCH", **record)
        else:
            code, record = mock_self_test(target["node_id"], resources["memory"]["pools"], fault)
            return result(code, **record)
        if name == phase:
            return result("OK", **record)
        previous = step(name, **record)
    raise AssertionError("unreachable mock stage")
