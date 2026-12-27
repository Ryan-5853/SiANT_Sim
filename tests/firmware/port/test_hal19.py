"""Rebuild RX0/RX2 vendor projects, exercise a new vectorless HAL test ELF per route on M7."""
import argparse
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

from test_linear19 import (port, compare_boards, direct_folder, DIGEST, WHEEL, run_isolated, require,
                           ROOT, HERE, Invalid, encode, publish, read_file, digest, X, frame, instruction)

INTEGRATION = ROOT/"tests/integration"
HAL = ROOT/"tools/boards/hal/board_hal.c"
M7 = HERE.parent/"m7"
sys.path.insert(0, str(INTEGRATION))
from check_hal_clock import idle_loop

SCOPE = dict(schema_version=1, kind="siant-hal19-cpu", cpu="Cortex-M7", mmio="synthetic",
             hardware_verified=False, deployable=False, flashed=False, external_access=False,
             physical_protocol=None, measured_bandwidth=None, firmware="test_only", startup=False,
             initialization="direct_ExitRun0Mode_SystemInit_generated_main", irq_delivery="symbol_calls")
P = 64
PARAMETERS = dict(device_bits=19, kernel_hz=260000000, nominal_bus_hz=65000000, prescaler=4, mdma_request=22)
# Use only these object files from the just-verified isolated vendor rebuilds.
# Exclude the reset assembly, syscalls, sysmem and unrelated peripheral drivers.
VENDOR = ["main", "stm32h7xx_it", "stm32h7xx_hal_msp", "system_stm32h7xx", "stm32h7xx_hal"] + [
    "stm32h7xx_hal_" + key for key in "cortex dma dma_ex gpio mdma ospi pwr pwr_ex rcc rcc_ex uart uart_ex".split()]
SOURCES = [HERE/"hal19.c", HAL, ROOT/"firmware/port/console.c", ROOT/"firmware/port/ospi.c"]
MODULES = [HERE/"model.py", HERE/"linear19_model.py", INTEGRATION/"hal_model.py", M7/"h723_clock.py"]


