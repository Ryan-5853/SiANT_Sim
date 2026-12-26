# 固件线交接

## FW1 合成命令板

Linux 上直接执行以下命令。准备 Python 3.10+ 即可做配置检查。CLI 从调用目录解释命令行路径，JSON 中的引用相对目标文件。仅接受 UTF-8、唯一键和整数数值。样例文件同时给出 v1 输入的全部字段。合成板不代表用户布线或芯片选项，不能部署。

```sh
tools/firmware/siant-fw check --target configs/targets/node0.json --output out/check-node0
cmake -S tests/firmware -B build/fw-tests
ctest --test-dir build/fw-tests --output-on-failure
python3 tests/firmware/test_check.py -v
```

输出可省略。指定时只允许新目录或空目录，使用同一文件系统上的暂存目录，成功才发布。已有工程、源配置和符号链接目标保持原样。标准输出为 JSON，包含 `ok`、`schema_version` 和以下同名对象。校验失败退出 2，文件错误退出 5。标准错误中的 `error` 含 `code`、`field`、`message`、`owners` 和 `candidates`。参数语法错误由 argparse 报告。

| 文件 | 用途 |
|---|---|
| resolved.json | 目标、板型、固件。显式分配优先，只有写成 `"auto"` 的 TX/RX 引脚和 Stream 会选取第一个可用候选。板型的 `wiring` 可用 `{"tx":"PD8"}` 锁定走线，`reserved_pins` 可用 `{"PD8":"console.tx"}` 标记其他占用。 |
| resources.json | 引脚及 GPIO 时钟、计算出的各域名义时钟、BRR、误差上界、DMA/IRQ、分区与 Flash 预算。D2 SRAM2 的地址按字节偏移导出。 |
| capabilities.json | 单节点号、ISA、支持的命令子集、每池逻辑首地址、物理首地址、可规划长度及预留。检查时为 planned，硬件验证和部署资格始终为 false。 |
| hardware.json | 与 [开发手册 §3.2](../DEVELOPMENT.md) 重合的单节点字段。波特率取内核频率除以 BRR 后四舍五入值。槽数 8 是协议常数，此功能集不含事件指令。模拟侧须补齐成本，窗口、DDR、传输和调度均无实测值。实际目标号由能力清单给出。 |

示例为 [固件手册 §3.3](../FIRMWARE.md) 的一种完整假设。板型仅支持 STM32H723ZET6、LQFP144、3.3 V、LDO、25 MHz HSE 晶体和固定 VOS0 时钟树。PLL1 使用 25 ÷ 5 × 104 ÷ 1 = 520 MHz，AHB 260 MHz，APB 130 MHz。USART3 内核可用 PLL2Q 的 25 ÷ 5 × 96 ÷ 4 = 120 MHz 或 PCLK1。8N1、预分频 1、16 倍过采样、3 Mbaud 在前者 BRR=40 且分频误差为零。后者 BRR=43，误差约 7752 ppm。晶体容差及对端能力仍待实测。仅验证 DMA1 Stream0..7、RX 循环和 TX 普通模式、32 B 对齐的独占 SRAM2 缓冲区、缓存关闭、默认 Flash 入口和整扇区应用。禁止直接套用此时钟树或 Flash 布局到实际板卡。

