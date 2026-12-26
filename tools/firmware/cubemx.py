"""Read-only verifier for the pinned Linux CubeMX H723ZE laboratory run layout.

Only known relative paths are read. Neither the input project nor its generated
scripts are executed. This checker compares generated resources, not C semantics.
"""
import csv
from hashlib import sha256
from io import StringIO
import re
from xml.etree import ElementTree

from config import Invalid, encode, publish
from ioc import inspect_ioc, properties, read_file
from st_check import compile_evidence, pins, read_db
from st_data import data_candidates

NAME = "SiANT_H723ZE"
DB181 = {
    "mcu/STM32H723ZETx.xml": "56aad3ed203060155a2e691467a681a9a7289f4f038a5230de0a4777d05dd182",
    "mcu/IP/GPIO-STM32H72_gpio_v1_0_Modes.xml": "d9ad4b7fb79cdf9b057143c8947692719db3d8cc1006501be0072a6116aa1a23",
}
LOCKED = {
    "File.Version": "6", "MxCube.Version": "6.18.1", "MxDb.Version": "DB.6.0.181",
    "Mcu.CPN": "STM32H723ZET6", "Mcu.Package": "LQFP144",
    "ProjectManager.ProjectName": NAME, "ProjectManager.TargetToolchain": "CMake",
    "ProjectManager.FirmwarePackage": "STM32Cube FW_H7 V1.13.1",
    "RCC.PLLSourceVirtual": "RCC_PLLSOURCE_HSE", "RCC.HSE_VALUE": "25000000",
    "RCC.USART234578CLockSelection": "RCC_USART234578CLKSOURCE_PLL2",
    "RCC.PWR_Regulator_Voltage_Scale": "PWR_REGULATOR_VOLTAGE_SCALE0",
    "RCC.SupplySource": "PWR_LDO_SUPPLY", "RCC.HPRE": "RCC_HCLK_DIV2",
    "RCC.DIVM1": "5", "RCC.DIVN1": "104", "RCC.DIVP1": "1",
    "RCC.DIVM2": "5", "RCC.DIVN2": "96", "RCC.DIVQ2": "4",
    "Mcu.PinsNb": "7", "Dma.RequestsNb": "2",
    "PD8.Signal": "USART3_TX", "PD9.Signal": "USART3_RX",
    "PA13(JTMS/SWDIO).Signal": "DEBUG_JTMS-SWDIO", "PA14(JTCK/SWCLK).Signal": "DEBUG_JTCK-SWCLK",
    "PH0-OSC_IN.Signal": "RCC_OSC_IN", "PH1-OSC_OUT.Signal": "RCC_OSC_OUT",
}
PROJECT_FILES = ("Src/main.c", "Src/stm32h7xx_hal_msp.c", "Src/stm32h7xx_it.c",
                 "Inc/stm32h7xx_it.h", "Inc/stm32h7xx_hal_conf.h", "cmake/stm32cubemx/CMakeLists.txt",
                 "STM32H723xx_FLASH.ld", "startup_stm32h723xx.s")


def require(ok, field):
    if not ok:
        raise Invalid("CUBEMX_MISMATCH", field, "生成结果与锁定版本、资源或文件布局不符", status=4)


def check_log(log):
    errors = [s for s in log.splitlines() if "[ERROR]" in s]
    # The process is deliberately run without network access. Keep these diagnostics
    # visible. Do not whitelist a general download, package, migration or build failure.
    require(all(re.search(r"\[ERROR\] ConfigurationRetriever:\d+ - IOException on connection: sw-center\.st\.com$",
                          line) for line in errors), "mx.log.errors")
    require(not re.search(r"\b(?:migration|migrated|migrating)\b", log, re.I), "mx.log.migration")
    tail = log.split("project generate\n")
    require(len(tail) == 2 and tail[1].rstrip().endswith("\nOK\nexit\nBye bye"), "mx.log.exit")
    return dict(offline_catalog_errors=len(errors), warnings=log.count("[WARN]"))