def link(work, folder, rx, pads):
    root = work/f"ospi/ospi-rx{rx}"
    source = root/"SiANT_H723ZE"
    objects = []
    for key in VENDOR:
        obj, = (root/"build").rglob(key+".c.obj")
        require(obj.is_file() and not obj.is_symlink(), "missing trusted object " + key)
        objects.append(obj)
    uart = port.uart_config(folder, rx)
    flags = [*port.FLAGS, "-DSTM32H723xx", "-DUSE_HAL_DRIVER", "-DUSE_PWR_LDO_SUPPLY", "-DSIANT_TEST_HAL19",
             "-I", folder, "-I", ROOT/"firmware/port", "-I", ROOT/"firmware/h723"]
    for include in ("Inc", "Drivers/STM32H7xx_HAL_Driver/Inc", "Drivers/STM32H7xx_HAL_Driver/Inc/Legacy",
                    "Drivers/CMSIS/Device/ST/STM32H7xx/Include", "Drivers/CMSIS/Include"):
        flags.extend(("-I", source/include))
    for src in SOURCES:
        objects.append(folder/(src.stem+".o"))
        port.run(folder, "arm-none-eabi-gcc", *flags, "-c", src, "-o", objects[-1])
    out = folder/"fixture"
    out.mkdir()
    path = out/"port.elf"
    calls = ["ExitRun0Mode", "SystemInit", "hal_prepare", "hal_service", "SysTick_Handler", "USART3_IRQHandler",
             *uart["handlers"].values()]
    port.run(folder, "arm-none-eabi-gcc", *port.ARCH, "-nostdlib", "-Wl,--gc-sections,--build-id=none",
             *["-Wl,-u," + k for k in calls], "-T", HERE/"hal19.ld", *objects, work/port.LIBRARY,
             "-lm", "-lc", "-lgcc", "-o", path)
    raw = path.read_bytes()
    entry, _, sections, symbols = port.unpack_elf(raw)
    required = {*calls, "main", "HAL_OSPI_Init", "HAL_MDMA_Init", "HAL_UART_Init", "HAL_UART_Receive_DMA",
                "HAL_UART_Transmit_DMA", "HAL_OSPI_MspInit", "HAL_UART_MspInit", "HAL_UART_IRQHandler",
                "HAL_DMA_IRQHandler", "HAL_OSPI_Command", "HAL_MDMA_Start_IT", "HAL_MDMA_IRQHandler",
                "HAL_OSPI_Receive_DMA", "HAL_OSPI_Transmit_DMA", "HAL_OSPI_IRQHandler", "fw_ospi_bind",
                "fw_hal_take", "fw_console_poll", "board_init", "board_send", "board_receive", "board_fatal",
                "lab_decide", "lab_isolate", "lab_clock", "hospi1", "huart3", "hmdma_octospi1_fifo_th"}
    forbidden = {"Reset_Handler", "g_pfnVectors", "siant_check_ospi", f"DMA1_Stream{2-rx}_IRQHandler"}
    require(required <= symbols.keys() and not forbidden.intersection(symbols) and entry == symbols["main"],
            "unexpected test symbols " + str(sorted(required.difference(symbols))))
    require(set(sections) == {".text", ".data", ".bss", ".axi_pool", ".dtcm_pool", ".valid", ".dma_rx", ".dma_tx"}
            and sections[".text"]["base"] == 0x08000400 and
            all(v["noload"] == (k not in (".text", ".data")) for k, v in sections.items()), "unexpected layout")
    for name, dma in uart["resource"]["dma"].items():
        s = sections[".dma_" + name]
        require((s["base"], s["bytes"]) == (dma["address"], dma["bytes"]), "DMA region changed")
    code = sections[".text"]
    dump = port.run(folder, "arm-none-eabi-objdump", "-d", path)
    success = idle_loop(dump, bytes(1024) + raw[code["offset"]:code["offset"]+code["bytes"]])
    image = dict(sha256=digest(raw), sections=sections, symbols=symbols, success=success, uart=uart, pads=pads)
    (out/"port.json").write_text(encode(image))
    for module in MODULES:
        shutil.copyfile(module, out/module.name)
    return out, dict(elf_sha256=image["sha256"], sections=sections, success=success,
                     objects={obj.name: digest(obj.read_bytes()) for obj in objects},
                     uart_sha256=uart["resource_sha256"], entry=entry, reset_vector=False,
                     fixture_manifest_sha256=digest((out/"port.json").read_bytes()))


