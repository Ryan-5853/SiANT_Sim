"""Rebuild an isolated linear 19-bit OSPI1 model. No CubeMX launch or hardware access."""
import argparse
import contextlib
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

import test_ospi as port
from test_boot import DIGEST, WHEEL, run_isolated
from test_compute import X, frame, instruction
from config import Invalid, encode, publish
from st_check import HEADERS
from ioc import read_file

HERE, ROOT = port.HERE, port.ROOT
N, STEP = 65536, 4096
# Linux GNU Arm 10.3.1 reference ELFs for the unchanged sparse fixture at a85ed06.
BASELINES = {
    "direct": "712c92c806f61967b41c0184bf8e662d964c0c1640ff59bdbbc94a4e9f114bdd",
    "rx0": "e23d9af69fdb04884b6cab13b5b86e3047b79a3fb4c4aacf8135ea009e102d96",
    "rx2": "d163a932d3ed1d5d35ff3164b965d3a5c9b8b9399496a4fdc3643f1046baaf32"
}
EXPECTED = dict(controller="OCTOSPI1", mdma_channel=0, mdma_request=22, device_address_bits=19,
                kernel_hz=260000000, prescaler=4, bus_hz=65000000, dqs=False, mdma_irq=False, ospi_irq=False)
SCOPE = dict(schema_version=1, kind="siant-linear19-cpu", cpu="Cortex-M7", mmio="synthetic",
             hardware_verified=False, deployable=False, flashed=False, external_access=False,
             physical_protocol=None, measured_bandwidth=None, firmware="test_only", startup=False)


def require(ok, label):
    if not ok:
        raise ValueError(label)


def digest(raw):
    return sha256(raw).hexdigest()


def legacy(work, st):
    rows = {}
    for name, uart in (("direct", None), ("rx0", 0), ("rx2", 2)):
        folder = work / name
        folder.mkdir()
        with contextlib.redirect_stdout(StringIO()) as out:
            fixture = port.build(folder, st, uart)
        row = json.loads(out.getvalue())
        image = digest((fixture / "port.elf").read_bytes())
        require(row["elf_sha256"] == image == BASELINES[name], "sparse ELF changed " + name)
        require(row["drivers"] == port.SOURCES and row["uart_rx_stream"] == uart, "wrong route " + name)
        rows[name] = row
    require(len({r["sdk_sha256"] for r in rows.values()}) == 1, "different compute SDKs")
    return rows


def linear(work):
    """Reuse verified ST objects, CLI-independent SDK and include tree from the direct rebuild."""
    old, out = work / "direct", work / "fixture"
    out.mkdir()
    flags = [*port.FLAGS, "-DSTM32H723xx", "-DUSE_HAL_DRIVER", "-DSIANT_TEST_LINEAR19",
             "-I", old, "-I", ROOT / "firmware/port"]
    for group in HEADERS:
        flags.extend(("-I", old/group))
    port.run(work, "arm-none-eabi-gcc", *flags, "-c", HERE/"linear19.c", "-o", "linear19.o")
    path = out / "port.elf"
    port.run(work, "arm-none-eabi-gcc", *port.ARCH, "-nostdlib", "-Wl,--gc-sections,--build-id=none",
             "-Wl,-u,lab_frame,-u,lab_isolate", "-T", HERE/"lab.ld",
             old/"hal_ospi.o", old/"hal_mdma.o", old/"ospi.o", "linear19.o", old/port.LIBRARY,
             "-lm", "-lc", "-lgcc", "-o", path)
    raw = path.read_bytes()
    _, _, sections, symbols = port.unpack_elf(raw)
    needed = {"HAL_OSPI_Init", "HAL_MDMA_Init", "HAL_MDMA_ConfigPostRequestMask", "fw_ospi_bind",
              "HAL_OSPI_Command", "HAL_OSPI_Receive_DMA", "HAL_OSPI_Transmit_DMA", "HAL_MDMA_Start_IT",
              "HAL_OSPI_IRQHandler", "HAL_MDMA_IRQHandler", "lab_decide", "lab_init", "lab_frame",
              "linear_config", "fw_hal_take"}
    require(needed <= symbols.keys() and not {"unused_sparse_entry", "Reset_Handler", "board_init"} & symbols.keys()
            and ".vectors" not in sections and ".isr_vector" not in sections, "unexpected test-only link")
    info = dict(sha256=digest(raw), sections=sections, symbols=symbols)
    (out/"port.json").write_text(encode(info))
    require(info["sha256"] not in BASELINES.values(), "expected a separate test ELF")
    return out, info["sha256"]


