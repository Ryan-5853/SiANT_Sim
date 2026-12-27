"""Join generated HAL initialization, four CPU models, live DDR readings and an independent CPU reference."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

from check_feedback import ROOT, arguments, run, verify_chain
from feedback_matrix import check_host, check_oracles, digest, same
from siant_image import read_json, require

sys.path.insert(0, str(ROOT/"tests/firmware/m7"))
import h723_clock

SCHEMA = "siant-hal19-feedback-v1"
INIT = ["ExitRun0Mode", "SystemInit", "main", "HAL_OSPI_Init", "HAL_OSPI_MspInit",
        "HAL_MDMA_Init", "HAL_UART_Init", "HAL_UART_MspInit"]
PADS = {**dict.fromkeys(("PD11", "PD12", "PD13", "PE2", "PF10"), 9),
        **dict.fromkeys(("PE7", "PE8", "PE9", "PE10", "PG6"), 10)}
BOUND = dict(chip_select_high=2, device_bits=19, kernel_hz=260000000, mdma_base=0x52000040,
             mdma_request=22, nominal_bus_hz=65000000, ospi_base=0x52005000, peer_max_hz=65000000,
             prescaler=4, read_address_bits=24, write_address_bits=24, window_bytes=65536,
             window_base=[i << 16 for i in range(8)],
             registers=dict(ccr=0, cr=1, ctbr=22, ctcr=2, dcr1=(18 << 16) | 0x108, dcr2=3))


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def check_origin(suite, header, rx):
    meta = header["hal19"]
    acceptance = suite/"acceptance.json"
    path = f"ospi/ospi-rx{rx}"
    project = read_json(acceptance.read_bytes())["projects"][path]
    same(meta["source"], dict(rx=rx, rebuilt=project["sha256"],
                              **{k: project[k] for k in ("report_sha256", "ioc_sha256", "source_sha256")}),
         "the generated input or rebuilt project has changed")
    same(meta["pads"], PADS, "OSPI pins")
    require(meta["acceptance_sha256"] == file_hash(acceptance) and
            meta["resource_boot_sha256"] == file_hash(suite/"ospi/resource-boot.json") and
            project["ioc_sha256"] == file_hash(suite/path/"SiANT_H723ZE/SiANT_H723ZE.ioc") and
            project["report_sha256"] == file_hash(suite/path/"ospi-resources.json") and
            meta["wrapper_sha256"] == file_hash(ROOT/"tests/firmware/port/feedback_hal19_node.c"),
            "incorrect source or board binding")
    require(header["firmware"] == "test_only" and header["callbacks"] == "foreground" and
            type(header["uart_rx_stream"]) is int and header["uart_rx_stream"] == rx and
            set(header["drivers"]) == {"ospi", "mdma"} and header["elf_sha256"] != meta["base_elf_sha256"],
            "unexpected firmware role")
    for h in [header["elf_sha256"], header["sdk_sha256"], *header["drivers"].values(),
              *meta["objects"].values(), *(v for k, v in meta.items() if k.endswith("_sha256"))]:
        digest(h)


def minimum_transfers(nbytes, segments):
    """Minimum committed 64 KiB windows compatible with this 4 KiB segment count."""
    require(0 < segments <= nbytes <= 4096*segments, "bad directional segment count")
    # All but the final segment of each window are full. At most 4095 bytes
    # per commit can be unused in that final segment.
    return max((segments+15)//16, (4096*segments-nbytes+4094)//4095)


def check_node(node, index, rx, host):
    received = host["mcu_bytes"]["by_node"][index]
    replies = host["workload_by_endpoint"][str(index)] + 2
    require(type(node["node_id"]) is type(node["uart_rx_stream"]) is int
            and node["node_id"] == index and node["uart_rx_stream"] == rx and node["unset_node_rejected"] is True,
            "incorrect node")
    same(node["init"], INIT, "wrong HAL initialization")
    same(node["bound"], BOUND, "OSPI1 and MDMA0 binding changed")
    same(node["enabled"], sorted([11+rx, 12, 39]), "NVIC lines")
    same(node["irq_calls"], {"15": 1, "28": replies, "55": replies, str(27+rx): received//2048}, "IRQ count")
    same([node["uart_received"], node["uart_replies"], node["uart_wraps"]],
         [received, replies, received//2048], "UART totals disagree with frame lengths")
    regs = node["clock_registers"]
    require(len(regs) == 24 and regs["FLASH_ACR"] == 0x33, "missing clocks or incorrect Flash state")
    same(node["clocks"], h723_clock.verify(regs), "clock decode")
    digest(node["register_trace_sha256"])
    s = node["hal_state"]
    require(len(s) == 20 and all(type(n) is int for n in s) and
            all(type(node[k]) is int and node[k] > 0 for k in ("commits", "segments", "read_bytes", "write_bytes"))
            and s[0] == s[1] == node["commits"] and s[3] + s[4] == s[7] == s[8] == node["segments"]
            and s[7] >= s[0] and not any(s[j] for j in (2, 5, 6, 9, 12, 13, 14, 15, 17, 18, 19))
            and s[10] == 1 and s[16] == 65535 and s[11] > 0, "unbalanced or failed OSPI state")
    # Each node receives two one-record startup frames (REPORT, RESET).
    # The successful instruction counter excludes both. Compare it with a
    # different source even if diagnostic and hal_state were altered together.
    require(received == 20*replies + 32*(2+s[11]) and s[11] >= s[0],
            "HAL instruction count disagrees with MCU frame bytes")
    rx_min = minimum_transfers(node["read_bytes"], s[3])
    tx_min = minimum_transfers(node["write_bytes"], s[4])
    require(rx_min + tx_min <= s[0], "too few windows for RX/TX data")
    same(node["diagnostic"], [0x5349414e, index, 3, 0, 0, s[11], 0], "diagnostic changed")


def verify(report, suite, rx):
    require(type(rx) is int and rx in (0, 2) and report["schema"] == SCHEMA and
            report["transport"] == f"hal-rx{rx}" and not report["arm"] and
            report["hardware_verified"] is report["deployable"] is report["timed"] is False, "wrong HAL test")
    header, extra = report["hal"]["image"], report["hal"]["extra"]
    config, host = report["config"], report["host"]
    real = config["model"] == "smollm2"
    check_host(host, config, real)
    check_oracles(report, real)
    require(not extra.keys() & host.keys(), "duplicate transport fields")
    check_origin(suite, header, rx)
    detail = extra["hal19"]
    for info in (header, detail):
        require(info["node_id_source"] == "test_wrap" and info["physical_protocol"] is None and
                info["hardware_verified"] is info["deployable"] is info["startup"] is info["external_access"] is False,
                "incorrect hardware or startup claim")
    require(type(extra["cpu_model"]) is type(extra["uart_rx_stream"]) is int
            and extra["cpu"] == "cortex-m7" and extra["cpu_model"] == 10 and extra["mmio"] == "synthetic"
            and extra["control"] == "host_c" and extra["console"] == "hal_usart3" and
            extra["uart_rx_stream"] == rx and extra["uart_resource_sha256"] == header["hal19"]["uart_resource_sha256"]
            and detail["elf_sha256"] == header["elf_sha256"], "wrong model or UART")
    nodes = detail["nodes"]
    require(len(nodes) == 4, "wrong node count")
    for index, node in enumerate(nodes):
        check_node(node, index, rx, host)
    digest(extra["transport_sha256"])
    for field in ("commits", "segments", "read_bytes", "write_bytes"):
        target = dict(commits="dma_commits", segments="dma_segments", read_bytes="load_bytes",
                      write_bytes="store_bytes")[field]
        same(extra["arm_"+field], host[target], "CPU transport "+field)
        same(sum(n[field] for n in nodes), host[target], "HAL "+field)
    for k in ("received", "replies", "wraps"):
        same(extra["uart_"+k], host["mcu_bytes"][k], "UART "+k)
    replies = host["mcu_bytes"]["replies"]
    same([extra["arm_frames"], extra["arm_workload_batches"], extra["arm_probes"]],
         [replies, replies-8, 3*extra["arm_commits"]], "incorrect frame or external ticket count")


def match_native(report, native):
    """The native console and HAL must agree on every byte of their common traffic."""
    for k in ("config", "converter", "host", "posthoc", "reference"):
        same(report[k], native[k], "native differs in "+k)
    hal = report["hal"]["extra"]
    rx = hal["uart_rx_stream"]
    other = next(x["extra"] for x in native["arm"] if x["image"]["uart_rx_stream"] == rx)
    require(other["console"] == "native_usart3" and hal["console"] == "hal_usart3", "wrong consoles")
    same({k: v for k, v in hal.items() if k not in ("hal19", "console")},
         {k: v for k, v in other.items() if k != "console"}, "native and HAL transport differs")


def negative_checks(report, suite, rx):
    for path, value in [
        (("image", "startup"), True), (("image", "physical_protocol"), "unknown"),
        (("image", "hal19", "source", "ioc_sha256"), "0"*64), (("image", "hal19", "pads", "PG6"), 9),
        (("extra", "console"), "native_usart3"), (("extra", "arm_commits"), 0),
        (("extra", "hal19", "external_access"), True), (("extra", "hal19", "nodes", 1, "node_id"), 0),
        (("extra", "hal19", "nodes", 0, "bound", "device_bits"), 24),
        (("extra", "hal19", "nodes", 0, "bound", "window_base", -1), 0),
        (("extra", "hal19", "nodes", 1, "clocks", "uart_hz"), 60000000),
        (("extra", "hal19", "nodes", 1, "clock_registers", "FLASH_ACR"), 3),
        (("extra", "hal19", "nodes", 2, "irq_calls", "55"), 0),
        (("extra", "hal19", "nodes", 2, "uart_wraps"), -1),
        (("extra", "hal19", "nodes", 3, "read_bytes"), 0),
        (("extra", "hal19", "nodes", 3, "hal_state", 1), 0),
    ]:
        changed = deepcopy(report)
        target = changed["hal"]
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        try:
            verify(changed, suite, rx)
        except ValueError:
            continue
        raise AssertionError(f"accepted altered HAL field {path}")
    for name in ("extra probe", "missing probe", "joint counters", "direction"):
        changed = deepcopy(report)
        extra = changed["hal"]["extra"]
        n = extra["hal19"]["nodes"][0]
        if name == "joint counters":
            n["hal_state"][11] += 1
            n["diagnostic"][5] += 1
        elif name == "direction":
            n["hal_state"][3] += n["hal_state"][4]
            n["hal_state"][4] = 0
        else:
            extra["arm_probes"] += 1 if name == "extra probe" else -1
        try:
            verify(changed, suite, rx)
        except ValueError:
            continue
        raise AssertionError(f"accepted altered HAL accounting: {name}")


def main():
    p = arguments()
    p.description = __doc__
    p.add_argument("--suite", required=True, type=Path)
    p.add_argument("--rx", required=True, type=int, choices=(0, 2))
    p.add_argument("--negative-checks", action="store_true")
    args = p.parse_args()
    require(args.transport == "host" and args.st_root and args.wheel, "use --rx, --st-root and --wheel")
    require(not args.output or not args.output.exists(), "output exists")
    # The oracle runs in the parent. Only the locked prompt and weights cross the isolation boundary.
    host_args = argparse.Namespace(**(vars(args) | dict(st_root=None, wheel=None, output=None)))
    report = run(host_args)
    sys.path.insert(0, str(ROOT/"tests/firmware/port"))
    from feedback_hal19 import run_hal

    header, observed = run_hal(args.engine.absolute(), args.manifest.absolute() if args.manifest else None,
                               report["config"], args.st_root.absolute(), args.wheel.absolute(),
                               args.suite.absolute(), args.rx)
    verify_chain(report["config"], observed)
    for k, v in report["host"].items():
        same(observed[k], v, "HAL/C difference at "+k)
    extra = {k: v for k, v in observed.items() if k not in report["host"]}
    report.update(schema=SCHEMA, transport=f"hal-rx{args.rx}", hal=dict(image=header, extra=extra))
    verify(report, args.suite, args.rx)
    if args.negative_checks:
        negative_checks(report, args.suite, args.rx)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(report, out, indent=2, allow_nan=False)
            out.write("\n")
    print("matched HAL19", args.rx, observed["arm_frames"], observed["transport_sha256"], flush=True)


if __name__ == "__main__":
    main()
