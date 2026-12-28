"""Offline cross-check against a pinned, user-supplied ST tree. Never invoke a package tool."""
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from config import Invalid, encode, publish
from h723 import DMA_IRQS, PINS, check
from ioc import inspect_ioc, read_file
from project import run
from st_data import compile_data, data_candidates

PACKAGE = "STM32Cube_FW_H7_V1.13.1"
DB = {
    "pin-data/mcu/STM32H723ZETx.xml": "288c00a07b0a10db45f8c6d25bd501a5489b3b8631a2209f5e14a4123418aca6",
    "pin-data/mcu/IP/GPIO-STM32H72_gpio_v1_0_Modes.xml": "3589056b6537a909d273b6cd2a3acc3fe3faf8c07139ab02f95309ca0ee4c0bd",
    PACKAGE + "/package.xml": "5ade8c9e3de664bfa1765d89260c776c9f5b7d709bbcce70e146e36deb8f89e7",
}
# Hash the sorted sequence relative_path, NUL, raw SHA256. Only these headers are staged.
HEADERS = {
    "CMSIS/Include": (30, "8520ad118fc91edd3331959ad566d448883a650b5c71dc4b44d500548275966a"),
    "CMSIS/Device/ST/STM32H7xx/Include": (24, "321f5737810fd4080294741e098208040e6b8b6ea379ddb79239c2ec717c7251"),
    "STM32H7xx_HAL_Driver/Inc": (136, "b1532cacbb7298362e53c307de9f1bb6d668bbd94f2d096db2c5946ba946a12d"),
}
SIGNALS = {"PA13": "DEBUG_JTMS-SWDIO", "PA14": "DEBUG_JTCK-SWCLK",
           "PH0": "RCC_OSC_IN", "PH1": "RCC_OSC_OUT", "NRST": "Reset"}


def require(ok, field):
    if not ok:
        raise Invalid("ST_MISMATCH", field, "ST 固定版本文件或芯片资源与候选不符", status=4)


def read_db(root):
    result = []
    for path, expected in DB.items():
        raw = read_file(root / path, 4 << 20)
        require(sha256(raw).hexdigest() == expected, path)
        result.append(ElementTree.fromstring(raw))
    return result


def pins(mcu, gpio, resources):
    require(mcu.get("RefName") == "STM32H723ZETx" and mcu.get("Package") == "LQFP144", "package")
    require(int(mcu.findtext("{*}Flash")) * 1024 == resources["flash"]["device_bytes"], "flash")
    require(int(mcu.findtext("{*}Frequency")) * 1000000 >= resources["clock"]["cpu_hz"], "cpu_hz")
    require(mcu.find("{*}IP[@InstanceName='USART3']") is not None, "USART3")
    require(mcu.find("{*}IP[@InstanceName='GPIO']").get("Version") == "STM32H72_gpio_v1_0", "GPIO")
    pads = {re.split(r"[-(]", p.get("Name"))[0]: p for p in mcu.findall("{*}Pin")}
    signals = dict(SIGNALS)
    for direction, options in PINS.items():
        signals.update({pin: "USART3_" + direction.upper() for pin in options})
    evidence = {}
    for pin, signal in signals.items():
        pad = pads.get(pin)
        require(pad is not None, pin)
        if signal == "Reset":
            require(pad.get("Type") == "Reset", pin)
        else:
            require(pad.find(f"{{*}}Signal[@Name='{signal}']") is not None, pin)
        item = dict(signal=signal, package_pin=int(pad.get("Position")), selected=pin in resources["pins"])
        if signal.startswith("USART3_"):
            path = (f".//{{*}}GPIO_Pin[@Name='{pin}']/{{*}}PinSignal[@Name='{signal}']"
                    "/{*}SpecificParameter[@Name='GPIO_AF']/{*}PossibleValue")
            af = gpio.findtext(path)
            require(af == "GPIO_AF7_USART3", pin + ".af")
            item["af"] = af
            # A reserved pin can have a user-supplied owner, even the same
            # label as an internal owner. Only the actual UART chooses a pad.
            direction = signal.removeprefix("USART3_").lower()
            item["selected"] = resources["uart"][direction]["pin"] == pin
        evidence[pin] = item
    for direction in ("tx", "rx"):
        entry = resources["uart"][direction]
        pin = entry["pin"]
        require(pin in PINS[direction] and entry["af"] == 7 and evidence[pin]["selected"]
                and resources["pins"].get(pin) == "command." + direction, pin)
    return evidence


def stage_headers(root, dest):
    includes = []
    for group, (count, expected) in HEADERS.items():
        source = root / PACKAGE / "Drivers" / group
        files = sorted(source.rglob("*.h"))
        require(len(files) == count, group)
        digest = sha256()
        for path in files:
            rel = path.relative_to(source)
            raw = read_file(path, 8 << 20)
            digest.update(rel.as_posix().encode() + b"\0" + sha256(raw).digest())
            copy = dest / group / rel
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(raw)
        require(digest.hexdigest() == expected, group)
        includes.extend(["-I", dest / group])
    conf = dest / "STM32H7xx_HAL_Driver/Inc/stm32h7xx_hal_conf_template.h"
    (dest / "stm32h7xx_hal_conf.h").write_bytes(conf.read_bytes())
    return includes


