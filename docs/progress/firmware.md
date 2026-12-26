# 固件线交接

## FW1 合成命令板

Linux 上直接执行以下命令。准备 Python 3.10+ 即可做配置检查。CLI 从调用目录解释命令行路径，JSON 中的引用相对目标文件。仅接受 UTF-8、唯一键和整数数值。样例文件同时给出 v1 输入的全部字段。合成板不代表用户布线或芯片选项，不能部署。

```sh
tools/firmware/siant-fw check --target configs/targets/node0.json --output out/check-node0
cmake -S tests/firmware -B build/fw-tests
ctest --test-dir build/fw-tests --output-on-failure
python3 -m unittest discover -s tests/firmware -v
```

输出可省略。指定时只允许新目录或空目录，使用同一文件系统上的暂存目录，成功才发布。已有工程、源配置和符号链接目标保持原样。标准输出为 JSON，包含 `ok`、`schema_version` 和以下同名对象。校验失败退出 2，文件错误退出 5。标准错误中的 `error` 含 `code`、`field`、`message`、`owners` 和 `candidates`。参数语法错误由 argparse 报告。

| 文件 | 用途 |
|---|---|
| resolved.json | 目标、板型、固件。显式分配优先，只有写成 `"auto"` 的 TX/RX 引脚和 Stream 会选取第一个可用候选。板型的 `wiring` 可用 `{"tx":"PD8"}` 锁定走线，`reserved_pins` 可用 `{"PD8":"console.tx"}` 标记其他占用。 |
| resources.json | 引脚及 GPIO 时钟、计算出的各域名义时钟、BRR、误差上界、DMA/IRQ、分区与 Flash 预算。D2 SRAM2 的地址按字节偏移导出。 |
| capabilities.json | 单节点号、ISA、支持的命令子集、每池逻辑首地址、物理首地址、可规划长度及预留。检查时为 planned，硬件验证和部署资格始终为 false。 |
| hardware.json | 与 [开发手册 §3.2](../DEVELOPMENT.md) 重合的单节点字段。波特率取内核频率除以 BRR 后四舍五入值。槽数 8 是协议常数，此功能集不含事件指令。模拟侧须补齐成本，窗口、DDR、传输和调度均无实测值。实际目标号由能力清单给出。 |

示例为 [固件手册 §3.3](../FIRMWARE.md) 的一种完整假设。板型仅支持 STM32H723ZET6、LQFP144、3.3 V、LDO、25 MHz HSE 晶体和固定 VOS0 时钟树。PLL1 使用 25 ÷ 5 × 104 ÷ 1 = 520 MHz，AHB 260 MHz，APB 130 MHz。USART3 内核可用 PLL2Q 的 25 ÷ 5 × 96 ÷ 4 = 120 MHz 或 PCLK1。8N1、预分频 1、16 倍过采样、3 Mbaud 在前者 BRR=40 且分频误差为零。后者 BRR=43，误差约 7752 ppm。晶体容差及对端能力仍待实测。仅验证 DMA1 Stream0..7、RX 循环和 TX 普通模式、32 B 对齐的独占 SRAM2 缓冲区、缓存关闭、默认 Flash 入口和整扇区应用。禁止直接套用此时钟树或 Flash 布局到实际板卡。

规则依据为 [DS13313 Rev 5 表 7、复用表、表 12、39、41](https://www.st.com/resource/en/datasheet/dm00701028.pdf)、[RM0468 Rev 3](https://www.st.com/resource/en/reference_manual/dm00603761.pdf) 及[节点手册 §2、4](../STM32H723.md)。USART3 AF7 仅开放 PD8/PD9、PB10/PB11、PC10/PC11 所列各方向。请求 45/46 及 IRQ 11..17、47、39 对照 [ST DMA 头文件](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Inc/stm32h7xx_hal_dma.h) 和 [H723 器件头文件](https://github.com/STMicroelectronics/cmsis-device-h7/blob/master/Include/stm32h723xx.h)。这些数字固化为本仓库寄存器模板 v1，无外部代码依赖。未验证硅版本，需根据 [ES0491](https://www.st.com/resource/en/errata_sheet/es0491-stm32h72xx73xx-device-errata-stmicroelectronics.pdf) 和实际原理图复查。

Linux Python 3.10.12 的 11 项真实 CLI 用例通过，含文档冲突、自动分配、四种 TCM/AXI 分区、最大节点号、错误 JSON、路径及原文件保护。FW2 下一步是离线命令工程、可移植端点和交叉编译复建。当前无 CubeH7/HAL 包，尚未做设备访问、部署、功能验收或模拟耗时测量。
