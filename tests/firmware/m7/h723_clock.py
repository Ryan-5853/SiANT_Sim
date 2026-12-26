"""Decode synthetic H723ZE register snapshots. No device I/O or HAL globals.

Offsets and field positions follow STM32CubeH7 v1.13.1, stm32h723xx.h.
Scope: HSE, integer PLL1P, USART3 from PLL2Q or PCLK1, prescaler 1 and
16x sampling. Values are nominal frequencies, not physical measurements.
"""

RCC = 0x58024400
PWR = 0x58024800
UART = 0x40004800
REGISTERS = {
    "RCC_CR": RCC, "RCC_CFGR": RCC + 0x10,
    "RCC_D1CFGR": RCC + 0x18, "RCC_D2CFGR": RCC + 0x1c, "RCC_D3CFGR": RCC + 0x20,
    "RCC_PLLCKSELR": RCC + 0x28, "RCC_PLLCFGR": RCC + 0x2c,
    "RCC_PLL1DIVR": RCC + 0x30, "RCC_PLL1FRACR": RCC + 0x34,
    "RCC_PLL2DIVR": RCC + 0x38, "RCC_PLL2FRACR": RCC + 0x3c,
    "RCC_D2CCIP2R": RCC + 0x54, "RCC_APB1LENR": RCC + 0xe8,
    "PWR_CR3": PWR + 0x0c, "PWR_D3CR": PWR + 0x18, "PWR_CSR1": PWR + 4,
    "FLASH_ACR": 0x52002000, "FLASH_OPTSR2_CUR": 0x52002070,
    "USART3_CR1": UART, "USART3_CR2": UART + 4,
    "USART3_BRR": UART + 0x0c, "USART3_PRESC": UART + 0x2c,
    "SYST_CSR": 0xe000e010, "SYST_RVR": 0xe000e014,
}
CORE_DIVISORS = (1,) * 8 + (2, 4, 8, 16, 64, 128, 256, 512)
APB_DIVISORS = (1,) * 4 + (2, 4, 8, 16)


def require(valid, field):
    if not valid:
        raise ValueError("H723 clock mismatch or unsupported setting: " + field)


def snapshot(read32):
    """Read only the named 32-bit values from a model or a captured address map."""
    read = read32 if callable(read32) else read32.__getitem__
    return {key: read(address) for key, address in REGISTERS.items()}


def divide(value, divisor, field):
    require(divisor and not value % divisor, field)
    return value // divisor


