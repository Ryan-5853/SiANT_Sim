"""Independent file inventory for the pinned Linux continuation fixtures.

Only digests are compared. The reader never loads a supplied ELF, library or
planner, and never uses a pathname from a report to access the host.
"""
from functools import lru_cache
from pathlib import Path

import resume_accounting as acc
import resume_reference as ref

need, equal = ref.need, acc.equal
HERE = Path(__file__).resolve().parent
PORT = HERE.parent/"firmware/port"
M7 = PORT.parent/"m7"
FIX = "fixtures/"
SHARED = {
    "fw_replay.py": PORT.parent/"replay.py",
    "legacy_feedback.py": HERE/"firmware_feedback.py",
    "firmware_512.py": HERE/"firmware_512.py",
    "siant_image.py": HERE.parents[1]/"tools/models/siant_image.py",
    "resume_wire.py": PORT/"resume_wire.py",
}
BOARD = {
    "model.py": PORT/"model.py",
    "linear19_model.py": PORT/"linear19_model.py",
    "hal19_model.py": PORT/"hal19_model.py",
    "arm_cluster.py": PORT/"arm_cluster.py",
    "native_uart.py": PORT/"native_uart.py",
    "hal_model.py": HERE/"hal_model.py",
    "h723_clock.py": M7/"h723_clock.py",
}
# Manifests regenerated from both Linux test links, separate from the ELF.
PORT_JSON = {
    0: "d5bde097932aba5aac07809ca2c418f63a7537b16e186bc54d9ed2182568f623",
    2: "24145db9ada5887010790f9ff694025a09eb44f8ceb094ce82bacbc3691fe336",
}
PACKAGE = "d5dfd259fc72932ec849c9bbd0d08ed33e0a964ad6a43b312c89220d717f31d0"


@lru_cache(maxsize=None)
def source(path):
    return ref.digest(ref.exact_file(path, path.stat().st_size))


@lru_cache(maxsize=1)
def unicorn():
    return acc.read_document(HERE/"unicorn-2.1.4-files.json", PACKAGE)


def expected(header, image, planner, rx, mode, config=None):
    """Construct a complete allowlist with the caller's actual binary digests.

    Independent checks of the model, ELF and raw planner traffic are still
    required. This method does not authenticate the running host.
    """
    need((rx is None and mode == "hooks") or
         (type(rx) is int and rx in (0, 2) and mode in ("hooks", "pages", "audit")), "runtime mode")
    for k in (image, planner):
        acc.check_sha(k)
    local = {key: source(path) for key, path in SHARED.items()}
    local["weights.bin"] = image
    kind = "steady" if config is not None else "resume"
    local["siant-fw-"+kind+"-plan"] = planner
    if rx is None:
        local["peer.so"] = header["peer_sha256"]
    else:
        local["peer.so"] = header["hal19"]["peer_sha256"]
        local["port.elf"] = header["elf_sha256"]
        local["port.json"] = PORT_JSON[rx]
        local.update({key: source(path) for key, path in BOARD.items()})
    acc.check_sha(local["peer.so"])
    if config is not None:
        local["firmware_feedback.py"] = source(PORT/"steady_entry.py")
        local["resume_entry.py"] = source(PORT/"resume_entry.py")
        local["config.json"] = ref.digest(ref.encode(config))
        local.update(dict.fromkeys(ref.MATRICES, ref.digest(b"")))
        if rx is not None:
            local["steady_mmio.py"] = source(PORT/"steady_mmio.py")
    elif mode == "hooks":
        local["firmware_feedback.py"] = source(PORT/"resume_entry.py")
    else:
        local["firmware_feedback.py"] = source(PORT/"resume_mmio_entry.py")
        local["resume_entry.py"] = source(PORT/"resume_entry.py")
        local["steady_mmio.py"] = source(PORT/"steady_mmio.py")
        local["mmio.txt"] = ref.digest((mode+"\n").encode("ascii"))
    files = {FIX+k: v for k, v in local.items()}
    if rx is not None:
        files.update(unicorn())
        files["boot_model.py"] = source(M7/"boot_model.py")
        files["entry.py"] = source(PORT/"feedback_hal19_entry.py")
    return files


def mmio_counts(rows, prior):
    """Unsigned peripheral transactions. These do not reconstruct unaligned ARM instructions."""
    need(type(rows) is list and len(rows) == 4, "missing MMIO rows")
    for i, row in enumerate(rows):
        need(type(row) is dict and type(row.get("counts")) is dict, "invalid MMIO node")
        ctr = row["counts"]
        need(set(row) == {"counts", "accesses", "page_state_sha256", "guest_trace_sha256"} and
                set(ctr) <= {"r1", "r2", "r4", "w1", "w2", "w4"} and
                all(type(count) is int and count > 0 for count in ctr.values()) and
                type(row["accesses"]) is int and row["accesses"] == sum(ctr.values()) and
                ctr.get("r4", 0) > 0 and ctr.get("w4", 0) > 0, "invalid MMIO widths or counts")
        for k in ("page_state_sha256", "guest_trace_sha256"):
            acc.check_sha(row[k])
        if prior is not None:
            need(all(ctr.get(k, 0) >= v for k, v in prior[i]["counts"].items())
                    and row["accesses"] > prior[i]["accesses"]
                    and row["guest_trace_sha256"] != prior[i]["guest_trace_sha256"], "MMIO regressed")
    return rows


def verify_span(doc, image, rx, mode):
    """An unmarked span is a legacy hooks run. Never infer acceleration."""
    inventory = expected(doc["header"], image, doc["planner_sha256"], rx, mode)
    equal(doc["runtime_sha256"], ref.digest(ref.encode(inventory)), "span fixture identity")
    if mode == "hooks":
        need("mmio" not in doc, "unexpected peripheral evidence on the legacy path")
    else:
        need(type(doc.get("mmio")) is dict, "missing peripheral evidence")
        extra = doc["mmio"]
        equal(sorted(extra), ["mode", "nodes", "runtime_files"], "peripheral evidence fields")
        equal(extra["mode"], mode, "peripheral mode")
        equal(extra["runtime_files"], inventory, "accelerated firmware manifest")
        mmio_counts(extra["nodes"], None)