def capture(work):
    """One small deterministic workload, plus the control checks for a short write."""
    data = [bytes((17*j + seed) & 255 for j in range(P)) for seed in (0x53, 0xc7)]
    rows = []

    def request(ep, seq, op, *args, epoch=1):
        return frame(ep, epoch, seq, [instruction(op, *args)]).hex()

    def response(ep, seq, code=0, detail=0, epoch=1):
        a, b = ((8, 65536) if ep == 128 else (262144, 98304)) if not epoch else (0, 0)
        ack = struct.pack("<HH7I", code, 0 if code else 65535, int(not code), detail, 0, 0, 0, a, b)
        return frame(ep, epoch, seq, [ack], kind=255 if code else 129).hex()

    def send(label, ep, seq, op, *args, epoch=1):
        rows.append(dict(label=label, command=request(ep, seq, op, *args, epoch=epoch),
                         expected=response(ep, seq, epoch=epoch)))

    for epoch in (0, 1):
        for ep in (0, 128):
            send("reset" if epoch else "report", ep, 0, 3-epoch, epoch=epoch)
    for i, payload in enumerate(data):
        rows.append(dict(label=f"seed {i}", command=f"W {i*P} {payload.hex()}", expected="ok"))
    for i, (src, dst) in enumerate(((0, 7), (7, 0))):
        g = i + 1
        send(f"prefetch {src}", 128, 1+3*i, 0x80, src, g, i*P, 0, P)
        send(f"load {src}", 0, 1+2*i, 0x10, X, src, g, P)
        send(f"reserve {dst}", 128, 2+3*i, 0x81, dst, g, P)
        send(f"store {dst}", 0, 2+2*i, 0x11, X, dst, g, P)
        send(f"flush {dst}", 128, 3+3*i, 0x82, dst, g, (2+i)*P, 0, P)
    for i, payload in enumerate(data):
        rows.append(dict(label=f"checkpoint {i}", command=f"R {(2+i)*P} {P}", expected=payload.hex()))
    layout = dict(nodes=1, windows=8, window_bytes=65536, axi_bytes=262144, dtcm_bytes=98304,
                  ddr_bytes=4*P, objects=[dict(offset=i*P, bytes=P, writable=i>=2) for i in range(4)])
    raw = b"".join((json.dumps(r)+"\n").encode() for r in rows)
    meta = dict(schema_version="0.1", isa_version="0.1", numeric=True, timed=False,
                model_id="hal19", precision="w8a8", positions=1, input_ids=[0],
                locals=[dict(address=X, bytes=P, allocated_bytes=P)], windows_per_node=8,
                ddr_capacity_bytes=4*P, commands=18, workload_batches=10,
                seed_bytes=2*P, checkpoint_bytes=2*P, replay_sha256=digest(raw),
                layout_sha256=digest(encode(layout).encode()))
    out = work/"capture"
    out.mkdir()
    (out/"layout.json").write_text(encode(layout))
    (out/"metadata.json").write_text(encode(meta))
    (out/"replay.jsonl").write_bytes(raw)
    # The poisoned window makes replay_idle false. Probe availability via
    # independent control frames on an unused window, not a global idle check.
    checks = [[rows[15]["command"], response(128, 6, 11, 0)]]
    for j in range(P):
        at = 3*P + j
        checks.append([request(128, 7+j, 0x80, 1, 1, at, 0, 1), response(128, 7+j, 10, at)])
    checks.append([request(128, 7+P, 0x80, 1, 1, 2*P, 0, P), response(128, 7+P)])
    challenge = dict(no_hook=response(0, 1, 14, 3), short=response(0, 4, 14, 4), checks=checks)
    return out, meta, data, challenge


def execute(wheel, out):
    try:
        raw = run_isolated(wheel, out, HERE/"hal19_model.py", capture=True)
    except subprocess.CalledProcessError as exc:
        if not exc.output:
            raise
        detail = json.loads(exc.output)
        last = (detail.get("steps") or [{}])[-1]
        result = last.get("result", {})
        raise ValueError(dict(index=last.get("index"), case=last.get("case"), first=result.get("first"),
                              error=detail.get("error"), replay_error=result.get("error"))) from exc
    return json.loads(raw)


