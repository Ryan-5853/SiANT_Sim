#!/usr/bin/env python3
"""Build a command-only H723ZE CubeMX derivative with an optional pre-UART RAM test."""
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

import cubemx_lab as lab
from cubemx_lab import NAME, ROOT, require, digest
sys.path.insert(0, str(ROOT/"tools/firmware"))
import config
import h723
from project import config_header, vectors

# Generated CMake files are executable inputs. Verify the entire copied build tree
# against a clean ST 6.18.1 / H7 1.13.1 generation, excluding only the local .ioc.
SOURCES = {
    0: "92b823e0b5364625ed0d8928b2bb66a054768ba806a5593bf76abf4fb714e258",
    2: "6f02466f8b8b674a95f8ae9c4d8d166557d0c3e26da4d12610590642fcd378c2",
}
CONFIG = {
    "boards/h723-lab.json": "40c3d0b8f7322736e9a71dc7a5c7a96ee091a62cc8f65f008284529a8dfe21a5",
    "firmware/command.json": "fb7dbc5f4f574cfadc5e87653e63260c8edf1805dbc73dd237fbb322321ad733",
    "targets/node0.json": "4a25ba27598bece9dd8c4ae411294e612eb48eb1c11524fe16c854d47e3611c5",
}
POOLS = {".axi_pool": (0x24000000, 262144), ".dtcm_pool": (0x20000000, 98304),
         ".valid": (0x24040000, 45056), ".dma_rx": (0x30004000, 2048), ".dma_tx": (0x30004800, 64)}
CORE = {"board.h": "firmware/h723/board.h", "entry.c": "firmware/h723/main.c",
        "board_hal.c": "tools/boards/hal/board_hal.c",
        "preflight.S": "tools/boards/hal/preflight.S",
        **{k: "firmware/runtime/"+k for k in ("command.c", "command.h", "stream.c", "stream.h")}}
BOOT = {**{k: "firmware/runtime/"+k for k in ("compute.c", "compute.h", "compute_internal.h",
                                              "layout.c", "kernels.c", "port_hal.c", "port_hal.h")},
        **{k: "firmware/selftest/"+k for k in ("ram_loop.c", "ram_loop.h")}}
LINKER = """
  .dtcm_pool 0x20000000 (NOLOAD) : { KEEP(*(.dtcm_pool)) } > SIANT_DTCM
  .axi_pool  0x24000000 (NOLOAD) : { KEEP(*(.axi_pool)) } > RAM_D1
  .valid     0x24040000 (NOLOAD) : { KEEP(*(.valid)) } > RAM_D1
  .dma_rx    0x30004000 (NOLOAD) : { KEEP(*(.dma_rx)) } > RAM_D2
  .dma_tx    0x30004800 (NOLOAD) : { KEEP(*(.dma_tx)) } > RAM_D2
  ASSERT(_sdata >= 0x20018000 && _ebss + _Min_Heap_Size <= _sstack, "DTCM system budget")
  ASSERT(_estack == 0x20020000 && _sstack == 0x2001C000, "DTCM stack")
  ASSERT(SIZEOF(.axi_pool) == 262144 && SIZEOF(.dtcm_pool) == 98304, "tensor pools")
  ASSERT(SIZEOF(.valid) == 45056, "validity maps")
  ASSERT(SIZEOF(.dma_rx) == 2048 && SIZEOF(.dma_tx) == 64, "SRAM2 DMA rings")
"""
CMAKE = """
# CubeMX owns the vector table, HAL, clock tree and peripheral initialization.
target_sources(@TARGET@ PRIVATE SiANT/entry.c SiANT/command.c SiANT/stream.c SiANT/board_hal.c SiANT/preflight.S)
target_link_options(@TARGET@ PRIVATE "-Wl,--wrap=ExitRun0Mode")
target_include_directories(@TARGET@ PRIVATE SiANT)
set_source_files_properties(SiANT/entry.c PROPERTIES
    COMPILE_DEFINITIONS "main=siant_command_main;milliseconds=uwTick")
set_source_files_properties(SiANT/entry.c SiANT/command.c SiANT/stream.c SiANT/board_hal.c
    PROPERTIES COMPILE_OPTIONS "-Wall;-Wextra;-Werror;-ffp-contract=off")
""".replace("@TARGET@", NAME)


