"""Pin and silicon candidates only. No board configuration or exchange protocol."""
from hashlib import sha256
from pathlib import Path
import re

from config import Invalid
from project import run


def require(ok, field):
    if not ok:
        raise Invalid("ST_MISMATCH", "OCTOSPI." + field, "数据口器件资源不符", status=4)


def example(pads, signals):
    """One distinct pad per requested manager signal. No controller binding."""
    choices = {s: [p for p in pads if p["signal"] == s and not p["blocked_by"]] for s in signals}
    order = sorted(signals, key=lambda s: (len(choices[s]), s))
    owners = {}

    def assign(s, seen):
        for candidate in choices[s]:
            pin = candidate["pin"]
            if pin in seen:
                continue
            seen.add(pin)
            if pin not in owners or assign(owners[pin]["signal"], seen):
                owners[pin] = candidate
                return True
        return False

    if not all(assign(s, set()) for s in order):
        return None
    return {p["signal"]: p["pin"] for p in owners.values()}


def data_candidates(mcu, gpio, resources):
    for name in ("OCTOSPI1", "OCTOSPI2", "OCTOSPIM", "MDMA"):
        require(mcu.find(f"{{*}}IP[@InstanceName='{name}']") is not None, name)

    pads = []
    for pad in mcu.findall("{*}Pin"):
        pin = re.split(r"[-(]", pad.get("Name"))[0]
        for item in pad.findall("{*}Signal"):
            signal = item.get("Name")
            if not signal.startswith("OCTOSPI"):
                continue
            match = re.fullmatch(r"OCTOSPIM_(P[12])_(CLK|NCLK|DQS|NCS|IO[0-7])", signal)
            require(match, signal)
            port = match[1]
            path = (f".//{{*}}GPIO_Pin[@Name='{pin}']/{{*}}PinSignal[@Name='{signal}']"
                    "/{*}SpecificParameter[@Name='GPIO_AF']/{*}PossibleValue")
            values = gpio.findall(path)
            require(len(values) == 1, pin + "." + signal)
            name = values[0].text
            af = re.fullmatch(r"GPIO_AF([0-9]|1[0-5])_OCTOSPIM_" + port, name or "")
            require(af, pin + ".af")
            owner = resources["pins"].get(pin)
            if pin.endswith("_C"):
                owner = "analog_switch_unverified"
            pads.append(dict(port=port, signal=signal, pin=pin, package_pin=int(pad.get("Position")),
                             af=int(af[1]), macro=name, blocked_by=owner))
    pads.sort(key=lambda p: (p["signal"], p["package_pin"]))
    require(len(pads) == len({(p["signal"], p["pin"]) for p in pads}) == 61, "pad_count")
    examples = {}
    for port in ("P1", "P2"):
        prefix = "OCTOSPIM_" + port + "_"
        base = [prefix + s for s in ("CLK", "NCS", *(f"IO{i}" for i in range(8)))]
        examples[port] = dict(octal=example(pads, base), octal_with_dqs=example(pads, base + [prefix + "DQS"]))

    return dict(scope="chip_and_resolved_pins_only", pin_options=pads, illustrative_pin_sets=examples,
                reserved=False, deployable=False, hardware_verified=False, physical_protocol=None,
                selected_controller=None, selected_io_manager_port=None, selected_mdma_channel=None,
                clock=dict(shared_selector=["D1HCLK", "PLL1_Q", "PLL2_R", "CLKP"],
                           selected=None, prescaler=None, bus_hz=None, measured_bandwidth=None),
                mdma=dict(channels=list(range(16)), shared_irq=122, dmamux=False,
                          requests={"OCTOSPI1": dict(fifo_threshold=22, transfer_complete=23),
                                    "OCTOSPI2": dict(fifo_threshold=32, transfer_complete=33)}),
                command_dmamux1={k: dict(channel=d["stream"], request=d["request_id"])
                                  for k, d in resources["dma"].items()},
                missing=["schematic", "voltage_and_load", "silicon_revision", "io_manager_mux",
                         "clock_and_sampling", "window_grants", "read_write_framing",
                         "segmentation_and_ready", "recovery", "external_commit"])