def check_route(rx, image, cpu, meta, data, challenge):
    require(cpu["ok"] and cpu["elf_sha256"] == image["elf_sha256"] and len(cpu["steps"]) == 3,
            "wrong ELF or incomplete CPU run")
    good, short, denied = [step["result"] for step in cpu["steps"]]
    for i, (step, case) in enumerate(zip(cpu["steps"], ("positive", "short", "no_hook"), strict=True), 1):
        r = step["result"]
        require(step["ok"] and step["index"] == i and step["case"] == case, "unexpected step " + case)
        require(r["uart_rx_stream"] == rx and r["uart_tx_stream"] == 1 and r["uart_sha256"] == image["uart_sha256"]
                and r["enabled"] == sorted([11+rx, 12, 39]) and r["clocks"]["actual_baud"] == 3000000,
                "UART route mismatch " + case)
        require(r["init"] == good["init"] and r["bound"] == good["bound"] and
                all(r["bound"][k] == v for k, v in PARAMETERS.items()), "wrong peripheral pair " + case)
        require(r["hal_state"][11] == r["diagnostic"][5] == r["dma_commits"] and
                not any(r["hal_state"][12:16]) and not any(r["hal_state"][17:]), "lease or error " + case)
    require(good["ok"] and good["replay_sha256"] == meta["replay_sha256"] and
            good["checkpoints_sha256"] == digest(b"".join(data)) and good["flush_bytes"] == 2*P,
            "checkpoint differs")
    for r, lost in ((good, 0), (short, 1)):
        require(r["dma_commits"] == r["arm_commits"] == 4-lost and r["hal_state"][:5] == [4, 4-lost, lost, 2, 2-lost]
                and r["hal_state"][7:10] == [4-lost, 4-lost, lost] and r["arm_frames"] == 6
                and r["arm_segments"] == r["dma_segments"] == 4 and r["load_bytes"] == r["arm_read_bytes"] == 2*P
                and r["store_bytes"] == r["arm_write_bytes"] == 2*P-lost, "callback or traffic counts")
        require([(d["seq"], d["count"]) for d in r["duplicates"]] == [(2, 34), (4, 1)], "missing STORE retries")
        require(r["commands_ir"] == [0x5aa5, 0xa55a]*2, "missing or extra OSPI commands")
        for i, (window, seg, lease) in enumerate(zip((0, 7, 7, 0), r["segments"], r["releases"], strict=True)):
            read, moved = i % 2 == 0, P-int(lost and i == 3)
            ends = (0x52005050, 0x24000000) if read else (0x24000000, 0x52005050)
            require(lease == dict(seq=i+1, window=window, generation=1+i//2, requested=P,
                                  read=read, commit=moved == P, moved=moved), f"lease {i+1}")
            require(seg == dict(read=read, address=window*65536, bytes=P, ir=r["commands_ir"][i], ccr=0x04002414,
                                ctcr=8 if read else 2, source=ends[0], destination=ends[1], request=22,
                                moved=moved, payload=data[i//2][:moved].hex()), f"segment {i+1}")
    checks = challenge["checks"]
    require(short["flush_bytes"] == P and short["prefetch_bytes"] == 3*P
            and short["duplicates"][-1]["reply"] == challenge["short"] and short["publication_checks"] == P+2
            and short["publication_sha256"] == digest(b"".join(bytes.fromhex(v) for _, v in checks)),
            "failed STORE publication status")
    require(not denied["commands_ir"] and not denied["segments"] and not denied["releases"]
            and not any(denied[k] for k in ("dma_commits", "dma_segments", "load_bytes", "store_bytes", "flush_bytes")),
            "authorization hook absent but transfer observed")
    return dict(rx=rx, elf_sha256=image["elf_sha256"], uart_replies=good["uart_replies"],
                uart_wraps=good["uart_wraps"], store_retries=sum(item["count"] for item in good["duplicates"]),
                segments=good["dma_segments"], commits=good["dma_commits"], checkpoint_bytes=good["checkpoint_bytes"],
                short_store_moved=short["segments"][-1]["moved"], short_store_error=short["first"]["code"],
                short_flush_error=struct.unpack_from("<H", bytes.fromhex(checks[0][1]), 16)[0],
                unpublished_bytes=len(checks)-2, prior_prefetch_succeeded=True, no_hook_error=denied["first"]["code"],
                no_hook_commands=len(denied["commands_ir"]))


def collect(args, work, stages):
    stages.append("rebuild_linux_sources")
    vendor = compare_boards(args.st_root, args.suite, work, PARAMETERS)
    stages.append("build_sdk")
    sdk = port.library(work)
    tape, meta, data, challenge = capture(work)
    routes, summary = [], []
    for source in vendor["projects"]:
        rx = source["rx"]
        stages.append(f"link_rx{rx}")
        report = read_file(args.suite/f"ospi/ospi-rx{rx}/ospi-resources.json", 2 << 20)
        require(digest(report) == source["report_sha256"], "OSPI report changed")
        pads = {k: v["af"] for k, v in json.loads(report)["pins"].items()}
        folder = work/f"rx{rx}"
        folder.mkdir()
        out, image = link(work, folder, rx, pads)
        require(image["elf_sha256"] != source["rebuilt"]["SiANT_H723ZE.elf"], "expected a separate image")
        port.add_cluster(out, tape)
        (out/"challenge.json").write_text(encode(challenge))
        stages.append(f"isolated_cpu_rx{rx}")
        cpu = execute(args.wheel, out)
        stages.append(f"check_rx{rx}")
        summary.append(check_route(rx, image, cpu, meta, data, challenge))
        routes.append(dict(rx=rx, source_sha256=source["source_sha256"], pads=pads, image=image, cpu=cpu,
                           peer_sha256=digest((out/"peer.so").read_bytes())))
    a, b = routes
    require(a["image"]["elf_sha256"] != b["image"]["elf_sha256"] and
            a["image"]["objects"]["system_stm32h7xx.c.obj"] == b["image"]["objects"]["system_stm32h7xx.c.obj"] and
            all(a["image"]["objects"][key] != b["image"]["objects"][key]
                for key in ("main.c.obj", "stm32h7xx_it.c.obj", "stm32h7xx_hal_msp.c.obj")) and
            a["peer_sha256"] == b["peer_sha256"], "route identity")

    def common(step):
        ignore = {"uart_rx_stream", "uart_sha256", "irq_calls", "enabled"}
        return {k: v for k, v in step["result"].items() if k not in ignore}

    for sa, sb in zip(a["cpu"]["steps"], b["cpu"]["steps"], strict=True):
        require(common(sa) == common(sb), "RX0/RX2 divergence " + sa["case"])
    modules = [*SOURCES, *MODULES, HERE/"hal19.ld", Path(__file__), HERE/"hal19_model.py", HERE/"test_linear19.py",
               HERE/"arm_cluster.py", HERE/"test_ospi.py", HERE.parent/"test_boot.py", M7/"boot_model.py",
               HERE.parent/"replay.py", HERE.parent/"replay.c", HERE.parent/"mock_windows.h", HERE.parent/"test_m7.py",
               INTEGRATION/"check_hal_clock.py", ROOT/"firmware/h723/board.h", ROOT/"firmware/port/ospi.h",
               ROOT/"firmware/port/console.h", ROOT/"tools/boards/board_suite.py"]
    evidence = dict(SCOPE, linux=vendor, routes=routes, tape=meta, payloads=[v.hex() for v in data], challenge=challenge,
                    wheel_sha256=DIGEST, sdk_sha256=sdk["archive_sha256"],
                    compiler=port.run(work, "arm-none-eabi-gcc", "--version").splitlines()[0],
                    sources={p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in modules})
    raw = encode(evidence).encode()
    result = dict(SCOPE, ok=True, evidence_sha256=digest(raw), routes=summary, linux_projects=len(routes),
                  steps=sum(len(row["cpu"]["steps"]) for row in routes),
                  controller="OCTOSPI1", mdma_channel=0, wire_address_bits=24, **PARAMETERS)
    return {"evidence.json": raw, "summary.json": encode(result).encode()}


def main(stages):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--st-root", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--suite", type=Path, required=True, help="read-only Linux H723ZE suite")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="write to a new directory")
    mode.add_argument("--verify", type=Path, help="rebuild and compare an existing two-file report")
    args = parser.parse_args()
    args.st_root = args.st_root.resolve(strict=True)
    require(args.wheel.name == WHEEL and digest(read_file(args.wheel, 16 << 20)) == DIGEST, "unrecognized wheel")
    args.suite = direct_folder(args.suite)
    require(args.suite.is_dir(), "missing Linux suite")
    if args.output:
        args.output = direct_folder(args.output)
        require(not args.output.exists() and not args.output.is_relative_to(args.st_root)
                and not args.output.is_relative_to(args.suite), "expected a new result directory")
    if args.verify:
        args.verify = direct_folder(args.verify)
        require({p.name for p in args.verify.iterdir()} == {"summary.json", "evidence.json"}, "report file set")
    with TemporaryDirectory(prefix="hal19-") as tmp:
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
