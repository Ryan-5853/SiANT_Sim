"""Read a small, audited STM32CubeMX properties subset into a native candidate."""
from hashlib import sha256
import os
from pathlib import Path
import re
import stat

from config import Invalid, choose, encode, export, fields, parse_json, publish
from panel import CONTROLS, candidate

MAX_BYTES = 128 * 1024
SAMPLE = Path(__file__).resolve().parents[2] / "configs/boards/h723-lab.ioc"
# A generic part label cannot attest the final temperature/ordering suffix.
PARTS = ("STM32H723ZETx", "STM32H723ZET6")
SOURCES = {"RCC_USART234578CLKSOURCE_PLL2": "PLL2_Q", "RCC_USART234578CLKSOURCE_D2PCLK1": "PCLK1"}
LOCKS = {
    "Mcu.Family": ("board.device.family", "STM32H7"),
    "Mcu.CPN": ("board.device.part", PARTS[1]),
    "Mcu.Package": ("board.device.package", "LQFP144"),
    "PH0-OSC_IN.Mode": ("resources.clock.crystal_in", "HSE-External-Oscillator"),
    "PH1-OSC_OUT.Mode": ("resources.clock.crystal_out", "HSE-External-Oscillator"),
    "RCC.HSEState.Ext": ("resources.clock.hse_state", "RCC_HSE_ON"),
    "RCC.PWR_Regulator_Voltage_Scale": ("board.clock.vos", "PWR_REGULATOR_VOLTAGE_SCALE0"),
    "RCC.FLatency.Ext": ("board.clock.flash_latency", "FLASH_LATENCY_3"),
    "RCC.D1CPRE.Ext": ("resources.clock.cpu_div", "RCC_SYSCLK_DIV1"),
    "RCC.HPRE": ("board.clock.ahb_div", "RCC_HCLK_DIV2"),
    "RCC.D1PPRE": ("resources.clock.apb3_div", "RCC_APB3_DIV2"),
    "RCC.D2PPRE1": ("resources.clock.apb1_div", "RCC_APB1_DIV2"),
    "RCC.D2PPRE2": ("resources.clock.apb2_div", "RCC_APB2_DIV2"),
    "RCC.D3PPRE": ("resources.clock.apb4_div", "RCC_APB4_DIV2"),
    "RCC.PLL1_VCI_Range": ("resources.clock.pll1_range", "RCC_PLL1VCIRANGE_2"),
    "RCC.PLL2_VCI_Range": ("resources.clock.pll2_range", "RCC_PLL2VCIRANGE_2"),
    "RCC.PLL1_VCO_SEL": ("resources.clock.pll1_vco", "RCC_PLL1VCOWIDE"),
    "RCC.PLL2_VCO_SEL": ("resources.clock.pll2_vco", "RCC_PLL2VCOWIDE"),
    "RCC.PLLFRACN.Ext": ("resources.clock.pll1_frac", 0),
    "RCC.PLL2FRACN.Ext": ("resources.clock.pll2_frac", 0),
    "RCC.HSE_VALUE": ("board.clock.hse_hz", 25000000),
    "RCC.DIVM1": ("board.clock.pll1.m", 5),
    "RCC.DIVN1": ("board.clock.pll1.n", 104),
    "RCC.DIVP1": ("board.clock.pll1.p", 1),
    "RCC.DIVM2": ("board.clock.pll2.m", 5),
    "RCC.DIVN2": ("board.clock.pll2.n", 96),
    "RCC.DIVQ2": ("board.clock.pll2.q", 4),
    "RCC.PLLFRACN": ("resources.clock.pll1_frac", 0),
    "RCC.PLL2FRACN": ("resources.clock.pll2_frac", 0),
    "RCC.SYSCLKSource": ("resources.clock.sysclk_source", "RCC_SYSCLKSOURCE_PLLCLK"),
    "RCC.PLLSource": ("resources.clock.pll_source", "RCC_PLLSOURCE_HSE"),
    "RCC.PLLSourceVirtual": ("resources.clock.pll_source", "RCC_PLLSOURCE_HSE"),
    "RCC.SupplySource": ("board.device.supply", "PWR_LDO_SUPPLY"),
    "USART3.VirtualMode-Asynchronous": ("resources.uart.virtual_mode", "VM_ASYNC"),
    "USART3.OverSampling.Ext": ("board.command.oversampling", "UART_OVERSAMPLING_16"),
    "USART3.ClockPrescaler.Ext": ("board.command.prescaler", "PRESCALER_DIV1"),
    "USART3.WordLength.Ext": ("resources.uart.word_length", "WORDLENGTH_8B"),
    "USART3.StopBits.Ext": ("resources.uart.stop_bits", "STOPBITS_1"),
    "USART3.Parity.Ext": ("resources.uart.parity", "PARITY_NONE"),
    "USART3.HwFlowCtl.Ext": ("resources.uart.flow_control", "UART_HWCONTROL_NONE"),
    "USART3.Mode.Ext": ("resources.uart.mode", "MODE_TX_RX"),
    "USART3.FIFOMode.Ext": ("resources.uart.fifo", "FIFOMODE_DISABLE"),
    "USART3.SwapParam.Ext": ("resources.uart.swap", "ADVFEATURE_SWAP_DISABLE"),
    "USART3.TxPinLevelInvertParam.Ext": ("resources.uart.invert_tx", "ADVFEATURE_TXINV_DISABLE"),
    "USART3.RxPinLevelInvertParam.Ext": ("resources.uart.invert_rx", "ADVFEATURE_RXINV_DISABLE"),
    "USART3.DataInvertParam.Ext": ("resources.uart.invert_data", "ADVFEATURE_DATAINV_DISABLE"),
    "USART3.MSBFirstParam.Ext": ("resources.uart.msb", "ADVFEATURE_MSBFIRST_DISABLE"),
    "USART3.WordLength": ("resources.uart.word_length", "UART_WORDLENGTH_8B"),
    "USART3.StopBits": ("resources.uart.stop_bits", "UART_STOPBITS_1"),
    "USART3.Parity": ("resources.uart.parity", "UART_PARITY_NONE"),
    "USART3.OverSampling": ("resources.uart.oversampling", "UART_OVERSAMPLING_16"),
    "USART3.ClockPrescaler": ("resources.uart.prescaler", "UART_PRESCALER_DIV1"),
    "USART3.HwFlowCtl": ("resources.uart.flow_control", "UART_HWCONTROL_NONE"),
    "USART3.Mode": ("resources.uart.mode", "UART_MODE_TX_RX"),
}
FREQUENCIES = {"RCC.D1CPREFreq_Value": "cpu_hz", "RCC.HCLK3ClockFreq_Value": "ahb_hz",
               "RCC.AHB4Freq_Value": "ahb_hz", "RCC.SYSCLKFreq_VALUE": "cpu_hz", "RCC.CpuClockFreq_Value": "cpu_hz",
               "RCC.AHB12Freq_Value": "ahb_hz", "RCC.AXIClockFreq_Value": "axi_hz",
               "RCC.HCLKFreq_Value": "ahb_hz", "RCC.USART234578Freq_Value": "uart_hz",
               **{f"RCC.APB{i}Freq_Value": "apb_hz" for i in range(1, 5)}}