def data_checks(candidates):
    tests = {
        "__SCB_DCACHE_LINE_SIZE": 32, "__DCACHE_PRESENT": 1,
        "OCTOSPI1_R_BASE": 0x52005000, "OCTOSPI2_R_BASE": 0x5200a000, "OCTOSPIM_BASE": 0x5200b400,
        "offsetof(OCTOSPI_TypeDef, DR)": 0x50, "MDMA_BASE": 0x52000000,
        "MDMA_IRQn": candidates["mdma"]["shared_irq"], "OCTOSPI1_IRQn": 92, "OCTOSPI2_IRQn": 150,
        "RCC_AHB3ENR_MDMAEN": 1, "RCC_AHB3ENR_OSPI1EN": 1 << 14,
        "RCC_AHB3ENR_OSPI2EN": 1 << 19, "RCC_AHB3ENR_IOMNGREN": 1 << 21,
        "offsetof(RCC_TypeDef, AHB3ENR)": 0xd4, "RCC_D1CCIPR_OCTOSPISEL": 0x30,
        "RCC_OSPICLKSOURCE_D1HCLK": 0, "RCC_OSPICLKSOURCE_PLL": 0x10,
        "RCC_OSPICLKSOURCE_PLL2": 0x20, "RCC_OSPICLKSOURCE_CLKP": 0x30,
        "DMAMUX_CxCR_DMAREQ_ID": 0xff, "DMA_REQUEST_USART3_RX": 45, "DMA_REQUEST_USART3_TX": 46,
    }
    for i in range(16):
        tests[f"MDMA_Channel{i}_BASE"] = 0x52000040 + 0x40 * i
    for i in (1, 2):
        requests = candidates["mdma"]["requests"][f"OCTOSPI{i}"]
        tests[f"MDMA_REQUEST_OCTOSPI{i}_FIFO_TH"] = requests["fifo_threshold"]
        tests[f"MDMA_REQUEST_OCTOSPI{i}_TC"] = requests["transfer_complete"]
    for pad in candidates["pin_options"]:
        tests[pad["macro"]] = pad["af"]
    return tests


def compile_data(dest, includes, candidates):
    """Check a small CMSIS cache adapter and HAL ABI without linking or running them."""
    runtime = Path(__file__).resolve().parents[2] / "firmware/runtime"
    checks = data_checks(candidates)
    source = dest / "data_check.c"
    lines = ['#include <stddef.h>', '#include "stm32h7xx_hal.h"', '#include "port_hal.h"']
    for key, expected in checks.items():
        lines.append(f'_Static_assert(({key}) == {expected}u, "{key}");')
    callbacks = ("HAL_OSPI_RxCpltCallback", "HAL_OSPI_TxCpltCallback", "HAL_OSPI_ErrorCallback",
                 "HAL_OSPI_AbortCpltCallback", "HAL_OSPI_TimeOutCallback")
    for symbol in callbacks:
        lines.append(f'_Static_assert(_Generic(&{symbol}, void (*)(OSPI_HandleTypeDef *): 1, default: 0), "{symbol}");')
    lines.append("""
/* Compile-only test. No vector, initialization or physical transfer. */
void cache_contract(void *context, enum fw_cache_op op, uint8_t *p, uint32_t size)
{
    (void)context;
    switch (op) {
    case FW_CLEAN: SCB_CleanDCache_by_Addr(p, (int32_t)size); break;
    case FW_CLEAN_INVALIDATE: SCB_CleanInvalidateDCache_by_Addr(p, (int32_t)size); break;
    case FW_INVALIDATE: SCB_InvalidateDCache_by_Addr(p, (int32_t)size); break;
    case FW_BARRIER: __DSB(); break;
    }
}
const struct fw_hal_ops cache_typecheck = {.cache = cache_contract};
""")
    source.write_text("\n".join(lines), encoding="utf-8")
    run(["arm-none-eabi-gcc", "-std=c11", "-mcpu=cortex-m7", "-mthumb", "-mfpu=fpv5-d16",
         "-mfloat-abi=hard", "-Os", "-DSTM32H723xx", "-DUSE_HAL_DRIVER", "-I", dest, "-I", runtime,
         *includes, "-Werror", "-c", source, "-o", dest / "data_check.o"])
    return dict(constants=len(checks), callbacks=list(callbacks), cache_adapter="compiled_only",
                source_sha256=sha256(source.read_bytes()).hexdigest(),
                object_sha256=sha256((dest / "data_check.o").read_bytes()).hexdigest())
