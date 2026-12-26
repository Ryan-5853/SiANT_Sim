#!/usr/bin/env python3
"""Generate or audit two H723ZE CubeMX resource experiments. No real external memory protocol."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

import cubemx_lab as lab
from cubemx_lab import NAME, ROOT, digest, require
import cubemx_command as bridge
import cubemx as checks
import config
from ioc import properties, inspect_ioc, read_file
from project import vectors
from st_check import compile_evidence, pins, read_db
from st_data import data_candidates

TESTS = ROOT/"tests/integration"
VENDOR = {
    0: "388b4bcaaaae982cbc9f22806f078d24fb948c27be2a56f24bf72e7520cc7a17",
    2: "285e729ec59c541c081f77053b940d2fd5614307f5662804b4260b793e32c702",
}
PINS = dict(zip(("PD11", "PD12", "PE2", "PD13", "PE7", "PE8", "PE9", "PE10", "PF10", "PG6"),
                ("IO0", "IO1", "IO2", "IO3", "IO4", "IO5", "IO6", "IO7", "CLK", "NCS"), strict=True))
REQUIRED = {"Mcu.PinsNb": "18", "Mcu.IPNb": "9", "NVIC.ForceEnableDMAVector": "false",
            "VP_OCTOSPI1_VS_octo.Mode": "octo_mode", "OCTOSPI1.ClockPrescaler": "4",
            "OCTOSPI1.DeviceSize": "19", "OCTOSPI1.FifoThreshold": "1", "OCTOSPI1.ChipSelectHighTime": "2",
            "Mdma.RequestSetsNb": "1", "Mdma.RequestSet0": "MDMA_Channel0",
            "Mdma.MDMA_Channel0.RequestsNb": "1", "Mdma.MDMA_Channel0.Request0": "OCTOSPI1_FIFO_TH"}
CHANNEL = "Mdma.MDMA_Channel0.OCTOSPI1_FIFO_TH.0."
DMA = dict(Instance="MDMA_Channel0", TransferTriggerMode="MDMA_BUFFER_TRANSFER", Priority="MDMA_PRIORITY_LOW",
           SourceDataSize="MDMA_SRC_DATASIZE_BYTE", DestDataSize="MDMA_DEST_DATASIZE_BYTE",
           SourceInc="MDMA_SRC_INC_BYTE", DestinationInc="MDMA_DEST_INC_DISABLE",
           Endianness="MDMA_LITTLE_ENDIANNESS_PRESERVE", SourceBurst="MDMA_SOURCE_BURST_SINGLE",
           DestBurst="MDMA_DEST_BURST_SINGLE", DataAlignment="MDMA_DATAALIGN_RIGHT",
           BufferTransferLength="1", SourceBlockAddressOffset="0", DestBlockAddressOffset="0")


def check_parameters(raw, rx, *, seed):
    values, _ = properties(raw)
    native = inspect_ioc(raw)
    require(native["settings"] == dict(rx_stream=rx, tx_stream=1, rx_pin="PD9", tx_pin="PD8",
                                       uart_source="PLL2_Q", baud=3000000, timeout_ms=20), "command settings")
    expected = checks.LOCKED | REQUIRED | {CHANNEL+k: v for k, v in DMA.items()}
    if seed:
        expected["RCC.PLLSource"] = expected.pop("RCC.PLLSourceVirtual")
    else:
        expected["RCC.QSPIFreq_Value"] = "260000000"
    require({values.get(f"Mcu.IP{i}") for i in range(9)} ==
            {"CORTEX_M7", "DEBUG", "DMA", "MDMA", "NVIC", "OCTOSPI1", "RCC", "SYS", "USART3"}, "IP list")
    require(values.get("RCC.QSPICLockSelection.Ext", "RCC_OSPICLKSOURCE_D1HCLK") ==
            "RCC_OSPICLKSOURCE_D1HCLK", "OSPI source")
    for pin, signal in PINS.items():
        expected[pin+".Signal"] = "OCTOSPIM_P1_"+signal
        expected[pin+".GPIO_Speed"] = "GPIO_SPEED_FREQ_VERY_HIGH"
        require(values.get(pin+".GPIO_PuPd", "GPIO_NOPULL") == "GPIO_NOPULL", pin+" pull")
    for k, v in expected.items():
        require(values.get(k) == v, "different lab property "+k)
    for k in ("MDMA", "OCTOSPI1"):
        val = values.get("NVIC."+k+"_IRQn", "false")
        require(val.replace(r"\:", ":").split(":")[0] == "false", k+" must use polling")
    return native["resources"]


def select(pads):
    selected = {}
    for pin, line in PINS.items():
        matches = [p for p in pads if p["pin"] == pin and p["signal"] == "OCTOSPIM_P1_"+line]
        require(len(matches) == 1 and matches[0]["blocked_by"] is None, "unavailable controller pin "+pin)
        selected[pin] = matches[0]
    require(len({v["package_pin"] for v in selected.values()}) == 10, "duplicate physical pin")
    return selected


def check_sources(src, rx):
    main = checks.compact(src["Src/main.c"])
    msp = checks.compact(src["Src/stm32h7xx_hal_msp.c"])
    start = ("HAL_Init();SystemClock_Config();MX_GPIO_Init();MX_DMA_Init();MX_MDMA_Init();"
             "MX_OCTOSPI1_Init();MX_USART3_UART_Init();")
    anchors = [start, "__HAL_RCC_MDMA_CLK_ENABLE();", "HAL_OSPI_Init(&hospi1)",
               "HAL_OSPIM_Config(&hospi1,&sOspiManagerCfg,HAL_OSPI_TIMEOUT_DEFAULT_VALUE)",
               "sOspiManagerCfg.ClkPort=1;", "sOspiManagerCfg.NCSPort=1;",
               "sOspiManagerCfg.IOLowPort=HAL_OSPIM_IOPORT_1_LOW;",
               "sOspiManagerCfg.IOHighPort=HAL_OSPIM_IOPORT_1_HIGH;",
               "hospi1.Init.DeviceSize=19;", "hospi1.Init.FifoThreshold=1;", "hospi1.Init.ClockPrescaler=4;",
               "hospi1.Init.ChipSelectHighTime=2;", "huart3.Init.BaudRate=3000000;",
               "HAL_UART_Init(&huart3)", "__HAL_RCC_DMA1_CLK_ENABLE();"]
    handle = "hmdma_octospi1_fifo_th"
    bindings = ["PeriphClkInitStruct.OspiClockSelection=RCC_OSPICLKSOURCE_D1HCLK;",
                "__HAL_RCC_OCTOSPIM_CLK_ENABLE();", "__HAL_RCC_OSPI1_CLK_ENABLE();",
                handle+".Init.Request=MDMA_REQUEST_OCTOSPI1_FIFO_TH;", "HAL_MDMA_Init(&"+handle+")",
                "__HAL_LINKDMA(hospi,hmdma,"+handle+");", "hdma_usart3_rx.Init.Mode=DMA_CIRCULAR;",
                "hdma_usart3_tx.Init.Mode=DMA_NORMAL;", "hdma_usart3_tx.Instance=DMA1_Stream1;",
                f"hdma_usart3_rx.Instance=DMA1_Stream{rx};"]
    for key, val in DMA.items():
        bindings.append(handle+("." if key == "Instance" else ".Init.")+key+"="+val+";")
    for text, fields in ((main, anchors), (msp, bindings)):
        for value in fields:
            require(text.count(value) == 1, "missing or duplicate HAL statement "+value)
    enabled = re.findall(r"HAL_NVIC_EnableIRQ\((\w+)\)", main+msp)
    require(sorted(enabled) == sorted([f"DMA1_Stream{rx}_IRQn", "DMA1_Stream1_IRQn", "USART3_IRQn"]),
            "unexpected IRQ in CubeMX init")
    return len(anchors)+len(bindings)+1


def log_summary(text):
    result = checks.check_log(text)
    notices = [line.split("(OptionalMessage_ERROR) ", 1)[-1] for line in text.splitlines()
               if "OptionalMessage_ERROR" in line]
    allowed = {"Pin18 (VP_RIF_VS_RIF1) cannot be retrieved for this MCU"}
    for group, channel, names in (
            ("DMA", "USART3_RX", ("Instance Priority Request Direction Mode PeriphInc MemInc "
                                  "PeriphDataAlignment MemDataAlignment FIFOMode").split()),
            ("DMA", "USART3_TX", ("Instance Priority Request Direction Mode PeriphInc MemInc "
                                  "PeriphDataAlignment MemDataAlignment FIFOMode").split()),
            ("MDMA", "MDMA_Channel0_OCTOSPI1_FIFO_TH_0",
             [*DMA, "Request", "Rank", "CircularMode", "MaskAddress", "MaskData", "SrcAddress", "DstAddress",
              "BlockDataLength", "BlockCount"])):
        allowed.update(f"IP ({group}) : Parameter ({name}) has Id ({channel}) currently not set" for name in names)
    require(set(notices) <= allowed, "unknown CubeMX import diagnostic")
    result.update(import_notices=len(notices), import_details=notices)
    return result


def inspect(root, run, rx):
    require(type(rx) is int and rx in VENDOR, "invalid stream")
    vendor = run/NAME
    require(bridge.signature(vendor, vendor=True) == VENDOR[rx], "different vendor source tree")
    docs = [read_file(p) for p in (run/(NAME+".ioc"), vendor/(NAME+".ioc"), run/"defaults.ioc")]
    require(docs[0] == lab.input_config(rx, octal=True), "different octal input")
    resources = check_parameters(docs[0], rx, seed=True)
    for raw in docs[1:]:
        require(check_parameters(raw, rx, seed=False) == resources, "different board resources")
    mcu, gpio, _ = read_db(root)
    table = pins(mcu, gpio, resources)
    data = data_candidates(mcu, gpio, resources)
    embedded = []
    for name, sha in checks.DB181.items():
        path = root/("CubeMX-"+lab.VERSION)/"MX/db"/name
        require(digest(path) == sha, name)
        embedded.append(ElementTree.fromstring(read_file(path, 4 << 20)))
    require(pins(*embedded, resources) == table and data_candidates(*embedded, resources) == data,
            "the two chip databases disagree")
    selected = select(data["pin_options"])
    for pin, desc in selected.items():
        table[pin] = dict(desc, selected=True)
    checks.check_csv(read_file(run/"pinout.csv").decode("utf-8-sig"), table)
    src = {p: read_file(vendor/p, 4 << 20).decode("utf-8-sig").replace("\r\n", "\n")
           for p in checks.PROJECT_FILES}
    time = checks.timebase(src, docs[1])
    require(time["source_complete"], "missing SysTick")
    log = read_file(run/"mx.log", 4 << 20).decode("utf-8-sig").replace("\r\n", "\n")
    diagnostics = log_summary(log)
    return dict(schema_version=1, kind="cubemx-ospi-resources", part="STM32H723ZET6", package="LQFP144",
                hardware_verified=False, deployable=False, flashed=False, physical_protocol=None,
                cube=lab.VERSION, firmware=lab.PACKAGE, generator_log=diagnostics, vendor_tree_sha256=VENDOR[rx],
                seed_sha256=digest(run/(NAME+".ioc")), ioc_sha256=digest(vendor/(NAME+".ioc")),
                pinout_sha256=digest(run/"pinout.csv"), hal_checks=check_sources(src, rx),
                hal_timebase=time, controller="OCTOSPI1", manager_port=1, dqs=False,
                clock_source="D1HCLK", kernel_hz=260000000, prescaler=4, bus_hz=65000000,
                measured_bandwidth=None, device_address_bits=19, pins=selected,
                mdma_channel=0, mdma_request=22, mdma_irq=False, ospi_irq=False, uart_rx_stream=rx,
                uart_tx_stream=1, command_resources=resources, database_sha256=checks.DB181,
                arm=compile_evidence(root, resources, data))


def check_vectors(binary):
    raw = binary.read_bytes()
    table = subprocess.check_output(["arm-none-eabi-nm", "-n", binary.with_suffix(".elf")], text=True)
    default = re.findall(r"^([0-9a-f]+) T Default_Handler$", table, re.M)
    require(len(default) == 1, "missing default handler")
    for n in (92, 122):
        pointer = int.from_bytes(raw[4*(16+n):4*(17+n)], "little")
        require(pointer == (int(default[0], 16) | 1), "unexpected controller ISR")


def generate(root, home, rx):
    mx = root/("CubeMX-"+lab.VERSION)/"MX"
    lab.check_mx(mx)
    lab.verify(root, mx)
    run = home/f"ospi-rx{rx}"
    lab.generate(mx, root/lab.PACKAGE, run, rx, octal=True)
    result = inspect(root, run, rx)
    build = lab.build(run/NAME, run/"arm-build", rx)
    check_vectors(run/"arm-build"/(NAME+".bin"))
    with tempfile.TemporaryDirectory(dir=run) as folder:
        tmp = Path(folder)
        copy = shutil.copytree(run/NAME, tmp/NAME)
        again = lab.build(copy, tmp/"build", rx)
        for suffix in (".bin", ".hex"):
            require(build["sha256"][NAME+suffix] == again["sha256"][NAME+suffix], "clean build mismatch")
    result.update(build=build, clean_rebuild_match=["bin", "hex"], command_runtime_linked=False)
    (run/"ospi-resources.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    return result


def match_report(raw, evidence, build):
    # The original report is emitted by generate() in this exact format.
    expected = dict(evidence, build=build, clean_rebuild_match=["bin", "hex"], command_runtime_linked=False)
    require(raw == (json.dumps(expected, indent=2)+"\n").encode("utf-8"), "resource report differs from project")
    return hashlib.sha256(raw).hexdigest()


def verified_archive(root, run, rx):
    """Read original artifacts only. objcopy and the extra build operate in scratch space."""
    evidence = inspect(root, run, rx)
    raw = read_file(run/"ospi-resources.json", 2 << 20)
    with tempfile.TemporaryDirectory(prefix="siant-octal-verify-") as folder:
        tmp = Path(folder)
        archive = run/"arm-build"
        elf = NAME+".elf"
        (tmp/elf).write_bytes(read_file(archive/elf, 16 << 20))
        audited = lab.audit_binary(tmp, rx)
        check_vectors(tmp/(NAME+".bin"))
        for suffix in (".bin", ".hex"):
            name = NAME+suffix
            require((tmp/name).read_bytes() == read_file(archive/name, 2 << 20), "artifact mismatch "+name)
        sha = match_report(raw, evidence, audited)
        vendor = shutil.copytree(run/NAME, tmp/NAME)
        require(bridge.signature(vendor, vendor=True) == VENDOR[rx], "unverified vendor copy")
        rebuilt = lab.build(vendor, tmp/"build", rx)
        for suffix in (".bin", ".hex"):
            name = NAME+suffix
            require(audited["sha256"][name] == rebuilt["sha256"][name], "reproduction failed "+name)
    return evidence, sha


def stage_probe(root, run, rx, dest, fixtures):
    """Build a temporary, non-deployable image with the same CubeMX controller and a deny-only peer."""
    evidence, archive_sha = verified_archive(root, run, rx)
    vendor = shutil.copytree(run/NAME, dest/NAME)
    require(bridge.signature(vendor, vendor=True) == VENDOR[rx], "copy differs from verified tree")
    settings = config.inputs(ROOT/"configs/targets/node0.json")
    settings["board"]["dma"]["rx"]["stream"] = rx
    report = bridge.h723.resolve(settings)
    require(evidence["command_resources"] == report["resources"], "native contract differs")
    report["ospi_vendor"] = VENDOR[rx]
    build_id, identity = bridge.configure(vendor, report, rx, ram_selftest=True, resource_probe=True)

    def layout(*args):
        return bridge.verify_layout(*args, build_id, ram_selftest=True)

    build = lab.build(vendor, dest/"build", rx, layout_check=layout, ram_selftest=True)
    image = dest/"build"/NAME
    nm = subprocess.check_output(["arm-none-eabi-nm", "-n", image.with_suffix(".elf")], text=True)
    symbols = {k: int(v, 16) for v, k in re.findall(r"^([a-f0-9]+) \w (\w+)$", nm, re.M)}
    for label in ("fw_ospi_bind", "siant_check_ospi", "HAL_OSPI_Init", "HAL_OSPIM_Config", "HAL_MDMA_Init"):
        require(re.search(r"^[a-f0-9]+ T "+label+"$", nm, re.M), "missing driver function "+label)
    symbols["milliseconds"] = symbols["uwTick"]
    check_vectors(image.with_suffix(".bin"))
    info = dict(symbols=symbols, selftest=True, sha256=build["sha256"][NAME+".bin"],
                pads={pin: v["af"] for pin, v in evidence["pins"].items()},
                resources=identity["resources"], build_id=build_id, vectors=vectors(0),
                sections=build["runtime"]["fixed_segments"])
    (fixtures/f"rx{rx}.json").write_text(json.dumps(info), encoding="utf-8")
    shutil.copyfile(image.with_suffix(".bin"), fixtures/f"rx{rx}.bin")
    return dict(profile=identity["profile"], rx_stream=rx, build_id=build_id, resource_report_sha256=archive_sha,
                vendor_tree_sha256=VENDOR[rx], board_ioc_sha256=evidence["ioc_sha256"], build=build)


def probe(root, runs, wheel, out, *, clock_inputs=None):
    sys.path.insert(0, str(ROOT/"tests/firmware"))
    from test_boot import run_isolated
    with tempfile.TemporaryDirectory(prefix="siant-octal-") as folder:
        tmp = Path(folder)
        f = tmp/"fixtures"
        f.mkdir()
        shutil.copyfile(TESTS/"hal_model.py", f/"hal_model.py")
        images = [stage_probe(root, runs[i], i, tmp/str(i), f) for i in (0, 2)]
        if clock_inputs is not None:
            for rx in (0, 2):
                for ext in (".bin", ".json"):
                    shutil.copyfile(f/f"rx{rx}{ext}", clock_inputs/f"bind-rx{rx}{ext}")
        entry = TESTS/"hal_ospi_model.py"
        raw = run_isolated(wheel, f, entry, capture=True)
        require(run_isolated(wheel, f, entry, capture=True) == raw, "two resource probes disagree")
        records = [json.loads(line) for line in raw.splitlines()]
        require(len(records) == 4, "incomplete resource checks")
        for item, results, detail in zip(images, records[::2], records[1::2], strict=True):
            require(results["name"] == detail["name"] == "rx"+str(item["rx_stream"]) and
                    results["sha256"] == item["build"]["sha256"][NAME+".bin"] and
                    results["cpu_model"] == 10 and results["self_test"] == 3 and results["frames"] == 87 and
                    results["hardware_verified"] is detail["hardware_verified"] is False and
                    detail["double_probe"] == "vcvt.f64.f32" and
                    detail["external_access"] is False and detail["bind_passed"] and
                    detail["rejected"] == dict(kernel_source=3, ospi_irq=4, mdma_irq=5, prescaler=4,
                                               request=5, fifo=4),
                    "incorrect resource test evidence")
            item.update(boot=results, probe=detail)
        evidence = dict(schema_version=1, kind="cubemx-ospi-bind", scope="synthetic_mmio",
                        hardware_verified=False, deployable=False, external_access=False, physical_protocol=None,
                        cpu_model="Cortex-M7", cpu_model_verified=True, wheel_sha256=digest(wheel),
                        double_probe="vcvt.f64.f32", repeat_matched=True,
                        fixtures={p.name: digest(p) for p in (entry, f/"hal_model.py",
                                                            ROOT/"tests/firmware/m7/boot_model.py")}, images=images)
        if out:
            with out.open("x", encoding="utf-8") as fd:
                json.dump(evidence, fd, indent=2)
                fd.write("\n")
        return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=["generate", "inspect", "probe"])
    parser.add_argument("--st-root", type=Path, default=ROOT/"out/st")
    parser.add_argument("--projects", type=Path, required=True, help="parent of ospi-rx0 and ospi-rx2")
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--output", type=Path, help="new JSON evidence file for probe")
    args = parser.parse_args()
    require(sys.platform == "linux", "Linux only")
    root, projects = args.st_root.resolve(), args.projects.resolve()
    if args.action == "generate":
        require(not os.path.lexists(args.projects), "select a new output directory")
        projects.mkdir(parents=True)
        result = [generate(root, projects, i) for i in (0, 2)]
    elif args.action == "inspect":
        result = [dict(evidence, resource_report_sha256=sha) for i in (0, 2)
                  for evidence, sha in [verified_archive(root, projects/f"ospi-rx{i}", i)]]
    else:
        require(args.wheel, "specify a verified Unicorn wheel")
        result = probe(root, {i: projects/f"ospi-rx{i}" for i in (0, 2)}, args.wheel.resolve(), args.output)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, config.Invalid, subprocess.SubprocessError) as exc:
        print(f"cubemx-ospi: {exc}", file=sys.stderr)
        sys.exit(2)