DMA_LOCKS = {"MemInc": "DMA_MINC_ENABLE", "PeriphInc": "DMA_PINC_DISABLE",
             "PeriphDataAlignment": "DMA_PDATAALIGN_BYTE", "MemDataAlignment": "DMA_MDATAALIGN_BYTE",
             "FIFOMode": "DMA_FIFOMODE_DISABLE", "SyncEnable": "DISABLE", "EventEnable": "DISABLE"}
RESERVED = {"PA13": ("DEBUG_JTMS-SWDIO", "SYS_JTMS-SWDIO"),
            "PA14": ("DEBUG_JTCK-SWCLK", "SYS_JTCK-SWCLK"),
            "PH0": ("RCC_OSC_IN",), "PH1": ("RCC_OSC_OUT",)}


def read_file(path, limit=MAX_BYTES):
    """Do not follow a final symlink, wait on a FIFO or read a device."""
    try:
        mode = path.lstat().st_mode
        if stat.S_ISREG(mode):
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as source:
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    raw = source.read(limit + 1)
                    if len(raw) <= limit:
                        return raw
                    raise Invalid("SIZE", "input", f"文件上限为 {limit} B")
    except OSError as exc:
        raise Invalid("INPUT", "input", "无法读取输入文件", status=5) from exc
    raise Invalid("INPUT", "input", "仅支持普通文件")