规则依据为 [DS13313 Rev 5 表 7、8、12、39、41](https://www.st.com/resource/en/datasheet/dm00701028.pdf)、[RM0468 Rev 3](https://www.st.com/resource/en/reference_manual/dm00603761.pdf) 及[节点手册 §2、4](../STM32H723.md)。USART3 AF7 仅开放 PD8/PD9、PB10/PB11、PC10/PC11 所列各方向。请求 45/46 及 IRQ 11..17、47、39 对照 [ST DMA 头文件](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Inc/stm32h7xx_hal_dma.h) 和 [H723 器件头文件](https://github.com/STMicroelectronics/cmsis-device-h7/blob/master/Include/stm32h723xx.h)。参考版本为 [CMSIS Device H7 1.10.8](https://github.com/STMicroelectronics/cmsis-device-h7/blob/master/Include/stm32h7xx.h) 和 [HAL H7 1.11.7](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Src/stm32h7xx_hal.c)，仅核对常量，没有引入第三方源码。实际启用值在本仓库寄存器模板 v1 中固定，项目清单保留模板及解析器 SHA-256。未验证硅版本，需根据 [ES0491](https://www.st.com/resource/en/errata_sheet/es0491-stm32h72xx73xx-device-errata-stmicroelectronics.pdf) 和实际原理图复查。

Linux Python 3.10.12 的 11 项真实 CLI 用例通过，含文档冲突、自动分配、四种 TCM/AXI 分区、最大节点号、错误 JSON、路径及原文件保护。

## FW2 自包含寄存器模板

首版仅支持上述合成 command 组合。Linux 未发现匹配的 STM32CubeH7 包，使用本仓库的启动汇编、链接脚本和有限寄存器驱动。没有接入 HAL、CMSIS、CubeMX 或部署后端。主机和交叉编译项目使用同一份 [协议端点](../../firmware/runtime/command.c) 和 [串口分帧器](../../firmware/runtime/stream.c)。

```sh
tools/firmware/siant-fw generate --target configs/targets/node0.json --output out/gen0
tools/firmware/siant-fw build --target configs/targets/node0.json --output out/arm0
python3 out/arm0/project/verify.py out/arm0/artifacts
cmake -S tests/firmware -B build/fw-tests -DCMAKE_BUILD_TYPE=Release -DSIANT_FW_BUILD_TESTS=ON
cmake --build build/fw-tests -j2
ctest --test-dir build/fw-tests -V
```

生成不需要交叉工具链。省略 `--output` 时使用 `out/firmware/<board_id>/<target_id>/<摘要前 16 位>/<action>`。每次使用新目录，已有工程会拒绝覆盖并指出源文件差异。失败时不发布半成品，工具及构建失败退出 3，镜像校验失败退出 4，标准错误保留诊断。没有下载、探针或串口操作。清单的 `deployable` 和 `hardware_verified` 均为 false。

| 位置 | 核验方法 |
|---|---|
| project/ | 复制完整目录到新位置，按其 README 在空目录独立执行 CMake、Ninja 和 verify.py。manifest.json 列出输入和生成源码的 SHA-256，vectors.json 含选定端点号的 RESET、FILL、COPY 及应答。 |
| artifacts/ | siant-command.elf 含调试符号。verify.py 核对 ARM ELF32、硬浮点 ABI、PT_LOAD 装载和运行地址、179 个向量、栈顶、复位入口、诊断地址、Flash 扇区、各池、位图及 DMA 缓冲分配。逐段对照 MAP 和 HEX，按装载地址重建并逐字节比对 BIN。 |
| artifacts/build.json 与 build.log | 记录实际检测到的工具、镜像摘要、分区占用、基址和构建日志。工程内能力保留生成时的 planned，最外层 capabilities.json 只在镜像核验成功后标成 linked，并附本次产物校验值。 |
| build/fw-tests/siant-fw-endpoint | 离线宿主驱动。每个进程从 node 0 的 IDLE 开始，每行输入连续十六进制请求，逐行输出应答或 `-`。协议要求先 RESET 再执行普通批次。 |

**实现边界**。按 [ISA §2、3、6、7](../ISA.md) 逐字节处理 CRC、探测、换代、停等、最近请求重放、失败缓存和 HALT。单帧 1..16 条，仅支持 NOP、HALT、RESET、REPORT、COPY、FILL。每池一个独占分配范围，Host 负责对象级分配和权限。有效位图每字节一位，位于 AXI 预留尾区，整批预检根据前序写区推演，失败不写任何字节。运行时保留接收帧、重放副本、应答和每个接收字节的时间戳，末尾 32 KiB DTCM 包含系统数据与栈。外设异常记录诊断后停机，尚无在线恢复或实板自检。UART CRC 错误和截断在帧层重新同步，不能把 DMA 或 UART 硬故障当作可继续执行的帧错误。

**寄存器复核**。模板仅允许冷启动，禁止隐式更改选项。下表是静态依据，真实上电、波形、拷贝结果、堆栈峰值和时钟偏差均未测量。

| 部位 | 已核对的字段及约束 |
|---|---|
| 供电与 Flash | 上栈前选择内部 LDO 并等 ACTVOSRDY，失败时停在 supply_fault。H723 的 [PWR_D3CR.VOS](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Inc/stm32h7xx_hal_pwr.h) 使用 00 即 VOS0。按 [RM0468 §4.3.8 表 16](https://www.st.com/resource/en/reference_manual/dm00603761.pdf#page=161)，260 MHz AXI 需要 LATENCY=3 和 WRHIGHFREQ=11₂，合计四个 Flash 周期。早期候选按四个等待周期填写，已修正配置及回归断言。 |
| 内存和选项 | [H723 设备寄存器定义](https://github.com/STMicroelectronics/cmsis-device-h7/blob/master/Include/stm32h723xx.h) 中 FLASH 基址 0x52002000，OPTSR2_CUR 偏移 0x70，低两位为分区，位 2 为 Boost。读值不匹配不进入 AXI 初始化。DTCM、AXI、D2 SRAM2 先写完整 ECC 单元，ITCM 和数据从 Flash 拷贝。仅允许 MPU、I/D 缓存关闭。 |
| 时钟 | RCC 基址 0x58024400，CFGR、D1/2/3CFGR 偏移 0x10、0x18、0x1C、0x20，PLLCKSELR、PLLCFGR、PLL1/2DIVR 为 0x28、0x2C、0x30、0x38。D2CCIP2R 0x54 的 USART28SEL 取 1 对应 [PLL2Q](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Inc/stm32h7xx_hal_rcc_ex.h)，取 0 对应 PCLK1。AHB1/2/4ENR、APB1LENR 偏移为 0xD8、0xDC、0xE0、0xE8。SRAM2 使能为 AHB2ENR 位 30。 |
| 命令口 | USART3 基址 0x40004800，DMA1 与 DMAMUX1 基址分别为 0x40020000 和 0x40020800。RX 循环缓冲、TX 普通模式，DMA IRQ 处理完成和错误，TX 还需等 USART 的 TC。分帧限长 532 B，超时按候选帧头时间计算。 |

### Linux 验收记录

基于 `4ebc1a5` 的源码，Python 3.10.12、CMake 3.22.1、Ninja 1.10.1、宿主 GCC 11.4.0、GNU Arm Embedded GCC 10.3.1 和 binutils 2.38。复跑 Debug（默认不启交叉编译）和 Release（显式启用）后均无失败。宿主也单独使用 `-Wall -Wextra -Wpedantic -Werror -fsanitize=address,undefined` 编译运行 C 测试通过。

| 测试 | 结果 |
|---|---|
| Debug 的 firmware.check、firmware.runtime | CTest 2/2 通过。包括 11 项 CLI 用例和一套 C 运行时测试，覆盖固定字节、非法序列、池边界、原子预检、正确 COPY、重放、拆粘包、坏 CRC 后重同步、计时器回绕。 |
| Release 加 firmware.build | CTest 3/3 通过。交叉构建组 6 项，包含复制到干净位置删除原样例和输出后独立复建，BIN、HEX 一致；RX Stream0 改为 7 后日志和向量不再绑定旧处理器；另测 PB10、分区 11、节点 31、O2、调换收发缓冲位置，坏镜像、手改工程、缺工具和故意编译失败。 |
| node0 的一次 Release 构建 | BIN 4376 B，SHA-256 为 `8da024d5757da21f19bedff839ac7e8bdcd99d61ae0c1ac72e851e50362a5510`。基址 0x08000000、入口 0x080002CD、初始栈顶 0x20020000、诊断地址 0x20018020。ITCM 代码 16 B，数据 8 B，BSS 3376 B，位图 45056 B，接收环 2048 B，发送预留 64 B。镜像落在第 0 扇区，未执行任何擦写。 |

下一步只在离线工具替身中实施 FW3 预检、绑定、分区与异常验证。真实部署还需要用户指定板型、供电与接线、选项字节、身份、可写区域和独立授权。未验证 MCU 上电、SWD 读回、UART 通信、真实耗时或任何硬件效果。