def assertions(r):
    """Compare register assumptions and configured IRQ/DMAMUX mapping at compile time."""
    values = {
        "__NVIC_PRIO_BITS": 4, "__FPU_PRESENT": 1,
        "RCC_BASE": 0x58024400, "PWR_BASE": 0x58024800, "FLASH_R_BASE": 0x52002000,
        "DMA1_BASE": 0x40020000, "DMAMUX1_BASE": 0x40020800, "USART3_BASE": 0x40004800,
        "FLASH_BASE": r["flash"]["origin"], "D2_AHBSRAM2_BASE": r["memory"]["dma_region"]["base"],
        "D1_DTCMRAM_BASE": r["memory"]["pools"]["dtcm"]["physical_base"],
        "D1_AXISRAM_BASE": r["memory"]["pools"]["axi"]["physical_base"],
        "PWR_LDO_SUPPLY": 2, "PWR_REGULATOR_VOLTAGE_SCALE0": 0,
        "RCC_PLLSOURCE_HSE": 2, "RCC_SYSCLKSOURCE_PLLCLK": 3,
        "RCC_USART3CLKSOURCE_D2PCLK1": 0, "RCC_USART3CLKSOURCE_PLL2": 1,
        "GPIO_AF7_USART3": 7, "USART3_IRQn": r["irq"]["USART3_IRQn"]["number"],
        "FLASH_LATENCY_3": r["clock"]["flash_latency"],
        "HSE_VALUE": r["clock"]["hse_hz"],
    }
    for struct, offsets in (
        ("FLASH", {"ACR": 0, "OPTSR2_CUR": 0x70}),
        ("PWR", {"CSR1": 4, "CR3": 12, "D3CR": 0x18}),
        ("RCC", {"CFGR": 16, "D1CFGR": 0x18, "D2CFGR": 0x1c, "D3CFGR": 0x20,
                 "PLLCKSELR": 0x28, "PLLCFGR": 0x2c, "PLL1DIVR": 0x30,
                 "PLL2DIVR": 0x38, "D2CCIP2R": 0x54}),
        ("USART", {"BRR": 12, "ISR": 0x1c, "ICR": 0x20, "RDR": 0x24, "TDR": 0x28}),
    ):
        for field, offset in offsets.items():
            values[f"offsetof({struct}_TypeDef, {field})"] = offset
    for i, irq in enumerate(DMA_IRQS):
        values[f"DMA1_Stream{i}_BASE"] = 0x40020010 + 24 * i
        values[f"DMAMUX1_Channel{i}_BASE"] = 0x40020800 + 4 * i
        values[f"DMA1_Stream{i}_IRQn"] = irq
    for name, desc in r["dma"].items():
        values[desc["request"]] = desc["request_id"]
        pin = r["uart"][name]["pin"]
        values["GPIO" + pin[1] + "_BASE"] = 0x58020000 + (ord(pin[1]) - ord("A")) * 0x400
    return values


def compile_evidence(root, resources, data=None):
    with TemporaryDirectory() as tmp:
        dest = Path(tmp)
        includes = stage_headers(root, dest)
        tests = assertions(resources)
        lines = ['#include <stddef.h>', '#include "stm32h7xx_hal.h"']
        for key, value in tests.items():
            lines.append(f'_Static_assert(({key}) == {value}u, "{key}");')
        source = dest / "check.c"
        source.write_text("\n".join(lines) + "\n", encoding="utf-8")
        run(["arm-none-eabi-gcc", "-std=c11", "-mcpu=cortex-m7", "-mthumb", "-DSTM32H723xx",
             "-DUSE_HAL_DRIVER", "-I", dest, *includes, "-Werror", "-fsyntax-only", source])
        result = dict(compiler=run(["arm-none-eabi-gcc", "--version"]).splitlines()[0],
                      checks=len(tests), assertion_sha256=sha256(source.read_bytes()).hexdigest())
        if data is not None:
            result["data"] = compile_data(dest, includes, data)
        return result


def verify_st(root, target, source, output):
    if root is None or (target is None) == (source is None):
        raise Invalid("ARGUMENT", "verify-st", "需指定 --vendor-root，且只选 --target 或 --input 之一")
    report = check(target) if target else inspect_ioc(read_file(source))
    mcu, gpio, package = read_db(root)
    package = package.find("PackDescription")
    require(package.get("Release") == "FW.H7.1.13.0" and package.get("Patch") == "FW.H7.1.13.1", "package.xml")
    resources = report["resources"]
    data = data_candidates(mcu, gpio, resources)
    result = dict(schema_version=1, ok=True, deployable=False, hardware_verified=False, generator_verified=False,
                  part=report["resolved"]["board"]["device"]["part"], package=mcu.get("Package"),
                  package_version=package.get("Patch"), xml_sha256=DB, header_set_sha256=HEADERS,
                  pin_table=pins(mcu, gpio, resources), data_candidates=data,
                  arm=compile_evidence(root, resources, data),
                  resources=resources, input_ioc_sha256=report.get("ioc", {}).get("sha256"))
    if output:
        with publish(output) as folder:
            (folder / "st-evidence.json").write_text(encode(result), encoding="utf-8")
    return result