def properties(raw):
    if len(raw) > MAX_BYTES:
        raise Invalid("SIZE", "ioc", "原文上限为 128 KiB")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise Invalid("IOC_FORMAT", "ioc", "需要 UTF-8 文本") from exc
    text = text.replace("\r\n", "\n")
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]", text):
        raise Invalid("IOC_FORMAT", "ioc", "不支持控制字符或非标准换行")
    rows = text.splitlines()
    if len(rows) > 4096:
        raise Invalid("SIZE", "ioc", "文本上限为 4096 行")
    values, lines = {}, {}
    for n, row in enumerate(rows, start=1):
        if not row.strip() or row.lstrip().startswith(("#", "!")):
            continue
        key, sep, value = row.partition("=")
        if (not sep or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./()#-]{0,127}", key)
                or value.endswith("\\")):
            raise Invalid("IOC_FORMAT", f"ioc[{n}]", "仅接受单行 key=value，键长上限为 128")
        if key in values:
            raise Invalid("IOC_DUPLICATE", key, f"第 {lines[key]} 和 {n} 行重复声明")
        values[key], lines[key] = value, n
    return values, lines


def leaves(obj, path):
    if isinstance(obj, dict) and obj:
        for k, v in obj.items():
            yield from leaves(v, path + "." + k)
    else:
        yield path