def create_tape(work):
    """Independent expected bytes, including boundaries, full 64 KiB and two generations."""
    data = [bytes((i*137 + i//256*47 + seed) % 256 for i in range(N)) for seed in (0x39, 0xa6)]
    records = []

    def emit(label, request, expected):
        if isinstance(request, bytes):
            request, expected = request.hex(), expected.hex()
        records.append(dict(label=label, command=request, expected=expected))

    def send(label, ep, seq, op, *args, epoch=1):
        a, b = ((8, N) if ep == 128 else (262144, 98304)) if op == 3 else (0, 0)
        ack = struct.pack("<HH7I", 0, 65535, 1, 0, 0, 0, 0, a, b)
        emit(label, frame(ep, epoch, seq, [instruction(op, *args)]), frame(ep, epoch, seq, [ack], kind=129))

    for epoch in (0, 1):
        for ep in (0, 128):
            send("reset" if epoch else "report", ep, 0, 3-epoch, epoch=epoch)
    for i, payload in enumerate(data):
        emit(f"seed {i}", f"W {i*N} {payload.hex()}", "ok")
    for i, (src, dst) in enumerate(((0, 7), (7, 0))):
        g = i + 1
        send(f"prefetch {src}", 128, 1+3*i, 0x80, src, g, i*N, 0, N)
        send(f"load {src}", 0, 1+2*i, 0x10, X, src, g, N)
        send(f"reserve {dst}", 128, 2+3*i, 0x81, dst, g, N)
        send(f"store {dst}", 0, 2+2*i, 0x11, X, dst, g, N)
        send(f"flush {dst}", 128, 3+3*i, 0x82, dst, g, (2+i)*N, 0, N)
    for i, payload in enumerate(data):
        emit(f"committed {i}", f"R {(2+i)*N} {N}", payload.hex())
    layout = dict(nodes=1, windows=8, window_bytes=N, axi_bytes=262144, dtcm_bytes=98304,
                  ddr_bytes=4*N, objects=[dict(offset=i*N, bytes=N, writable=i>=2) for i in range(4)])
    tape = work / "capture"
    tape.mkdir()
    raw = b"".join((json.dumps(r)+"\n").encode() for r in records)
    desc = encode(layout).encode()
    meta = dict(schema_version="0.1", isa_version="0.1", numeric=True, timed=False,
                model_id="linear19", precision="w8a8", positions=1, input_ids=[0],
                locals=[dict(address=X, bytes=N, allocated_bytes=N)], windows_per_node=8,
                ddr_capacity_bytes=4*N, commands=18, workload_batches=10,
                seed_bytes=2*N, checkpoint_bytes=2*N, replay_sha256=digest(raw), layout_sha256=digest(desc))
    (tape/"metadata.json").write_text(encode(meta))
    (tape/"layout.json").write_bytes(desc)
    (tape/"replay.jsonl").write_bytes(raw)
    fixture = work / "fixture"
    (fixture/"flush.hex").write_text(records[10]["command"])
    denied = struct.pack("<HH7I", 11, 0, 0, 7, 0, 0, 0, 0, 0)
    (fixture/"denied.hex").write_text(frame(128, 1, 3, [denied], kind=255).hex())
    port.add_cluster(fixture, tape)
    (fixture/"model.py").write_bytes((HERE/"model.py").read_bytes())
    return data, meta


def verify_cpu(report, elf, data, meta):
    steps = report["steps"]
    require(report["ok"] and report["elf_sha256"] == elf and len(steps) == 13 and
            all(s["ok"] and s["index"] == n for n, s in enumerate(steps, 1)), "missing CPU evidence")
    good, short = (s["result"] for s in steps[:2])
    require(good["replay_sha256"] == meta["replay_sha256"] and good["checkpoints_sha256"] == digest(b"".join(data))
            and good["arm_frames"] == 6 and good["bound"] == short["bound"], "different CPU capture")
    for case in (good, short):
        for seg in case["segments"]:
            offset = seg["offset"]
            expected = data[(seg["index"]-1)//32][offset:offset + seg["moved"]]
            require(digest(expected) == seg["sha256"] and (expected[0], expected[-1]) == (seg["first"], seg["last"]),
                    f"segment {seg['index']} payload differs")
    return [dict(sha256=digest(v), first=v[0], last=v[-1]) for v in data]


def compare_boards(st, suite, work, readback):
    """Verify the two Linux projects only. The deny-only images remain separate from this fixture."""
    sys.path.insert(0, str(ROOT/"tools/boards"))
    import board_suite as archive

    raw = archive.load(suite, "acceptance.json")
    record = json.loads(raw)
    require(record["kind"] == "siant-h723-linux-lab" and record["part"] == "STM32H723ZET6"
            and record["wheel_sha256"] == DIGEST and record["firmware"] == port.PACKAGE
            and record["cube"] == archive.lab.VERSION and record["mmio"] == "synthetic"
            and record["deployable"] is record["external_access"] is record["hardware_verified"] is False
            and record["physical_protocol"] is None, "unrecognized Linux suite")
    boot_raw = archive.load(suite, "ospi/resource-boot.json")
    boot = json.loads(boot_raw)
    require(digest(boot_raw) == record["boot_sha256"]["ospi"] and boot["kind"] == "cubemx-ospi-bind"
            and boot["external_access"] is boot["hardware_verified"] is boot["deployable"] is False
            and boot["physical_protocol"] is None and len(boot["images"]) == 2, "unbound OSPI report")
    rows = []
    for rx, image in zip((0, 2), boot["images"], strict=True):
        key = f"ospi/ospi-rx{rx}"
        folder = suite / key
        # This checks pinned vendor source digests, both pin databases, .ioc and
        # all generated statements before compiling isolated copies of the originals.
        actual = archive.primary(st, folder, rx, work/key, ospi=True)
        require(encode(actual) == encode(record["projects"][key]), "rebuild differs " + key)
        report = json.loads(archive.load(folder, "ospi-resources.json"))
        require(report["part"] == record["part"] and report["package"] == "LQFP144"
                and report["uart_rx_stream"] == rx and report["command_runtime_linked"] is False
                and report["physical_protocol"] is report["measured_bandwidth"] is None,
                "wrong target profile " + key)
        for name, value in EXPECTED.items():
            require(type(report[name]) is type(value) and report[name] == value, key + " " + name)
        for observed, field in (("device_bits", "device_address_bits"), ("kernel_hz", "kernel_hz"),
                                ("nominal_bus_hz", "bus_hz"), ("prescaler", "prescaler"),
                                ("mdma_request", "mdma_request")):
            require(readback[observed] == report[field], "CPU/project mismatch " + observed)
        require(image["rx_stream"] == rx and image["vendor_tree_sha256"] == actual["source_sha256"]
                and image["board_ioc_sha256"] == actual["ioc_sha256"]
                and image["resource_report_sha256"] == actual["report_sha256"]
                and image["probe"]["external_access"] is False and image["probe"]["bind_passed"] is True
                and image["probe"]["checked"] == dict(ospim_pcr1=0x03010101, pads=10, prescaler=4, mdma_request=22),
                "binding record mismatch " + key)
        rows.append(dict(rx=rx, source_sha256=actual["source_sha256"], ioc_sha256=actual["ioc_sha256"],
                         report_sha256=actual["report_sha256"], rebuilt=actual["sha256"]))
    return dict(part=record["part"], package="LQFP144", acceptance_sha256=digest(raw),
                resource_boot_sha256=digest(boot_raw), projects=rows, parameters=EXPECTED,
                scope="two_ospi_projects_only", archived_images_executed=False)


def cpu_test(wheel, fixture):
    try:
        raw = run_isolated(wheel, fixture, HERE/"linear19_model.py", capture=True)
    except subprocess.CalledProcessError as exc:
        if not exc.output:
            raise
        detail = json.loads(exc.output)
        stage = detail.get("steps", [{}])[-1] if detail.get("steps") else {}
        first = stage.get("result", {}).get("first")
        raise ValueError(dict(index=stage.get("index"), case=stage.get("case"), first=first,
                              error=detail.get("error", "CPU failed"))) from exc
    return json.loads(raw)


def collect(args, work, stages):
    stages.append("rebuild_sparse")
    previous = legacy(work, args.st_root)
    stages.append("link_linear")
    fixture, elf = linear(work)
    data, meta = create_tape(work)
    modules = [Path(__file__), HERE/"linear19.c", HERE/"linear19_model.py", HERE/"model.py", HERE/"lab.c",
               HERE/"lab.ld", HERE/"arm_cluster.py", HERE/"test_ospi.py", HERE.parent/"test_boot.py",
               HERE.parent/"m7/boot_model.py", HERE.parent/"replay.py", HERE.parent/"replay.c",
               HERE.parent/"mock_windows.h", ROOT/"firmware/port/ospi.c", ROOT/"firmware/port/ospi.h"]
    stages.append("isolated_cpu")
    report = cpu_test(args.wheel, fixture)
    stages.append("compare_bytes")
    payloads = verify_cpu(report, elf, data, meta)
    good, short = [s["result"] for s in report["steps"][:2]]
    boards = None
    if args.suite:
        stages.append("compare_linux_projects")
        boards = compare_boards(args.st_root, args.suite, work, good["bound"])
    detail = dict(SCOPE, evidence=report, linux=boards, previous=previous, payloads=payloads, tape=meta,
                  peer_sha256=digest((fixture/"peer.so").read_bytes()), wheel_sha256=DIGEST,
                  compiler=port.run(work, "arm-none-eabi-gcc", "--version").splitlines()[0],
                  sources={p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in modules})
    raw = encode(detail).encode()
    bound = good["bound"]
    summary = dict(SCOPE, ok=True, linear_elf_sha256=elf, old_elf_matches=list(previous),
                   device_bits=bound["device_bits"], wire_address_bits=bound["read_address_bits"],
                   kernel_hz=bound["kernel_hz"], prescaler=bound["prescaler"],
                   nominal_bus_hz=bound["nominal_bus_hz"], controller="OCTOSPI1", mdma_channel=0,
                   mdma_request=bound["mdma_request"], windows=len(bound["window_base"]), window_bytes=N,
                   linux_projects=2 if boards else 0, steps=len(report["steps"]),
                   binding_rejections=len(report["steps"])-2, committed=good["arm_commits"],
                   segments=good["arm_segments"], checkpoint_bytes=good["checkpoint_bytes"],
                   last_address=max(s["address"]+s["moved"]-1 for s in good["segments"]),
                   successful_store_retries=len(good["retries"]), short_write_bytes=short["arm_write_bytes"],
                   short_write_error=short["first"]["code"], short_flush_bytes=short["flush_bytes"],
                   short_flush_error=struct.unpack_from("<H", bytes.fromhex(short["denied_flush"]), 16)[0],
                   evidence_sha256=digest(raw))
    return {"evidence.json": raw, "summary.json": encode(summary).encode()}


def direct_folder(path):
    folder = path.absolute()
    require(".." not in folder.parts and not any(p.is_symlink() for p in [folder, *folder.parents]),
            "expected a direct directory path")
    return folder


def main(stages):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--st-root", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--suite", type=Path, help="optional read-only Linux H723ZE suite")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="write to a new directory")
    mode.add_argument("--verify", type=Path, help="rebuild and compare an existing two-file report")
    args = parser.parse_args()
    args.st_root = args.st_root.resolve(strict=True)
    require(args.wheel.name == WHEEL and digest(read_file(args.wheel, 16 << 20)) == DIGEST, "unrecognized wheel")
    if args.suite:
        args.suite = direct_folder(args.suite)
        require(args.suite.is_dir(), "missing Linux suite")
    if args.output:
        args.output = direct_folder(args.output)
        require(not args.output.exists() and not args.output.is_relative_to(args.st_root)
                and not (args.suite and args.output.is_relative_to(args.suite)), "expected a new result directory")
    if args.verify:
        args.verify = direct_folder(args.verify)
        require({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json"}, "report file set")
    with TemporaryDirectory(prefix="linear19-") as tmp:
        files = collect(args, Path(tmp), stages)
    if args.verify:
        stages.append("verify_report")
        for name, raw in files.items():
            require(read_file(args.verify/name, 2 << 20) == raw, "fresh reconstruction differs at " + name)
    if args.output:
        stages.append("publish")
        with publish(args.output) as out:
            for name, raw in files.items():
                (out/name).write_bytes(raw)
    print(files["summary.json"].decode(), end="")


if __name__ == "__main__":
    history = ["inputs"]
    try:
        main(history)
    except (Invalid, OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        error = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else str(exc)[:1024]
        print(encode(dict(SCOPE, ok=False, stages=history, failure=history[-1], error=error)),
              file=sys.stderr, end="")
        sys.exit(2)