BOOT_CMAKE = """
# This cold-start test uses RAM windows only. No external memory device is configured.
target_compile_definitions(@TARGET@ PRIVATE SIANT_RAM_SELFTEST=1)
target_link_options(@TARGET@ PRIVATE "-Wl,--wrap=board_init")
target_sources(@TARGET@ PRIVATE @BOOT@)
set_source_files_properties(@BOOT@ PROPERTIES
    COMPILE_OPTIONS "-Wall;-Wextra;-Werror;-ffp-contract=off;-fno-fast-math")
""".replace("@TARGET@", NAME).replace("@BOOT@", " ".join("SiANT/"+k for k in BOOT if k.endswith(".c")))
DEFER_IO = """
extern void __real_board_init(void);
void __wrap_board_init(void)
{
  MX_GPIO_Init();
  MX_DMA_Init();
  MX_USART3_UART_Init();
  __real_board_init();
}
"""


def signature(tree, *, vendor):
    h = hashlib.sha256()
    require(tree.is_dir() and not tree.is_symlink(), "regular project directory required")
    for item in sorted(tree.rglob("*")):
        require(not item.is_symlink(), "symlink in project")
        if item.is_dir():
            continue
        require(item.is_file() and item.stat().st_size <= 16 << 20, "unexpected project input")
        if vendor and item == tree/(NAME+".ioc"):
            continue
        h.update(item.relative_to(tree).as_posix().encode()+b"\0"+bytes.fromhex(digest(item)))
    return h.hexdigest()


def substitute(source, old, new):
    require(source.count(old) == 1, f"expected exactly one marker: {old}")
    return source.replace(old, new)


def linker(text):
    text = substitute(text, "DTCMRAM (xrw)      : ORIGIN = 0x20000000, LENGTH = 128K",
                      "SIANT_DTCM (rw)    : ORIGIN = 0x20000000, LENGTH = 96K\n"
                      "DTCMRAM (xrw)      : ORIGIN = 0x20018000, LENGTH = 32K")
    text = substitute(text, "_Min_Stack_Size = 0x400;", "_Min_Stack_Size = 0x4000;")
    text = substitute(text, "*(COMMON)", "*(COMMON)\n    KEEP(*(.diagnostic))")
    text = substitute(text, "*(.rodata)", "KEEP(*(.identity))\n    *(.rodata)")
    return substitute(text, "  /* Remove information from the standard libraries */",
                      LINKER+"\n  /* Remove information from the standard libraries */")