def decode(registers, hse_hz=25000000):
    """Decode the selected paths without trusting any generated configuration."""
    r = registers
    for key in REGISTERS:
        require(key in r and type(r[key]) is int and 0 <= r[key] <= 0xffffffff, key)
    require(type(hse_hz) is int and 0 < hse_hz <= 0xffffffff, "hse_hz")
    select, pll = r["RCC_PLLCKSELR"], r["RCC_PLLCFGR"]
    require(select & 3 == 2, "RCC_PLLCKSELR.PLLSRC")
    require(r["RCC_CFGR"] >> 3 & 7 == 3, "RCC_CFGR.SWS")
    mux = r["RCC_D2CCIP2R"] & 7
    require(mux in (0, 1), "RCC_D2CCIP2R.USART28SEL")
    clocks = dict(hse_hz=hse_hz, uart_source="PLL2_Q" if mux else "PCLK1")

    def pll_path(number, output, m_shift, out_shift, frac_enable):
        word = r[f"RCC_PLL{number}DIVR"]
        if pll & (1 << frac_enable):
            require(not r[f"RCC_PLL{number}FRACR"] & 0xfff8, f"RCC_PLL{number}FRACR")
        m, n, d = select >> m_shift & 63, (word & 511) + 1, (word >> out_shift & 127) + 1
        ref = divide(hse_hz, m, f"RCC_PLLCKSELR.DIVM{number}")
        vco = ref * n
        clocks[f"pll{number}"] = {"m": m, "n": n, output: d}
        clocks[f"pll{number}_in_hz"] = ref
        clocks[f"pll{number}_vco_hz"] = vco
        return divide(vco, d, f"RCC_PLL{number}DIVR.{output.upper()}{number}")

    sysclk = pll_path(1, "p", 4, 9, 0)
    d1, d2, d3 = (r[f"RCC_D{i}CFGR"] for i in (1, 2, 3))
    cpu = divide(sysclk, CORE_DIVISORS[d1 >> 8 & 15], "RCC_D1CFGR.D1CPRE")
    ahb = divide(cpu, CORE_DIVISORS[d1 & 15], "RCC_D1CFGR.HPRE")
    clocks.update(sysclk_hz=sysclk, cpu_hz=cpu, axi_hz=ahb, ahb_hz=ahb)
    for bus, word in enumerate((d2 >> 4, d2 >> 8, d1 >> 4, d3 >> 4), 1):
        clocks[f"apb{bus}_hz"] = divide(ahb, APB_DIVISORS[word & 7], f"APB{bus}")
    kernel = pll_path(2, "q", 12, 16, 4) if mux else clocks["apb1_hz"]
    require(not r["USART3_CR1"] & (1 << 15), "USART3_CR1.OVER8")
    require(not r["USART3_PRESC"] & 15, "USART3_PRESC")
    brr = r["USART3_BRR"]
    require(16 <= brr <= 65535, "USART3_BRR")
    clocks.update(uart_hz=kernel, brr=brr, actual_baud=(kernel + brr // 2) // brr,
                  flash_latency=r["FLASH_ACR"] & 15, flash_wrhighfreq=r["FLASH_ACR"] >> 4 & 3,
                  partition=f'{r["FLASH_OPTSR2_CUR"] & 3:02b}',
                  boost=bool(r["FLASH_OPTSR2_CUR"] & 4), vos_bits=r["PWR_D3CR"] >> 14 & 3,
                  systick_cycles=(r["SYST_RVR"] & 0xffffff) + 1)
    return clocks


def verify(registers, *, uart_source="PLL2_Q", brr=40):
    """Verify the common active path. Extra unused PLL outputs may differ in HAL."""
    result = decode(registers)
    r = registers
    require(type(brr) is int and brr == result["brr"], "USART3_BRR")
    require(result["uart_source"] == uart_source, "RCC_D2CCIP2R.USART28SEL")
    require(r["PWR_CR3"] & 3 == 2, "PWR_CR3.LDOEN/BYPASS")
    require(r["PWR_CSR1"] & (1 << 13), "PWR_CSR1.ACTVOSRDY")
    require(not result["vos_bits"] and r["PWR_D3CR"] & (1 << 13), "PWR_D3CR.VOS/VOSRDY")
    require(not result["boost"], "FLASH_OPTSR2_CUR.CPUFREQ_BOOST")
    require(result["flash_latency"] == 3 and result["flash_wrhighfreq"] == 3, "FLASH_ACR")
    # HSE crystal on and ready, PLL1 running, PLL1P enabled, wide VCO with 4..8 MHz input.
    require(r["RCC_CR"] & 0x03070000 == 0x03030000, "RCC_CR.HSE/PLL1")
    require(r["RCC_CFGR"] & 7 == 3, "RCC_CFGR.SW")
    require(r["RCC_PLLCFGR"] & 0x1000e == 0x10008, "RCC_PLLCFGR.PLL1")
    require(result["pll1"] == {"m": 5, "n": 104, "p": 1}, "PLL1P")
    require(result["cpu_hz"] == 520000000 and result["ahb_hz"] == 260000000, "CPU/HCLK")
    for bus in range(1, 5):
        require(result[f"apb{bus}_hz"] == 130000000, f"APB{bus}")
    if uart_source == "PLL2_Q":
        require(r["RCC_CR"] & 0x0c000000 == 0x0c000000, "RCC_CR.PLL2")
        require(r["RCC_PLLCFGR"] & 0x1000e0 == 0x100080, "RCC_PLLCFGR.PLL2")
        require(result["pll2"] == {"m": 5, "n": 96, "q": 4}, "PLL2Q")
    require(r["RCC_APB1LENR"] & (1 << 18), "RCC_APB1LENR.USART3EN")
    require(r["USART3_CR1"] & 0x1000140d == 13 and not r["USART3_CR2"] & 0x3000, "USART3.8N1")
    require(r["SYST_CSR"] & 7 == 7 and result["systick_cycles"] == 520000, "SysTick")
    return result