def check_csv(text, table):
    try:
        rows = list(csv.reader(StringIO(text), strict=True))
    except csv.Error as exc:
        raise Invalid("CUBEMX_MISMATCH", "pinout.csv", "无效 CSV", status=4) from exc
    require(len(rows) == 145 and rows[0] == ["Position", "Name", "Type", "Signal", "Label"], "pinout.csv")
    for i, row in enumerate(rows[1:], 1):
        require(len(row) == 5 and row[0] == str(i), "pinout.csv.position")
        pad = re.split(r"[-(]", row[1])[0]
        item = table.get(pad)
        if item:
            require(item["package_pin"] == i, "pinout.csv." + pad)
            require(row[3] == (item["signal"] if item["selected"] and pad != "NRST" else ""),
                    "pinout.csv." + pad)
        else:
            require(not row[3], "pinout.csv.extra")
    for pad, item in table.items():
        require(re.split(r"[-(]", rows[item["package_pin"]][1])[0] == pad, "pinout.csv." + pad)


def check_iocs(inputs):
    reports, hardware = [], []
    for name, raw in inputs.items():
        report = inspect_ioc(raw)
        values, _ = properties(raw)
        for key, expected in LOCKED.items():
            if key == "RCC.PLLSourceVirtual" and not reports and key not in values:
                key = "RCC.PLLSource"  # The seed spelling becomes PLLSourceVirtual in the project.
            require(values.get(key) == expected, name + "." + key)
        selected = (values.get("PD8.GPIO_PuPd", "GPIO_NOPULL"),
                    values.get("PD8.GPIO_Speed", "GPIO_SPEED_FREQ_LOW"),
                    values.get("Dma.USART3_RX.0.Priority"), values.get("RCC.DIVQ1"))
        require(selected in (("GPIO_PULLUP", "GPIO_SPEED_FREQ_HIGH", "DMA_PRIORITY_LOW", "2"),
                             ("GPIO_NOPULL", "GPIO_SPEED_FREQ_LOW", "DMA_PRIORITY_HIGH", "4")),
                name + ".gpio_dma_profile")
        require(values.get("PD9.GPIO_PuPd", "GPIO_NOPULL") == selected[0] and
                values.get("PD9.GPIO_Speed", "GPIO_SPEED_FREQ_LOW") == selected[1], name + ".PD9")
        hardware.append(selected)
        for direction, index in (("rx", 0), ("tx", 1)):
            prefix = f"Dma.USART3_{direction.upper()}.{index}."
            for key in ("Instance", "Direction", "Mode", "MemInc", "PeriphInc", "MemDataAlignment",
                        "PeriphDataAlignment", "FIFOMode"):
                require(prefix + key in values, name + "." + prefix + key)
            require(values.get(prefix + "Priority") == selected[2], name + "." + prefix + "Priority")
            irq = "NVIC." + report["resources"]["dma"][direction]["irq"]
            require(irq in values, name + "." + irq)
        require("NVIC.USART3_IRQn" in values, name + ".NVIC.USART3_IRQn")
        if reports:
            require(report["settings"] == reports[0]["settings"] and selected == hardware[0], name + ".settings")
        reports.append(report)
    return reports[1], hardware[0]