def inspect_ioc(raw):
    data, lines = properties(raw)
    mapped, selected, owners = {}, {}, {}

    def fail(key, message, code="IOC_CONFLICT", expected=()):
        raise Invalid(code, key, f"第 {lines[key]} 行，{message}", candidates=expected)

    def record(key, field, value):
        mapped[key] = dict(key=key, line=lines[key], field=field, value=value)

    def setting(key, name, value):
        if name in selected:
            fail(key, f"与第 {lines[owners[name]]} 行重复分配 {name}")
        path, choices = CONTROLS[name]
        if value not in choices:
            fail(key, f"超出示例支持的 {name}", "PIN" if name.endswith("_pin") else "IOC_UNSUPPORTED", choices)
        selected[name], owners[name] = value, key
        record(key, "board." + ".".join(path), value)

    def check(key, field, expected):
        if key not in data:
            return
        if data[key] != str(expected):
            code = "IOC_DEVICE" if field.startswith("board.device.") else "IOC_CONFLICT"
            fail(key, f"与锁定的 {field}={expected} 不符", code, [expected])
        record(key, field, expected)

    for key in ("Mcu.Name", "Mcu.Package"):
        if key not in data:
            raise Invalid("IOC_MISSING", key, "缺少 MCU 识别信息")
    for key in ("Mcu.Name", "Mcu.UserName", "ProjectManager.DeviceId"):
        if key in data:
            if data[key] not in PARTS:
                fail(key, "仅导入 H723ZETx", "IOC_DEVICE", PARTS)
            record(key, "board.device.part" if data[key] == PARTS[1] else "device.series", data[key])
    for key, (field, expected) in LOCKS.items():
        check(key, field, expected)

    assigned, pin_list, dma_list, instances = {}, {}, {}, {}
    for key, value in data.items():
        if re.fullmatch(r"Mcu\.Pin[0-9]+", key):
            pin_list[value] = key
        if re.fullmatch(r"Dma\.Request[0-9]+", key):
            if value in dma_list:
                fail(key, "DMA 请求重复")
            dma_list[value] = key
        if key == "USART3.BaudRate":
            if not re.fullmatch(r"[1-9][0-9]{0,7}", value):
                fail(key, "波特率应为正整数", "IOC_FORMAT")
            setting(key, "baud", int(value))
        if key in ("RCC.USART234578CLockSelection", "RCC.USART234578ClockSelection"):
            setting(key, "uart_source", SOURCES.get(value))
        pad = re.fullmatch(r"(P[A-K](?:1[0-5]|[0-9]))(?:[-(].*)?\.Signal", key)
        if pad:
            pin = pad.group(1)
            if pin in assigned:
                fail(key, f"{pin} 与第 {lines[assigned[pin]]} 行重复分配")
            assigned[pin] = key
            if pin in RESERVED:
                if value not in RESERVED[pin]:
                    fail(key, f"{pin} 由 SWD 或 HSE 保留")
                record(key, "resources.pins." + pin, value)
            if value in ("USART3_RX", "USART3_TX"):
                setting(key, value[-2:].lower() + "_pin", pin)
                check(pin + ".Mode", "resources.uart.mode", "Asynchronous")
            elif value.startswith("USART3_"):
                fail(key, "仅支持 USART3 全双工 RX/TX", "IOC_UNSUPPORTED")
        if key.startswith("Dma.") and key.endswith(".Instance"):
            instances[key] = value
            dma = re.fullmatch(r"Dma\.USART3_(RX|TX)\.([0-9]+)\.Instance", key)
            if not dma:
                continue
            direction, index = dma.groups()
            name = direction.lower()
            match = re.fullmatch(r"DMA1_Stream([0-7])", value)
            if not match:
                fail(key, "仅支持 DMA1 Stream0..7", "IOC_UNSUPPORTED")
            setting(key, name + "_stream", int(match.group(1)))
            prefix = key[:-len("Instance")]
            locks = dict(DMA_LOCKS, Direction="DMA_PERIPH_TO_MEMORY" if name == "rx" else "DMA_MEMORY_TO_PERIPH",
                         Mode="DMA_CIRCULAR" if name == "rx" else "DMA_NORMAL")
            for item, expected in locks.items():
                check(prefix + item, "resources.dma." + name + "." + item, expected)
            check("Dma.Request" + index, f"board.dma.{name}.request", "USART3_" + direction)

    for name in ("rx_pin", "tx_pin", "rx_stream", "tx_stream"):
        if name not in selected:
            raise Invalid("IOC_MISSING", name, "需明确声明 USART3 两个引脚和 DMA1 收发 Stream")
        if name.endswith("_pin") and pin_list:
            pin = selected[name]
            if pin not in pin_list:
                fail(owners[name], f"{pin} 未列入 Mcu.Pin 表")
            record(pin_list[pin], "board.command." + name[:2] + ".pin", pin)
        if name.endswith("_stream"):
            request = "USART3_" + name[:2].upper()
            if dma_list and dma_list.get(request) not in mapped:
                fail(owners[name], f"{request} 与 Dma.Request 序号不一致")
    if "baud" not in selected:
        raise Invalid("IOC_MISSING", "USART3.BaudRate", "需明确指定波特率")

    report = candidate(selected)
    resources = report["resources"]
    for key, name in FREQUENCIES.items():
        check(key, "resources.clock." + name, resources["clock"][name])
    for key, value in instances.items():
        if key not in mapped and value + "_IRQn" in resources["irq"]:
            fail(key, "该 DMA Stream 已分配给 USART3")
    for irq, desc in resources["irq"].items():
        key = "NVIC." + irq
        if key in data and irq != "SysTick_IRQn":
            bits = data[key].replace(r"\:", ":").split(":")
            if bits[:3] != ["true", str(desc["priority"]), "0"]:
                fail(key, "要求启用中断，抢占优先级 5，子优先级 0")
            owner = "command" if irq == "USART3_IRQn" else next(
                "dma." + d for d, dma in resources["dma"].items() if dma["irq"] == irq)
            record(key, "board." + owner + ".irq_priority", desc["priority"])
    for table, marker, count in ((pin_list, "Mcu.Pin", "Mcu.PinsNb"), (dma_list, "Dma.Request", "Dma.RequestsNb")):
        if count in data:
            if data[count] != str(len(table)) or any(marker + str(i) not in data for i in range(len(table))):
                fail(count, "清单长度、编号或重复项不符")
    assumed = set(leaves(report["resolved"]["board"], "board")) - {m["field"] for m in mapped.values()}
    report["ioc"] = dict(sha256=sha256(raw).hexdigest(), bytes=len(raw), generator_verified=False,
                         mapped=sorted(mapped.values(), key=lambda m: m["line"]), assumed=sorted(assumed),
                         unmapped=[dict(key=k, line=n) for k, n in lines.items() if k not in mapped])
    return report


def import_ioc(stream, source, output):
    if source is None:
        if output is not None:
            raise Invalid("ARGUMENT", "output", "stdin 预览不接收路径")
        envelope = stream.read(MAX_BYTES * 2 + 1)
        if len(envelope) > MAX_BYTES * 2:
            raise Invalid("SIZE", "stdin", "请求上限为 256 KiB")
        req = parse_json(envelope, "import-ioc", "stdin")
        fields(req, "import-ioc", "schema_version sample ioc")
        choose(req["schema_version"], "schema_version", 1)
        choose(req["sample"], "sample", "h723-lab")
        if type(req["ioc"]) is not str:
            raise Invalid("TYPE", "ioc", "需要 .ioc 文本")
        raw = req["ioc"].encode()
    else:
        raw = read_file(source)
    report = inspect_ioc(raw)
    if output is not None:
        with publish(output) as folder:
            export(folder, report)
            for name, obj in (("board", report["resolved"]["board"]), ("import", report)):
                (folder / (name + ".json")).write_text(encode(obj), encoding="utf-8")
    return report
