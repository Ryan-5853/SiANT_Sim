"""Synthetic H723ZE command profile. Hardware references and limits in docs/progress/firmware.md."""
from config import Invalid, choose, fields, fixed, identifier, inputs, number


KIB = 1024
PINS = {"tx": ("PD8", "PB10", "PC10"), "rx": ("PD9", "PB11", "PC11")}
DMA_IRQS = (11, 12, 13, 14, 15, 16, 17, 47)
OPS = ["NOP", "HALT", "RESET", "REPORT", "COPY", "FILL"]


def clocks(clock):
    path = "board.clock"
    fields(clock, path, "source hse_hz bypass pll1 pll2 ahb_div apb_div vos boost flash_latency uart_source")
    fixed(clock, path, source="HSE", hse_hz=25000000, bypass=False, vos="VOS0",
          boost=False, flash_latency=3, ahb_div=2, apb_div=2)
    fixed(fields(clock["pll1"], path + ".pll1", "m n p"), path + ".pll1", m=5, n=104, p=1)
    fixed(fields(clock["pll2"], path + ".pll2", "m n q"), path + ".pll2", m=5, n=96, q=4)
    source = choose(clock["uart_source"], path + ".uart_source", "PLL2_Q", "PCLK1")
    pll1, pll2 = clock["pll1"], clock["pll2"]
    ref1, ref2 = (clock["hse_hz"] // p["m"] for p in (pll1, pll2))
    vco1, vco2 = ref1 * pll1["n"], ref2 * pll2["n"]
    cpu = vco1 // pll1["p"]
    ahb = cpu // clock["ahb_div"]
    apb = ahb // clock["apb_div"]
    uart = apb if source == "PCLK1" else vco2 // pll2["q"]
    return dict(clock, pll1_in_hz=ref1, pll2_in_hz=ref2, pll1_vco_hz=vco1, pll2_vco_hz=vco2,
                cpu_hz=cpu, axi_hz=ahb, ahb_hz=ahb, apb_hz=apb, uart_hz=uart,
                flash_wrhighfreq=3, provenance="synthetic-nominal")


def serial(command, clock):
    path = "board.command"
    fields(command, path, "instance tx rx baud format oversampling prescaler max_error_ppm timeout_ms irq_priority")
    fixed(command, path, instance="USART3", format="8N1", oversampling=16, prescaler=1)
    baud = number(command["baud"], path + ".baud", 1, 0xffffffff)
    tolerance = number(command["max_error_ppm"], path + ".max_error_ppm", 0, 20000)
    timeout = number(command["timeout_ms"], path + ".timeout_ms", 1, 60000)
    number(command["irq_priority"], path + ".irq_priority", 0, 15)
    kernel = clock["uart_hz"]
    # Nearest integer BRR need not minimize baud error, which scales as 1/BRR.
    lower = min(65535, max(16, kernel // baud))
    upper = min(65535, lower + 1)
    brr = (upper if abs(kernel - upper * baud) * lower < abs(kernel - lower * baud) * upper
           else lower)
    # Compare exact fractions. The displayed ppm value is rounded up.
    delta, wanted = abs(kernel - baud * brr) * 1000000, baud * brr
    ppm = (delta + wanted - 1) // wanted
    actual = (kernel + brr // 2) // brr
    if delta > tolerance * wanted:
        candidates = sorted({(source + brr // 2) // brr for source in
                             (clock["apb_hz"], clock["pll2_vco_hz"] // clock["pll2"]["q"])})
        raise Invalid("BAUD", path + ".baud",
                      f"目标 {baud}，实际 {actual}，误差 {ppm} ppm，预算 {tolerance} ppm。"
                      f"核对时钟源 {clock['uart_source']} 与 BRR={brr}。", candidates=candidates)
    frame_ms = (532 * 10 * 1000 * brr + kernel - 1) // kernel
    if timeout <= frame_ms:
        raise Invalid("TIMEOUT", path + ".timeout_ms",
                      f"接收超时须覆盖 532 B 线长及 1 ms 节拍余量，最少 {frame_ms + 1} ms")
    return dict(command, kernel_hz=kernel, actual_baud=actual, brr=brr,
                error_ppm_ceil=ppm, max_frame_ms=frame_ms)


def pins(board):
    debug = fields(board["debug"], "board.debug", "swdio swclk reset")
    fixed(debug, "board.debug", swdio="PA13", swclk="PA14", reset="NRST")
    claims = {pin: "debug." + name for name, pin in debug.items()}
    claims.update(PH0="clock.HSE_IN", PH1="clock.HSE_OUT")
    reserved = board["reserved_pins"]
    if type(reserved) is not dict:
        raise Invalid("TYPE", "board.reserved_pins", "需要 引脚 → 占用者 映射")
    for pin, owner in sorted(reserved.items()):
        field = "board.reserved_pins." + pin
        identifier(owner, field)
        if pin in claims:
            raise Invalid("PIN_CONFLICT", field, f"{pin} 已占用", [claims[pin], owner])
        choose(pin, field, *PINS["tx"], *PINS["rx"])
        claims[pin] = owner
    locks = board["wiring"]
    if type(locks) is not dict:
        raise Invalid("TYPE", "board.wiring", "需要 tx/rx → 锁定引脚 映射")
    for name, pin in locks.items():
        choose(name, "board.wiring." + name, *PINS)
        choose(pin, "board.wiring." + name, *PINS[name])
    for name, options in PINS.items():
        owner = "command." + name
        path = "board." + owner
        signal = fields(board["command"][name], path, "pin af")
        pin = signal["pin"]
        if type(pin) is not str:
            raise Invalid("TYPE", path + ".pin", "需要引脚名或 auto")
        if name in locks and pin not in ("auto", locks[name]):
            raise Invalid("PIN_LOCKED", path + ".pin", f"布线已锁定 {locks[name]}，不能选择 {pin}",
                          ["wiring." + name, owner], [locks[name]])
        free = [p for p in options if p not in claims]
        if pin == "auto":
            if name not in locks and not free:
                raise Invalid("PIN_CONFLICT", path + ".pin", "没有空闲合法引脚",
                              [owner] + [claims[p] for p in options])
            pin = locks[name] if name in locks else free[0]
            signal["pin"] = pin
        if pin in claims:
            raise Invalid("PIN_CONFLICT", path + ".pin", f"{pin} 重复分配",
                          [claims[pin], owner], free if name not in locks else [])
        choose(pin, path + ".pin", *options, code="PIN")
        choose(signal["af"], path + ".af", 7, code="AF")
        claims[pin] = owner
    return claims


def layout(board, fw):
    mem = fields(board["memory"], "board.memory",
                 "partition flash_origin flash_bytes reserved_sectors")
    partition = choose(mem["partition"], "board.memory.partition", "00", "01", "10", "11")
    split = int(partition, 2) * 64 * KIB
    pools = {}
    for name, size, reserve, logical, physical in (
        ("axi", 320 * KIB - split, 64 * KIB, 0x01000000, 0x24000000),
        ("dtcm", 128 * KIB, 32 * KIB, 0x02000000, 0x20000000),
    ):
        key = name + "_pool_bytes"
        length = number(fw[key], "firmware." + key, 32, size - reserve)
        if length % 32:
            raise Invalid("ALIGN", "firmware." + key, "池长度须按 32 B 对齐")
        pools[name] = dict(base=logical, bytes=length, physical_base=physical,
                           region_bytes=size, reserved_bytes=size - length)
    stack = number(fw["stack_bytes"], "firmware.stack_bytes", 4096, 24 * KIB)
    if stack % 32:
        raise Invalid("ALIGN", "firmware.stack_bytes", "栈长度须按 32 B 对齐")
    memory = dict(partition=partition, pools=pools, itcm_bytes=64 * KIB + split, stack_bytes=stack,
                  dma_region={"base": 0x30004000, "bytes": 16 * KIB}, cache="off", heap_bytes=0)
    origin = choose(mem["flash_origin"], "board.memory.flash_origin", 0x08000000, code="BOOT")
    sector = 128 * KIB
    size = number(mem["flash_bytes"], "board.memory.flash_bytes", 1, 4 * sector)
    if size % sector:
        raise Invalid("FLASH", "board.memory.flash_bytes", "应用分区须按 128 KiB 扇区对齐")
    reserved = mem["reserved_sectors"]
    path = "board.memory.reserved_sectors"
    if type(reserved) is not list:
        raise Invalid("TYPE", path, "需要扇区号数组")
    for i, n in enumerate(reserved):
        number(n, f"{path}[{i}]", 0, 3)
        if n < size // sector or n in reserved[:i]:
            raise Invalid("FLASH", f"{path}[{i}]", f"扇区 {n} 已占用或重复保留")
    flash = dict(origin=origin, bytes=size, sector_bytes=sector, device_bytes=4 * sector,
                 reserved_sectors=reserved)
    return memory, flash


def dma(board, memory):
    streams = fields(board["dma"], "board.dma", "rx tx")
    assigned = {}
    keys = "controller stream request memory offset bytes irq_priority"
    for name in ("rx", "tx"):
        desc = streams[name]
        path = "board.dma." + name
        fields(desc, path, keys)
        choose(desc["controller"], path + ".controller", "DMA1")
        index = desc["stream"]
        if index != "auto":
            number(index, path + ".stream", 0, 7)
            if index in assigned:
                raise Invalid("STREAM_CONFLICT", path + ".stream", f"DMA1 Stream{index} 重复分配",
                              ["dma." + assigned[index], "dma." + name],
                              [i for i in range(8) if i not in assigned])
            assigned[index] = name
    result = {}
    region = memory["dma_region"]
    for name, req in (("rx", 45), ("tx", 46)):
        desc = streams[name]
        path = "board.dma." + name
        if desc["stream"] == "auto":
            desc["stream"] = next(i for i in range(8) if i not in assigned)
            assigned[desc["stream"]] = name
        index = desc["stream"]
        choose(desc["request"], path + ".request", "DMA_REQUEST_USART3_" + name.upper(), code="DMAMUX")
        if desc["memory"] != "SRAM2":
            raise Invalid("DMA_MEMORY", path + ".memory",
                          "DMA1 不可达 TCM。此模板仅分配 D2 SRAM2 [0x30004000,0x30008000)。",
                          candidates=["SRAM2"])
        offset = number(desc["offset"], path + ".offset", 0, region["bytes"])
        length = number(desc["bytes"], path + ".bytes", 532 if name == "rx" else 52, region["bytes"])
        if offset % 32 or length % 32 or length > region["bytes"] - offset:
            raise Invalid("DMA_BUFFER", path, "缓冲区须 32 B 对齐且完整落入 SRAM2")
        if name == "tx":
            rx = result["rx"]
            if offset < rx["offset"] + rx["bytes"] and rx["offset"] < offset + length:
                raise Invalid("DMA_OVERLAP", path, "收发缓冲区重叠", ["dma.rx", "dma.tx"])
        number(desc["irq_priority"], path + ".irq_priority", 0, 15)
        result[name] = dict(desc, request_id=req, irq=f"DMA1_Stream{index}_IRQn",
                            irq_number=DMA_IRQS[index], address=region["base"] + offset,
                            mode="circular" if name == "rx" else "normal",
                            direction="peripheral_to_memory" if name == "rx" else "memory_to_peripheral",
                            width_bytes=1, memory_increment=True, peripheral_increment=False, fifo=False)
    return result


def check(target_path):
    return resolve(inputs(target_path))


def resolve(resolved):
    board, fw, target = (resolved[key] for key in ("board", "firmware", "target"))
    clock = clocks(board["clock"])
    uart = serial(board["command"], clock)
    pin_map = pins(board)
    memory, flash = layout(board, fw)
    channels = dma(board, memory)
    irq = {d["irq"]: dict(number=d["irq_number"], priority=d["irq_priority"]) for d in channels.values()}
    irq["USART3_IRQn"] = dict(number=39, priority=uart["irq_priority"])
    irq["SysTick_IRQn"] = dict(number=-1, priority=15)
    resources = dict(schema_version=1, pins=pin_map,
                     gpio_clocks=sorted({"GPIO" + uart[d]["pin"][1] for d in ("tx", "rx")}),
                     clock=clock, uart=uart, dma=channels, irq=irq, memory=memory, flash=flash)
    capabilities = dict(schema_version=1, target_id=target["target_id"], node_id=target["node_id"],
                        board_id=board["board_id"], revision=board["revision"], isa=fw["isa"],
                        profile=fw["profile"], ops=OPS, max_batch=16, pools=memory["pools"],
                        status="planned", deployable=False, hardware_verified=False, synthetic=True,
                        driver="h723ze-registers-v1", data_port=False, mdma_channels=0,
                        references=["DS13313 Rev 5", "RM0468 Rev 3", "CMSIS Device H7 1.10.8", "HAL H7 1.11.7"],
                        unsupported=["HAL", "CubeMX", "deployment", "fabric", "events", "inference"],
                        simulation_inputs_missing=["cost", "fabric", "data", "control", "ddr", "scheduler", "host"])
    hardware = dict(schema_version="0.1", isa_version=fw["isa"], id=board["board_id"], node_count=1,
                    mcu=dict(device="STM32H723", clock_hz=clock["cpu_hz"], vos=clock["vos"],
                             boost=clock["boost"], tcm_axi_shared=memory["partition"],
                             axi_pool_bytes=fw["axi_pool_bytes"], dtcm_pool_bytes=fw["dtcm_pool_bytes"],
                             dma_alignment_bytes=32),
                    command=dict(baud=uart["actual_baud"], bits_per_byte=10, max_records=16, event_slots=8))
    return dict(schema_version=1, ok=True, resolved=resolved, resources=resources,
                capabilities=capabilities, hardware=hardware)