def compact(text):
    # Evaluate only the fixed generated shape, excluding comments and strings.
    return re.sub(r"\s+", "", re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"', "", text, flags=re.S))


def timebase(files, project_ioc):
    """Source-level marker. Only the link audit can confirm strong vector binding."""
    ioc, _ = properties(project_ioc)
    configured = ioc.get("NVIC.SysTick_IRQn", "").replace(r"\:", ":").split(":")
    handler = "SysTick_Handler"
    irq = files["Src/stm32h7xx_it.c"]
    header = files["Inc/stm32h7xx_it.h"]
    conf = files["Inc/stm32h7xx_hal_conf.h"]
    startup = files["startup_stm32h723xx.s"]
    targets = files["cmake/stm32cubemx/CMakeLists.txt"]

    def without_comments(raw):
        return re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"', " ", raw, flags=re.S)

    source = without_comments(irq)
    signature = r"^[ \t]*void\s+SysTick_Handler\s*\(\s*void\s*\)"
    body = re.findall(signature + r"\s*\{([^{}]*)\}", source, re.M)
    statements = compact(body[0]) if len(body) == 1 else ""
    assembly = without_comments(startup)
    vector = re.search(r"(?m)^g_pfnVectors:\s*$", assembly)
    words = re.findall(r"(?m)^\s*\.word\s+(\S+)", assembly[vector.end():]) if vector else []
    checks = dict(
        nvic_enabled=configured[:3] == ["true", "15", "0"],
        generation_flag=configured[3:8] == ["false", "false", "true", "false", "true"],
        tick_priority=len(re.findall(r"(?m)^\s*#define\s+TICK_INT_PRIORITY\s+\(15UL\)\s*$",
                                     without_comments(conf))) == 1,
        source_in_target=sum(line.strip().endswith("/Src/stm32h7xx_it.c")
                             and not line.strip().startswith("#") for line in targets.splitlines()) == 1,
        vector_slot_15=len(words) >= 16 and words[15] == handler,
        handler_declared=len(re.findall(signature + r"\s*;", without_comments(header), re.M)) == 1,
        handler_defined=len(body) == 1 and source.count(handler) == 1 and
                        not re.search(r"(?m)^\s*#\s*(?!include\b)\w+|\b(?:static|__weak|__attribute__)\b",
                                      source),
        increments_tick=statements in ("HAL_IncTick();", "HAL_IncTick();HAL_SYSTICK_IRQHandler();")
                        and source.count("HAL_IncTick") == 1,
    )
    missing = [key for key, passed in checks.items() if not passed]
    return dict(source="SysTick", source_checks=checks, source_complete=not missing, missing=missing,
                status="source_checked" if not missing else "incomplete",
                elf_binding_verified=False, hardware_verified=False, deployable=False)


def check_hal(files, report, hardware):
    pull, speed, priority, pllq = hardware
    main, msp, irq, _, conf, cmake, linker, startup = [files[f] for f in PROJECT_FILES]
    begin, end = "/* USER CODE BEGIN 2 */", "/* USER CODE END 2 */"
    require(main.count(begin) == main.count(end) == 1, "main.user_hook")
    left, right = main.split(begin)
    require(right.lstrip().startswith(end), "main.user_hook.contents")
    require(compact(left).endswith("HAL_Init();SystemClock_Config();MX_GPIO_Init();MX_DMA_Init();"
                                   "MX_USART3_UART_Init();"), "main.init_order")
    main, msp, irq = map(compact, (main, msp, irq))
    checks = 0

    def one(text, value):
        nonlocal checks
        require(text.count(value) == 1, value)
        checks += 1

    def assignments(text, prefix, **items):
        for key, value in items.items():
            target = prefix + "." + key + "="
            one(text, target)
            require(target + str(value) + ";" in text, target)

    for term in ("HAL_PWREx_ConfigSupply(PWR_LDO_SUPPLY);",
                 "__HAL_PWR_VOLTAGESCALING_CONFIG(PWR_REGULATOR_VOLTAGE_SCALE0);",
                 "HAL_RCC_OscConfig(&RCC_OscInitStruct)", "HAL_RCC_ClockConfig(&RCC_ClkInitStruct,FLASH_LATENCY_3)",
                 "__HAL_RCC_DMA1_CLK_ENABLE();", "HAL_UART_Init(&huart3)", "HAL_UARTEx_DisableFifoMode(&huart3)"):
        one(main, term)
    assignments(main, "RCC_OscInitStruct", OscillatorType="RCC_OSCILLATORTYPE_HSE", HSEState="RCC_HSE_ON")
    assignments(main, "RCC_OscInitStruct.PLL", PLLState="RCC_PLL_ON", PLLSource="RCC_PLLSOURCE_HSE",
                PLLM=5, PLLN=104, PLLP=1, PLLQ=pllq, PLLR=2, PLLRGE="RCC_PLL1VCIRANGE_2",
                PLLVCOSEL="RCC_PLL1VCOWIDE", PLLFRACN=0)
    assignments(main, "RCC_ClkInitStruct", SYSCLKSource="RCC_SYSCLKSOURCE_PLLCLK",
                SYSCLKDivider="RCC_SYSCLK_DIV1", AHBCLKDivider="RCC_HCLK_DIV2",
                **{f"APB{i}CLKDivider": f"RCC_APB{i}_DIV2" for i in range(1, 5)})
    assignments(main, "huart3", Instance="USART3")
    assignments(main, "huart3.Init", BaudRate=report["settings"]["baud"], WordLength="UART_WORDLENGTH_8B",
                StopBits="UART_STOPBITS_1", Parity="UART_PARITY_NONE", Mode="UART_MODE_TX_RX",
                HwFlowCtl="UART_HWCONTROL_NONE", OverSampling="UART_OVERSAMPLING_16",
                OneBitSampling="UART_ONE_BIT_SAMPLE_DISABLE", ClockPrescaler="UART_PRESCALER_DIV1")
    assignments(msp, "PeriphClkInitStruct", PeriphClockSelection="RCC_PERIPHCLK_USART3",
                Usart234578ClockSelection="RCC_USART234578CLKSOURCE_PLL2")
    assignments(msp, "PeriphClkInitStruct.PLL2", PLL2M=5, PLL2N=96, PLL2P=2, PLL2Q=4, PLL2R=2,
                PLL2RGE="RCC_PLL2VCIRANGE_2", PLL2VCOSEL="RCC_PLL2VCOWIDE", PLL2FRACN=0)
    assignments(msp, "GPIO_InitStruct", Pin="GPIO_PIN_8|GPIO_PIN_9", Mode="GPIO_MODE_AF_PP",
                Pull=pull, Speed=speed, Alternate="GPIO_AF7_USART3")
    for term in ("HAL_RCCEx_PeriphCLKConfig(&PeriphClkInitStruct)", "__HAL_RCC_USART3_CLK_ENABLE();",
                 "__HAL_RCC_GPIOD_CLK_ENABLE();", "HAL_GPIO_Init(GPIOD,&GPIO_InitStruct);"):
        one(msp, term)
    for name, dma in report["resources"]["dma"].items():
        handle = "hdma_usart3_" + name
        assignments(msp, handle, Instance="DMA1_Stream" + str(dma["stream"]))
        assignments(msp, handle + ".Init", Request=dma["request"],
                    Direction="DMA_PERIPH_TO_MEMORY" if name == "rx" else "DMA_MEMORY_TO_PERIPH",
                    Mode="DMA_" + dma["mode"].upper(), MemInc="DMA_MINC_ENABLE", PeriphInc="DMA_PINC_DISABLE",
                    MemDataAlignment="DMA_MDATAALIGN_BYTE", PeriphDataAlignment="DMA_PDATAALIGN_BYTE",
                    Priority=priority, FIFOMode="DMA_FIFOMODE_DISABLE")
        one(msp, f"HAL_DMA_Init(&{handle})")
        one(msp, f"__HAL_LINKDMA(huart,hdma{name},{handle});")
    for label, item in report["resources"]["irq"].items():
        if label == "SysTick_IRQn":
            continue
        source = msp if label == "USART3_IRQn" else main
        one(source, f"HAL_NVIC_SetPriority({label},{item['priority']},0);")
        one(source, f"HAL_NVIC_EnableIRQ({label});")
        handler = label[:-1] + "Handler"
        body = "HAL_UART_IRQHandler(&huart3);"
        for name, dma in report["resources"]["dma"].items():
            if label == dma["irq"]:
                body = f"HAL_DMA_IRQHandler(&hdma_usart3_{name});"
        one(irq, "void" + handler + "(void){" + body + "}")
        require(len(re.findall(r"^\s*\.word\s+" + handler + r"\b", startup, re.M)) == 1, handler)
    require(re.findall(r"^#define\s+HSE_VALUE\s+\((\d+)UL\)", conf, re.M) == ["25000000"], "HSE_VALUE")
    require("STM32H723xx" in cmake and "startup_stm32h723xx.s" in cmake, "CMake.device")
    for region, address, kb in (("FLASH", 0x08000000, 512), ("RAM_D1", 0x24000000, 320),
                                ("RAM_D2", 0x30000000, 32), ("RAM_D3", 0x38000000, 16),
                                ("ITCMRAM", 0, 64), ("DTCMRAM", 0x20000000, 128)):
        match = re.findall(r"^" + region + r"\s+\(\w+\)\s*:\s*ORIGIN\s*=\s*(0x[0-9a-fA-F]+),"
                           r"\s*LENGTH\s*=\s*([0-9]+)K", linker, re.M)
        require(len(match) == 1 and (int(match[0][0], 16), int(match[0][1])) == (address, kb), region)
    return checks


def verify_cube(run, root, db, output):
    if not run or not root or not db:
        raise Invalid("ARGUMENT", "verify-cubemx", "需指定 --input 运行目录、--vendor-root 和 --cube-db")
    hashes = {}

    def load(name):
        path = run / name
        require(not any(p.is_symlink() for p in path.parents if p.is_relative_to(run)), name)
        raw = read_file(path, 4 << 20)
        hashes[name] = sha256(raw).hexdigest()
        return raw

    def text(name):
        try:
            return load(name).decode("utf-8-sig").replace("\r\n", "\n")
        except UnicodeError as exc:
            raise Invalid("CUBEMX_MISMATCH", name, "需要 UTF-8 文本", status=4) from exc

    log = check_log(text("mx.log"))
    docs = {name: load(name) for name in (NAME + ".ioc", f"{NAME}/{NAME}.ioc", "defaults.ioc")}
    report, hardware = check_iocs(docs)
    resources = report["resources"]
    mcu, gpio, _ = read_db(root)
    table = pins(mcu, gpio, resources)
    embedded = []
    for name, digest in DB181.items():
        raw = read_file(db / name, 4 << 20)
        require(sha256(raw).hexdigest() == digest, name)
        embedded.append(ElementTree.fromstring(raw))
    require(pins(*embedded, resources) == table, "DB.6.0.181")
    check_csv(text("pinout.csv"), table)
    files = {name: text(NAME + "/" + name) for name in PROJECT_FILES}
    count = check_hal(files, report, hardware)
    tick = timebase(files, docs[f"{NAME}/{NAME}.ioc"])
    data = data_candidates(mcu, gpio, resources)
    require(data_candidates(*embedded, resources) == data, "DB.6.0.181.OCTOSPI")
    arm = compile_evidence(root, resources, data)
    differences = [] if hardware[0] == "GPIO_PULLUP" else [
        dict(field="uart.pull", generated="GPIO_NOPULL", native="GPIO_PULLUP"),
        dict(field="uart.speed", generated="GPIO_SPEED_FREQ_LOW", native="GPIO_SPEED_FREQ_HIGH"),
        dict(field="dma.priority", generated="DMA_PRIORITY_HIGH", native="DMA_PRIORITY_LOW"),
        dict(field="pll1.q", generated=4, native=2, native_output_enabled=False),
    ]
    result = dict(schema_version=1, ok=True, generator_verified=True, hardware_verified=False, deployable=False,
                  scope="linux-cubemx-6.18.1-generated-resources", native_runtime_linked=False, part=LOCKED["Mcu.CPN"],
                  package=LOCKED["Mcu.Package"], db="DB.6.0.181", firmware_package=LOCKED["ProjectManager.FirmwarePackage"],
                  sha256=hashes, database_sha256=DB181, generator_log=log, settings=report["settings"],
                  ioc=dict(report["ioc"], generator_verified=True), pin_table=table, arm=arm,
                  data_candidates=data, hal_checks=count, native_differences=differences, hal_timebase=tick,
                  clock=resources["clock"], changes=report["changes"], resource_changes=report["resource_changes"])
    if output:
        with publish(output) as folder:
            (folder / "cubemx-evidence.json").write_text(encode(result), encoding="utf-8")
    return result