def configure(dst, report, rx, *, ram_selftest=False, resource_probe=False):
    require(not resource_probe or ram_selftest, "test-only resource probe requires the RAM configuration")
    src = dst/"Src/main.c"
    text = src.read_text(encoding="utf-8")
    # Fail in the private copy if a startup contract is missing. Never relax the
    # expected source signature to accommodate another version of CubeMX.
    text = substitute(text, "  HAL_Init();", "  if (HAL_Init() != HAL_OK) board_fatal(0x506u);")
    text = substitute(text, "  HAL_PWREx_ConfigSupply(PWR_LDO_SUPPLY);",
                      "  if (HAL_PWREx_ConfigSupply(PWR_LDO_SUPPLY) != HAL_OK) board_fatal(0x507u);")
    text = substitute(text, "  while(!__HAL_PWR_GET_FLAG(PWR_FLAG_VOSRDY)) {}",
                      "  for (uint32_t n = 4000000u; !__HAL_PWR_GET_FLAG(PWR_FLAG_VOSRDY);) {\n"
                      "    if (!--n) board_fatal(0x508u);\n  }")
    for marker, extra in (("Includes", "extern int siant_command_main(void);\n"
                                      "extern _Noreturn void board_fatal(uint32_t reason);"),
                          ("Init", "  /* H723 VOS0, AXI 260 MHz. HAL updates LATENCY separately. */\n"
                                   "  SET_BIT(FLASH->ACR, FLASH_ACR_WRHIGHFREQ);\n"
                                   "  if ((FLASH->ACR & FLASH_ACR_WRHIGHFREQ) != FLASH_ACR_WRHIGHFREQ)\n"
                                   "    board_fatal(0x509u);"),
                          ("2", "  (void)siant_command_main();\n  board_fatal(0x504u);"),
                          ("Error_Handler_Debug", "  board_fatal(0x505u);")):
        start = f"/* USER CODE BEGIN {marker} */"
        text = substitute(text, start, start+"\n"+extra)
    if ram_selftest:
        # Keep clock and timebase startup in CubeMX. The linker wrapper enables IO
        # only once the CPU has completed the RAM transfer and GEMV test.
        begin = "  MX_GPIO_Init();\n  MX_DMA_Init();\n"
        end = "  MX_USART3_UART_Init();"
        deferred = DEFER_IO
        if resource_probe:
            # Test-only entry. Prove the HAL state of the extra controller without a bus transaction.
            begin += "  MX_MDMA_Init();\n  MX_OCTOSPI1_Init();\n"
            probe = ("  extern uint32_t siant_check_ospi(void);\n"
                     "  uint32_t status = siant_check_ospi();\n"
                     "  if (status) board_fatal(0x30000u | status);\n")
            deferred = substitute(deferred, "  MX_GPIO_Init();\n  MX_DMA_Init();\n"+end, begin+probe+end)
        text = substitute(text, begin+end, "  /* IO is deferred until the RAM self-test succeeds. */")
        marker = "/* USER CODE BEGIN 4 */"
        text = substitute(text, marker, marker+deferred)
    src.write_text(text, encoding="utf-8")
    ld = dst/"STM32H723xx_FLASH.ld"
    ld.write_text(linker(ld.read_text(encoding="utf-8")), encoding="utf-8")
    with (dst/"CMakeLists.txt").open("a", encoding="utf-8") as f:
        f.write(CMAKE)
        if ram_selftest:
            f.write(BOOT_CMAKE)
        if resource_probe:
            f.write(f"target_sources({NAME} PRIVATE SiANT/ospi.c)\n")
    port = dst/"SiANT"
    port.mkdir()
    sources = CORE | BOOT if ram_selftest else CORE
    if resource_probe:
        sources = sources | {"ospi.c": "firmware/port/ospi.c", "ospi.h": "firmware/port/ospi.h",
                             "probe.inc": "tests/integration/hal_ospi_probe.inc"}
    for name, rel in sources.items():
        shutil.copyfile(ROOT/rel, port/name)
    profile = "h723ze-cubemx-ram-test-v1" if ram_selftest else "h723ze-cubemx-command-v1"
    if resource_probe:
        profile = "h723ze-cubemx-ospi-resource-test-v1"
        with (port/"entry.c").open("a", encoding="utf-8") as f:
            f.write('\n#include "probe.inc"\n')
    identity = dict(schema_version=1, profile=profile, rx_stream=rx,
                    vendor_sha256=report["ospi_vendor"] if resource_probe else SOURCES[rx],
                    resources=report["resources"],
                    files={name: digest(port/name) for name in sources},
                    template_sha256={str(x.relative_to(dst)): digest(x) for x in (src, ld, dst/"CMakeLists.txt")},
                    config_without_id=config_header(report, ""))
    build_id = hashlib.sha256(json.dumps(identity, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    (port/"config.h").write_text(config_header(report, build_id), encoding="utf-8")
    return build_id, identity


def dtcm_margin(start, end, heap_stack, stack, top, payload):
    """Derive free space from linked addresses, including alignment between sections."""
    heap, stack_bytes = 512, 16384
    require(start == 0x20018000 and start <= end <= heap_stack[0] and
            heap_stack[1] == heap+stack_bytes and top-stack == stack_bytes and top == 0x20020000,
            "DTCM heap/stack contract")
    free = stack-heap_stack[0]-heap
    padding = top-start-free-payload
    require(payload >= heap+stack_bytes and 0 <= free <= top-start and padding >= 0, "DTCM room")
    return free, padding


def verify_layout(elf, binary, table, ram, build_id, *, ram_selftest=False):
    rows = subprocess.check_output(["arm-none-eabi-objdump", "-h", elf], text=True)
    addresses = {key: (int(addr, 16), int(size, 16)) for key, size, addr in
                 re.findall(r"^\s*\d+\s+(\.\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)", rows, re.M)}
    for key, shape in POOLS.items():
        require(addresses.get(key) == shape, f"placement mismatch {key}")
    symbols = {name: int(address, 16) for address, name in
               re.findall(r"^([a-fA-F0-9]+) \w (\w+)$", table, re.M)}
    for name in ("__wrap_ExitRun0Mode", "siant_command_main", "fw_request", "fw_stream_take", "board_init", "board_receive",
                 "board_send", "HAL_UART_Receive_DMA", "HAL_UART_Transmit_DMA", "HAL_UART_RxCpltCallback",
                 "HAL_UART_TxCpltCallback", "HAL_UART_ErrorCallback"):
        require(re.search(r"^[a-f0-9]+ T "+name+"$", table, re.M), "missing strong function "+name)
    require(symbols["_sstack"] == 0x2001c000 and symbols["_estack"] == 0x20020000 and
            0x20018000 <= symbols["_sdata"] <= symbols["_sbss"] <= symbols["siant_diagnostic"]
            < symbols["_ebss"] <= 0x2001c000-512, "DTCM stack or diagnostic")
    require(not any(k in symbols for k in ("fw_compute", "fw_ram_loop", "milliseconds", "ExitRun0Mode")),
            "unexpected runtime")
    for name in ("__wrap_board_init", "fw_ram_selftest", "fw_compute_backend", "fw_kernel", "fw_hal_take"):
        if ram_selftest:
            require(re.search(r"^[a-f0-9]+ T "+name+"$", table, re.M), "missing RAM function "+name)
        else:
            require(name not in symbols, "unexpected RAM function "+name)
    startup = subprocess.check_output(["arm-none-eabi-objdump", "-d", "--disassemble=Reset_Handler", elf],
                                      text=True)
    targets = re.findall(r"\sbl\s+[0-9a-f]+ <(\w+)>", startup)
    require(targets[:2] == ["__wrap_ExitRun0Mode", "SystemInit"], "unexpected supply startup order")
    require(binary.read_bytes().count(build_id.encode()+b"\0") == 1, "firmware identity mismatch")
    free, padding = dtcm_margin(symbols["_sdata"], symbols["_ebss"], addresses["._user_heap_stack"],
                                symbols["_sstack"], symbols["_estack"], ram-sum(n for _, n in POOLS.values()))
    require(addresses[".isr_vector"][0] == 0x08000000, "vector constraint")
    return dict(fixed_segments={k: dict(base=a, bytes=n) for k, (a, n) in POOLS.items()},
                dtcm_free_after_stack_heap=free, dtcm_padding_bytes=padding,
                dtcm_stack_bytes=16384, dtcm_heap_bytes=512,
                dtcm_data_bss_end=symbols["_ebss"], diagnostic_address=symbols["siant_diagnostic"],
                systick_counter_address=symbols["uwTick"], command_entry=symbols["siant_command_main"],
                build_id=build_id)


def build(root, run, out, rx, *, ram_selftest=False):
    require(rx in SOURCES and type(rx) is int, "use RX stream 0 or 2")
    vendor = run/NAME
    require(not os.path.lexists(out) and out != run and not out.is_relative_to(run),
            "select a new output outside the source run")
    require((run/(NAME+".ioc")).read_bytes() == lab.input_config(rx), "different lab input")
    require(signature(vendor, vendor=True) == SOURCES[rx], "not a pinned generated build tree")
    # Never write into the supplied CubeMX source run. Verify directly via the read-only command.
    evidence = json.loads(subprocess.check_output(
        [ROOT/"tools/firmware/siant-fw", "verify-cubemx", "--cube-db", root/("CubeMX-"+lab.VERSION)/"MX/db",
         "--vendor-root", root, "--input", run], timeout=120))
    require(evidence["ok"] and evidence["generator_verified"] and not evidence["hardware_verified"]
            and evidence["native_differences"] == [] and evidence["hal_timebase"]["source_complete"],
            "CubeMX source or HAL timebase mismatch")
    for path, sha in CONFIG.items():
        data = (ROOT/"configs"/path).read_bytes().replace(b"\r\n", b"\n")
        require(hashlib.sha256(data).hexdigest() == sha, f"different lab profile: {path}")
    selected = config.inputs(ROOT/"configs/targets/node0.json")
    selected["board"]["dma"]["rx"]["stream"] = rx
    report = h723.resolve(selected)
    require(report["capabilities"]["node_id"] == 0 and report["capabilities"]["profile"] == "command",
            "only the node-0 command profile is supported")
    out.mkdir(parents=True)
    dst = shutil.copytree(vendor, out/NAME)
    require(signature(dst, vendor=True) == SOURCES[rx], "copy does not match pinned production inputs")
    # The driver and CMSIS notices already accompany their source subtrees.
    shutil.copyfile(root/lab.PACKAGE/"LICENSE.md", dst/"LICENSE.STM32CubeH7.md")
    build_id, identity = configure(dst, report, rx, ram_selftest=ram_selftest)
    tree_sha = signature(dst, vendor=False)

    def layout(*args):
        return verify_layout(*args, build_id, ram_selftest=ram_selftest)

    primary = lab.build(dst, out/"arm-build", rx, layout_check=layout, ram_selftest=ram_selftest)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        tmp = Path(tmp)
        copy = shutil.copytree(dst, tmp/NAME)
        again = lab.build(copy, tmp/"build", rx, layout_check=layout, ram_selftest=ram_selftest)
        for ext in (".bin", ".hex"):
            require(again["sha256"][NAME+ext] == primary["sha256"][NAME+ext], "relocated build mismatch")
    require(signature(vendor, vendor=True) == SOURCES[rx] and signature(dst, vendor=False) == tree_sha,
            "source tree modified during build")
    result = dict(schema_version=1, generator_verified=True, hardware_verified=False,
                  profile="command", driver="h723ze-cubemx-hal-v1", board="h723-lab", chip=evidence["part"],
                  cube=lab.VERSION, firmware=evidence["firmware_package"], status="linked_only",
                  rx_stream=rx, tx_stream=1, command_runtime_linked=True, flashed=False, deployable=False,
                  data_port=False, inference=False, ops=report["capabilities"]["ops"], node_id=0,
                  source_tree_sha256=tree_sha, vendor_tree_sha256=SOURCES[rx], build_id=build_id,
                  source_timebase=evidence["hal_timebase"], clean_rebuild_match=["bin", "hex"],
                  build=primary)
    if ram_selftest:
        result.update(driver="h723ze-cubemx-hal-ram-v1", ram_boot_check=True)
    for name, obj in (("cubemx-evidence", evidence), ("identity", identity), ("vectors", vectors(0)),
                      ("command-report", result)):
        if name == "command-report":
            result.update(cubemx_evidence_sha256=digest(out/"cubemx-evidence.json"),
                          identity_sha256=digest(out/"identity.json"), vectors_sha256=digest(out/"vectors.json"))
        with (out/(name+".json")).open("x", encoding="utf-8") as fd:
            json.dump(obj, fd, ensure_ascii=False, indent=2, allow_nan=False)
            fd.write("\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--st-root", type=Path, default=ROOT/"out/st")
    parser.add_argument("--input", type=Path, required=True, help="unmodified CubeMX lab run with a HAL timebase")
    parser.add_argument("--output", type=Path, required=True, help="new standalone project and build directory")
    parser.add_argument("--rx-stream", type=int, choices=(0, 2), default=0)
    parser.add_argument("--ram-selftest", action="store_true", help="run a RAM-only GEMV before enabling UART")
    args = parser.parse_args()
    try:
        require(sys.platform == "linux", "Linux only")
        require(not os.path.lexists(args.output), "output exists")
        result = build(args.st_root.resolve(), args.input.resolve(), args.output.resolve(), args.rx_stream,
                       ram_selftest=args.ram_selftest)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, KeyError, config.Invalid, subprocess.SubprocessError) as exc:
        print(f"cubemx-command: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
