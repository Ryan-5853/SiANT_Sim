# 固件线交接

## 当前可复现范围

Linux 已验证 H723 合成 command 板、独立交叉构建、离线演练、原生预览和 CubeMX 生成资源。独立计算端点在宿主 C、QEMU 与 Unicorn 的 Cortex-M7 模型中验证。下文给出[预览导出与独立复建](#预览导出与独立复建)、[命令工程复核](#命令工程的-m7-复核)、[名义时钟复核](#从启动寄存器独立复核名义时钟)、[内存占用](#原生镜像的内存占用和余量)、[逐指令检查](#逐指令执行记录与失败位置)和[接收环边界](#原生-uart-接收环与数据搬运并发)。历史提交的体积与摘要保留在对应验收记录中。未接板、未执行下载、未验证真实运行，不提供真实部署入口。

## FW1 合成命令板

Linux 上直接执行以下命令。准备 Python 3.10+ 即可做配置检查。CLI 从调用目录解释命令行路径，JSON 中的引用相对目标文件。仅接受 UTF-8、唯一键和整数数值。样例文件同时给出 v1 输入的全部字段。合成板不代表用户布线或芯片选项，不能部署。

```sh
tools/firmware/siant-fw check --target configs/targets/node0.json --output out/check-node0
cmake -S tests/firmware -B build/fw-tests
ctest --test-dir build/fw-tests -L fw-config --output-on-failure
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

FW1 首个里程碑 `ed2375f` 的 11 项 CLI 用例在 Linux Python 3.10.12 上通过，含文档冲突、自动分配、四种 TCM/AXI 分区、最大节点号、错误 JSON、路径及原文件保护。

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

### FW2 初版验收记录

基于 `4ebc1a5` 的源码，Python 3.10.12、CMake 3.22.1、Ninja 1.10.1、宿主 GCC 11.4.0、GNU Arm Embedded GCC 10.3.1 和 binutils 2.38。复跑 Debug（默认不启交叉编译）和 Release（显式启用）后均无失败。宿主也单独使用 `-Wall -Wextra -Wpedantic -Werror -fsanitize=address,undefined` 编译运行 C 测试通过。

| 测试 | 结果 |
|---|---|
| Debug 的 firmware.check、firmware.runtime | CTest 2/2 通过。包括 11 项 CLI 用例和一套 C 运行时测试，覆盖固定字节、非法序列、池边界、原子预检、正确 COPY、重放、拆粘包、坏 CRC 后重同步、计时器回绕。 |
| Release 加 firmware.build | CTest 3/3 通过。交叉构建组 6 项，包含复制到干净位置删除原样例和输出后独立复建，BIN、HEX 一致。RX Stream0 改为 7 后日志和向量不再绑定旧处理器。另测 PB10、分区 11、节点 31、O2、调换收发缓冲位置，坏镜像、手改工程、缺工具和故意编译失败。 |
| node0 的一次 Release 构建 | BIN 4376 B，SHA-256 为 `8da024d5757da21f19bedff839ac7e8bdcd99d61ae0c1ac72e851e50362a5510`。基址 0x08000000、入口 0x080002CD、初始栈顶 0x20020000、诊断地址 0x20018020。ITCM 代码 16 B，数据 8 B，BSS 3376 B，位图 45056 B，接收环 2048 B，发送预留 64 B。镜像落在第 0 扇区，未执行任何擦写。 |

## FW3 仅离线模拟

[模拟执行器](../../tools/firmware/mock_stage.py) 只接受已登记的五个演示目标。合成制品是内存中的不可执行文本描述，摘要包含目标、节点、样例配置和版本。它不能装载实际镜像，不读取探针、串口、外设或本机目标映射。管理服务通过固定入口逐阶段调用，负责资源仲裁、用户权限、任务持久化、取消、去重和断线恢复。执行器没有独立路由、锁、持久状态或对外网络监听。

### 最小离线预检

```sh
tools/firmware/siant-fw mock-stage <<'JSON'
{
  "schema_version": 1,
  "simulated": true,
  "phase": "preflight",
  "target": {
    "target_id": "sim-a",
    "node_id": 0,
    "part": "STM32H723ZET6",
    "board_revision": "A",
    "expected_uid": "DEMO-UID-A",
    "actual_uid": null,
    "generation": 0
  },
  "artifact": null,
  "previous": null,
  "fault": null
}
JSON
python3 tests/firmware/test_mock_stage.py -v
```

每次传一个不超过 65536 B 的 UTF-8 JSON 对象，不传路径或工具参数。结果里的 `simulated=true`、`hardware_verified=false` 和 `artifact.deployable=false` 始终保留。语法与请求结构错误退出 2，正常完成模拟调用退出 0。业务成败看 stdout 的 `ok`、`code` 和 `evidence`。具体调用样例见[测试](../../tests/firmware/test_mock_stage.py)。

预检通过后，管理服务须在同一独占会话内给出 `actual_uid` 和正整数 `generation`，保留预检产生的 `artifact`，并将上一成功结果的 `evidence` 原样放到 `previous`。每次比对演示身份、选路代次、前序证据和配置摘要。调用纯函数时仅在内存重建上一阶段的模拟状态，输入不具有真实身份认证或授权效力。服务重启不应拿这份证据自动恢复或重放未决写入。

| phase | 成功证据 | 失败例 |
|---|---|---|
| preflight | 只核对已登记目标、板型、模拟构建、摘要和整扇区覆盖，标记待绑定 | BUILD_FAILED、BAD_DIGEST、RESERVED_SECTOR、OUT_OF_RANGE |
| identity | 显式模拟探针唯一命中，核对 UID、料号、板卡修订、容量、TCM/AXI 分区和 Boost | PROBE_AMBIGUOUS、PROBE_MISSING、UID_MISMATCH、PART_MISMATCH |
| writing | 仅向隔离字节数组复制文本，记录模拟修改范围 | WRITE_FAILED、WRITE_TIMEOUT。结果不明时需要复核 |
| verify | 重新计算模拟读回摘要并比对 | VERIFY_FAILED |
| reset | 只确认模拟复位 | RESET_FAILED |
| startup | 独立记录模拟启动及观察到的构建 ID | STARTUP_TIMEOUT、BUILD_MISMATCH |
| self_test | 模拟 REPORT 容量、32 B FILL/COPY 读回、重复计数、坏 CRC 丢弃和下一帧 | REPORT_MISMATCH、SELF_TEST_FAILED、REPLAY_FAILED、CRC_FAILED |

模拟工具和 ELF 校验共用整扇区计算。静态测试覆盖 Flash 首尾、跨扇区、同扇区内不重叠但可能被擦除的受保护字节、错代、改配置、跳阶段及失败后继续请求。模拟功能检查只使用固定向量和内存替身。可移植 C 端点的实际逻辑另由 firmware.runtime 及主线互操作测试验证。

### FW3 离线回归记录

`c68191e` 以 Python 3.10.12 在 Linux 通过独立 Debug 3/3 和 Release 4/4 组 CTest，失败和跳过均为 0。Debug 默认不做交叉编译，Release 显式开启。共含 11 项配置、6 项交叉编译、8 项模拟阶段测试以及 C 运行时测试。模拟组覆盖全部 5 个演示目标和 22 种故障注入。加入新 CLI 和共享的分区保护逻辑后生成输入摘要改变，重建 node0 的 BIN 仍为 4376 B，SHA-256 为 `0dc25c8c503be010d8ad5a7dbe5be74fe999734f86557a671330e0b1fdd5d5b1`。

同一版本在根目录执行下列命令，17/17 CTest 通过，包含 integration.lab、integration.board 和 integration.isa。此处主动关闭 WebUI 组，浏览器和后台作业由网页线另验。

```sh
cmake -S . -B build/fw-integrated -G Ninja -DCMAKE_BUILD_TYPE=Release -DSIANT_FW_BUILD_TESTS=ON -DSIANT_TEST_FIRMWARE=ON -DSIANT_TEST_WEBUI=OFF
cmake --build build/fw-integrated -j2
ctest --test-dir build/fw-integrated --output-on-failure
```

## FW4 原生样例预览

`tools/firmware/siant-fw preview` 固定读取登记的 h723-lab 配置，仅处理一份最多 8192 B 的 stdin JSON。不接受外部路径、可执行命令或工具参数，不修改用户工程、不建立构建目录、不触发设备访问。预览不依赖 ARM 工具链。CubeMX、.ioc 导入、其他芯片及任意工程覆盖不在此接口的支持范围。

| 字段 | 可选值 |
|---|---|
| schema_version、sample | 必须分别为整数 1、字符串 h723-lab |
| settings | 必须为对象，可为空。未填写的设置保留样例值。下列七项以外的输入一律拒绝 |
| rx_stream、tx_stream | DMA1 Stream 0..7 整数，两个方向不能相同 |
| rx_pin、tx_pin | RX 可选 PD9、PB11、PC11，TX 可选 PD8、PB10、PC10 |
| uart_source | PLL2_Q 或 PCLK1 |
| baud | 115200、921600、1000000、3000000 |
| timeout_ms | 20、50、100。115200 baud 时整帧需要约 47 ms，20 ms 会被拒绝 |

预览和 `check` 复用同一解析器。成功时 stdout 在原有报告上增加 `settings`、`choices`、`changes`、`resource_changes`、`input_sha256`。差异记录分别给出字段名、前值和后值，资源新增或移除的一侧为 null。输入摘要应与同版本工具按导出配置构建的镜像标识完全相同。冲突时退出 2，stderr 返回原始错误码、字段、占用者、候选项及原因，例如将 rx_stream 设为默认 TX 已使用的 1 会报 STREAM_CONFLICT。

### 预览导出与独立复建

下面的示例只操作新目录，所有输出路径由本地命令固定。若已从原生面板导出了上述格式的 JSON，可以将预览命令替换为复制该文件到新目录的 panel.json。构建器只使用完整的三层已解析配置。复建时只需要复制得到的 project 目录和声明的工具，不再使用生成器、旧工程或旧的 CMake 缓存。

```sh
set -eu
mkdir -p out
run=$(mktemp -d out/fw-panel.XXXXXX)
tools/firmware/siant-fw preview > "$run/panel.json" <<'JSON'
{
  "schema_version": 1,
  "sample": "h723-lab",
  "settings": {
    "rx_stream": 7,
    "tx_stream": 4,
    "rx_pin": "PC11",
    "tx_pin": "PB10",
    "uart_source": "PCLK1",
    "baud": 115200,
    "timeout_ms": 50
  }
}
JSON

python3 - "$run" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
preview = json.loads((root / "panel.json").read_text(encoding="utf-8"))
if not preview["ok"] or preview["deployable"]:
    raise SystemExit("Expected a successful offline preview")
files = {"target": "targets/node0.json", "board": "boards/h723-lab.json",
         "firmware": "firmware/command.json"}
for name, relative in files.items():
    path = root / relative
    path.parent.mkdir()
    with path.open("x", encoding="utf-8") as stream:
        json.dump(preview["resolved"][name], stream, indent=2)
PY

tools/firmware/siant-fw build --target "$run/targets/node0.json" --output "$run/first" > "$run/build.json"
python3 - "$run" <<'PY'
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
preview, built = [json.loads((root / name).read_text(encoding="utf-8"))
                  for name in ("panel.json", "build.json")]
if preview["input_sha256"] != built["build"]["build_id"]:
    raise SystemExit("Preview and image IDs differ")
for key in ("hardware", "resources"):
    if preview[key] != built[key]:
        raise SystemExit(key + " differs")
print("Preview matched", built["build"]["build_id"])
PY

cp -R "$run/first/project" "$run/copy"
cmake -S "$run/copy" -B "$run/rebuilt" -G Ninja
cmake --build "$run/rebuilt" --verbose
python3 "$run/copy/verify.py" "$run/rebuilt" > "$run/verified.json"
cmp "$run/first/artifacts/siant-command.bin" "$run/rebuilt/siant-command.bin"
cmp "$run/first/artifacts/siant-command.hex" "$run/rebuilt/siant-command.hex"
sha256sum "$run/rebuilt/siant-command.bin"
printf 'Output directory %s\n' "$run"
```

### 早期命令节点验收

`9b9fe31` 位于集成基线 `fbfd32d` 之后，加入了命令节点能力拒绝测试。默认 node0 构建已重新生成。该版本 BIN 为 4464 B，SHA-256 为 `0b4ab99e679f4fe2d706b8d18bee76bbdb3028002676eaac3462876d98e730ab`，输入摘要为 `e204f12a77c79140fe782de84a31c1d759d566e972abcd3d462639f65879661f`。新版在提高时钟前回读各域分频和 USART 时钟选择，启用串口前检查 BRR。实际分频选择比较相邻候选产生的波特率相对误差。验收不将名义频率视为实物测量。

离线校验现将解析配置、硬件字段、资源表和能力清单共同绑定到镜像标识，核对启动复制边界、MAP 关键符号及中断入口，并明确拒绝声称可部署或已硬件验证的工程。摘要用于发现配置与镜像不一致，不提供签名或硬件信任证明。

命令端点对 26 种未支持编码进行了含三条记录的失败批次测试，包括事件、同步和异步 DMA、F32 与 I8 计算、Fabric 及未知指令。失败均返回 OPCODE 和正确索引，先前同批 FILL 不落地，两个池的内容与有效位图、指令执行次数、READY 状态均不变。按 ISA 规则消费合法序号并重放相同失败应答，后续合法 COPY 仍成功。UART 回归还覆盖单条请求所有 51 个拆分位置，在跨毫秒回绕时分别核对超时前和恰到截止时间的行为。

在已提交的 `15c2bef` 上逐段执行本页全部五组命令。Linux 固件 Debug 4/4、Release 5/5 和根目录 Release 25/25 组 CTest 全部通过，失败及跳过均为 0。根目录回归包括 10 项 P1、6 项 P2、5 组固件和 4 项集成，未启用 WebUI。固件组实际执行 13 项配置与文档检查、8 项交叉构建、8 项模拟阶段、5 项面板 Python 测试及一套 C 测试。面板遍历全部 56 种合法 Stream 对，C 测试单独以 ISA §7.2 的四条 MCU 记录验证拒绝首条 LOAD_ASYNC。默认 node0 的镜像、体积和摘要与上文 `9b9fe31` 一致。

本页修改后样例的输入摘要为 `1ed8ff0fbd133e5e0dd20e4e3ae0228e3c28067e4ca58c4bce7a19e4932754ae`。预览与构建的硬件参数和资源表一致。把源码复制到另一干净目录独立构建、执行核验器并逐字节比较后，BIN 和 HEX 均相同。此时 BIN 的 SHA-256 是 `27bd62957d8ed6dc2f0b23bb2a9117e2ab4414b37386c0e721a750998b7843c5`。

此前部署流程只提供工具替身，面板只接原生样例。真实目标适配需要指定板型、供电与接线、选项字节、身份、可写区域、路由协议和明确部署授权。未验证 MCU 上电、SWD 读回、UART 通信、外部交换端口或实际推理。
## FW4 只读导入与独立资源核验

`f4c4315` 加入 `import-ioc` 和 `preview-project`。读取文件或 stdin 文本时，仅将明确支持的设置交给原生解析器。示例 `configs/boards/h723-lab.ioc` 用来测试导入，有 36 个字段带行号映射、4 个未映射项。它没有经过 CubeMX 重生成。原始文件仍由用户管理，预览不会启动生成器、解析用户工程路径或回显未映射项的值。文件上限 128 KiB、4096 行，stdin JSON 上限 256 KiB。需要明确写出 H723ZETx、LQFP144、USART3 的两个信号引脚、波特率和两个 DMA1 Stream。已知的供电、时钟、串口格式、中断及 DMA 约束出现冲突时拒绝导入。报告内 `ioc.assumed` 列出未由原文直接给出的示例板字段，`ioc.unmapped` 列出未映射的键名和行号。检查这些差异后才适合将候选参数用于原生模板。

```sh
set -eu
run=$(mktemp -d)
fw=tools/firmware/siant-fw
"$fw" import-ioc --input configs/boards/h723-lab.ioc --output "$run/candidate" > "$run/report.json"
python3 - "$run/report.json" <<'PY' > "$run/selection.json"
import json, sys
r = json.load(open(sys.argv[1]))
print(json.dumps({k: r[k] for k in ("schema_version", "sample", "settings")}))
PY
"$fw" preview-project < "$run/selection.json" > "$run/project.zip"
python3 -m zipfile -e "$run/project.zip" "$run/export"
cmake -S "$run/export/project" -B "$run/rebuilt" -G Ninja
cmake --build "$run/rebuilt"
python3 "$run/export/project/verify.py" "$run/rebuilt" > "$run/verified.json"
printf 'Output directory %s\n' "$run"
```

同一预览请求重复生成的 ZIP 字节一致，只含 `project/` 下的原生源码和清单。测试会将解压后独立编译的 BIN 与 HEX 同候选板型直接构建的对应文件逐字节比较。示例导入和源码归档不会开放编译、外部工具或部署入口。原生输入摘要会随生成工具源码变动，早期摘要仅用于所列版本。

`verify-st` 以 [ST 官方 STM32CubeH7 v1.13.1](https://github.com/STMicroelectronics/STM32CubeH7/tree/v1.13.1) 及其固定的 CMSIS Device、HAL 子模块为依据，使用 [ST 公开引脚数据 DB.6.0.180](https://github.com/STMicroelectronics/STM32_open_pin_data/tree/STM32CubeMX-DB.6.0.180) 的芯片和复用 XML。这两份 XML 与 [DB.6.0.190](https://github.com/STMicroelectronics/STM32_open_pin_data/tree/STM32CubeMX-DB.6.0.190) 逐字节一致。导入字段参照 [ST 的 H723ZG 板配置示例](https://github.com/STMicroelectronics/STM32_open_pin_data/blob/master/boards/G75_Nucleo_NUCLEO-H723ZG_STM32H723ZGT_Board_AllConfig.ioc)，芯片与容量仍按 ZE 锁定。仅在本机已有这两套官方数据时启用下列测试，普通构建无需下载依赖。厂商目录应包含 `pin-data/mcu` 与 `STM32Cube_FW_H7_V1.13.1/Drivers`。后者取标签 `v1.13.1`，按该标签锁定版本初始化 `Drivers/CMSIS/Device/ST/STM32H7xx` 和 `Drivers/STM32H7xx_HAL_Driver` 子模块。工具先核对 XML 和 190 份头文件摘要，再将匹配的头文件复制到临时目录供 Arm 编译器检查。仓库不收录厂商包。

```sh
set -eu
fw=tools/firmware/siant-fw
"$fw" verify-st --vendor-root out/st --target configs/targets/node0.json
"$fw" verify-st --vendor-root out/st --input configs/boards/h723-lab.ioc
cmake -S tests/firmware -B build/fw-st -DSIANT_FW_ST_ROOT="$PWD/out/st" -DSIANT_FW_BUILD_TESTS=ON
cmake --build build/fw-st -j2
ctest --test-dir build/fw-st --output-on-failure -j3
```

ST 数据确认 STM32H723ZETx 的 LQFP144 封装和 512 KiB Flash。USART3 的 PD8/PD9、PB10/PB11、PC10/PC11 均为 AF7，实体脚位分别是 77/78、69/70、111/112。核验覆盖 SWD、HSE、NRST 和 DMA1 八个 Stream 的中断号、DMAMUX 映射，以及 RCC、PWR、USART、Flash 和 SRAM 地址等 68 项编译期检查。测试还会故意改变 IRQ、AF 和包文件，确认校验失败。这里只核实芯片资源及模板采用的常量，不能确定实际接线、晶振、硅版本或选项字节，`generator_verified`、`hardware_verified` 和 `deployable` 均保持 false。
## FW3 真实构建包的离线预检及演练

仅适用于由当前版本和当前 Arm 工具链生成的合成 `command` 包。输入目录包含 `project/`、`artifacts/` 及四份外层 JSON。预检以明确给出的目标重新解析板型，由本地受控模板生成参考工程，核对提交包全部工程文件、构建记录、工具版本、日志摘要，以及 ELF、MAP、HEX、BIN 之间的一致性。随后只编译参考工程并比较 BIN 和 HEX，验证擦除扇区覆盖范围。待检包内的 CMake、Python 和程序文件均不会执行。

```sh
set -eu
run=$(mktemp -d)
fw=tools/firmware/siant-fw
target=configs/targets/node0.json
"$fw" build --target "$target" --output "$run/package" > "$run/built.json"
"$fw" audit-build --target "$target" --input "$run/package" > "$run/audit.json"
"$fw" rehearse --target "$target" --input "$run/package" --output "$run/replay" > "$run/replay.json"
cmp "$run/replay.json" "$run/replay/evidence.json"
printf 'Output directory %s\n' "$run"
```

演练在预检后核对合成 UID、芯片和分区，在进程内字节数组模拟擦写并重读摘要。启动阶段只检查数组中的初始栈、复位入口和构建标识，`startup_observed=false`。自检使用宿主 `cc` 编译本地生成的 C 解释器，验证 IDLE/READY 探测、RESET、FILL、COPY、重传、坏 CRC 丢弃与下一帧恢复。它不执行 Arm 指令。选择其他节点后，测试帧和缓冲区容量由相应配置生成。所有阶段都不访问真实目标或调试工具。

`rehearse --fault` 接受 `UID_MISMATCH`、`RESERVED_SECTOR`、`VERIFY_FAILED`、`RESET_FAILED`、`STARTUP_TIMEOUT`、`BUILD_MISMATCH` 或 `SELF_TEST_FAILED`。故障止于对应阶段，保留已完成证据，演练失败时 stdout 返回 JSON 且进程退出码为 4。非法参数和包结构错误在进入演练前拒绝，错误写入 stderr。该入口仅供本机调用，WebUI 管理流程继续使用不含可执行镜像的 `mock-stage`，合成身份不构成实物绑定。

### 命令工程的 M7 复核

[review.py](../../tools/firmware/review.py) 对本机生成的原生 `command` 或 `build-selftest` 包执行独立重建、冷启动和命令计划检查。需要完整的仓库、GNU Arm 工具链、Linux x86-64、可创建隔离命名空间的 bwrap 和[固定版本的 Unicorn 包](#用真实-h723-bin-做-cpu-级离线回归)。检查不依赖 CubeMX。请从独立于待查包的受信检出运行，明确给出目标、板型和固件配置，保留原相对引用。只从包中读取固定清单，使用新建参考工程的 ELF 符号和 BIN，CPU 进程不能联网或打开真实设备。

```sh
set -eu
work=$(mktemp -d)
fw=tools/firmware/siant-fw
target=configs/targets/node0.json
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
"$fw" build --target "$target" --output "$work/bundle" > "$work/build.json"
python3 -B - "$work/bundle/project/vectors.json" > "$work/plan.jsonl" <<'PY'
import json
from pathlib import Path
import sys
for item in json.loads(Path(sys.argv[1]).read_bytes())["samples"]:
    print(json.dumps(dict(label=item["op"], command=item["request"], expected=item["response"])))
PY
review_cpu() {
    python3 -B tools/firmware/review.py --wheel "$wheel" --target "$target" "$@"
}
review_cpu --input "$work/bundle" --plan "$work/plan.jsonl" --output "$work/review" > "$work/summary.json"
cmp "$work/summary.json" "$work/review/review.json"
review_cpu --input "$work/bundle" --plan "$work/plan.jsonl" --record "$work/review/evidence.json"
"$fw" build-selftest --target "$target" --output "$work/loop" > "$work/build-loop.json"
review_cpu --selftest --input "$work/loop" --output "$work/loop-review"
printf 'Output directory %s\n' "$work"
```

每次复核都运行 10 步内置验收。冷态 REPORT 后发送 RESET、FILL、COPY，原帧重发，破坏 CRC，再发合法原帧。最后用 REPORT 看状态，在下一运行代 RESET 后重查 READY、序号 1、计数清零、有效位图清空。RESET 使旧字节失效，内存里的数据本身可以保留。每步按独立的 Python 参考检查响应、执行数、链路错误数、两池首 32 B 和全池 SHA-256。CPU 模型直接观察 AXI 和 DTCM，覆盖写入、拷贝与重发后的实际值。模拟的外设就绪、收发环和中断无法证明电气、时序或硅片行为。

可选 `--plan` 将在第二个独立冷启动实例中执行。文件是 UTF-8 JSONL，每行恰有 `label`、`command`、`expected` 三个字符串。标签限 1 至 96 个可打印字符。命令和预期成功应答均为连续小写十六进制整帧。64 KiB 文件以内，1 至 64 行，每行至多 2048 B。只接受指定节点的 ISA 0.1 命令子集。允许从零代 REPORT 开始，须进入一个非零新代且留出下一代。检查连续序号、单帧 1 至 16 条指令、保留位、HALT 位置、初始化和重叠、逻辑地址及池上界。同一已接纳请求最多原样重发两次。FILL 计写入长度，COPY 计读写之和，合计至多 2 MiB。显式拒绝其他节点、Fabric 控制口、DDR 读写、带格式的算术和数据指令，开机 RAM 自检不会扩充命令接口。

`review.json` 与标准输出相同。`firmware_revision` 取本次 FW1 完整标准输出的 SHA-256，`plan_digest` 取计划原始字节的 SHA-256，无计划时取固定验收的标签、请求和应答的规范 JSON 摘要。`requirements` 按场景给出输入帧数、指令、峰值批长、逻辑池所需长度及本地读写量。`evidence.json` 保留独立冷启动诊断、运行的构建标识、工具和各产物摘要以及逐步观测。该文件的 SHA-256 即 `evidence_sha256`。`--record` 只接收本工具的记录，重新编译、运行并逐字段比较，附加字段或布尔值冒充整数也会拒绝。重放一致只能说明同一输入得到了相同观测。

`hardware_verified`、`deployable`、`host_release_allowed` 始终为假。`external_missing` 列出 CPU 模型无法证明的外部条件。真实目标需另有独立的身份绑定、路由独占与代次、Flash 读回、复位、启动与实机命令自检、路由释放和有时限的 Host 接纳证据。访问路由时遵循[调试路由约定](../DEBUG_ROUTER.md)。本工具不向管理服务提交申请，不产生可用凭证，不接受外部记录提升权限。

`firmware.command_plan` 无需 Arm 工具链。配置 `SIANT_FW_UNICORN_WHEEL` 后的 `firmware.review` 还覆盖冷启动和真实 Arm 指令执行、两池末端的 16 条指令同批读写及重复请求、2 MiB 读写上界、节点 31 的 RX2 与两个 32 B 最小池，以及篡改记录和工程脚本。

### 构建身份和镜像摘要

从 `d82df08` 开始，`siant-fw` 增加 `doctor` 的参数校验和转发，实际环境检查由主线 `tools/boards/doctor.py` 提供。入口文件在工程源码摘要内，即使指令实现不变，重新生成也会嵌入新的标识。旧工程可按原来源独立复建。下表为 Linux Arm GCC 10.3.1、原始 `node0` 配置和 `-Os` 下实测的 BIN 大小及 SHA-256，其他配置请用自身 `artifacts/build.json`。

| 来源 | 命令镜像，4736 B | 开机自检，18216 B |
| --- | --- | --- |
| `72dbacb` | `0fbdcfc52edb42b8ab2543dedbd1ed0630d64c2956c5da6371049e693e6c60ab` | `bcaeb7878923a1deb8da5ee6aed8f799431bd67dbd1a135cd5c29a74a7ff6568` |
| `d82df08` | `1c2a6925318d2cc9b609f61a1118c60f88d58a5fa45ceeab31e794713c0212c9` | `c3653a5a6fed2183cd77d033cad566d9f8f0183206cfeaeed6591515bf65e296` |

## FW4 Linux CubeMX 实际生成结果

`verify-cubemx` 是只读验收入口。输入为运行目录，需包含 `SiANT_H723ZE.ioc`、`defaults.ioc`、`mx.log`、`pinout.csv` 和 `SiANT_H723ZE/` 生成项目。将下面的 `MX_DB`、`MX_RUN` 和 `ST_ROOT` 分别设为 Linux CubeMX 6.18.1 安装树的 `db/`、运行目录以及前述 H7 与公开引脚库所在目录。

```sh
set -eu
tools/firmware/siant-fw verify-cubemx --input "$MX_RUN" --vendor-root "$ST_ROOT" --cube-db "$MX_DB"
cmake -S tests/firmware -B build/fw-cubemx -DSIANT_FW_BUILD_TESTS=ON \
  -DSIANT_FW_ST_ROOT="$ST_ROOT" -DSIANT_FW_CUBE_DB="$MX_DB" -DSIANT_FW_CUBE_RUN="$MX_RUN"
cmake --build build/fw-cubemx -j2
ctest --test-dir build/fw-cubemx --output-on-failure -j4
```

真实生成日志、种子文件、展开配置和项目文件均在 Linux 本地，不打包进仓库。工具读取原始配置的 `RCC.PLLSource` 和工程的 `RCC.PLLSourceVirtual`，核实生成代码实际选择 HSE。`saveext` 另写出的 `RCC.PLLSource.Ext` 仅表示默认项。校验包含三份 .ioc 的有效配置、CMake 器件、引脚 CSV 的 144 个脚位、链接器物理区域、启动向量、唯一 USER CODE 2 挂接点、HAL 初始化顺序、USART3、DMA 与中断绑定。两份内置 DB.6.0.181 XML 分别锁定摘要后，按候选引脚核对 ST 公开 XML，另用固定 H7 包编译检查常量。未运行生成项目中的脚本。该静态检查只覆盖约定的生成形态，不能替代全程序语义验证。

Linux 已验证三个独立运行目录。每组均通过 88 项 HAL 文本核对及 68 项 Arm 编译检查。`pll1` 报告 4 项已知差异，分别为 GPIO 上拉、速度、DMA 仲裁优先级及未启用的 PLL1 Q 分频。`matched` 与 `rx2` 都在这四项与模板一致，后者只把接收改至 Stream2，发射仍为 Stream1。各日志记有 6 条断网目录检索错误与 71 条警告。工具只对这一特定 ST 目录连接错误例外计数，拒绝其他错误、迁移提示和不完整结束。三个目录也分别通过了源码及导入字段损坏、CSV、日志异常测试。核验成功的 `generator_verified=true` 仅表示该次 Linux 生成的资源通过检查。SiANT 命令固件仍由原生工程独立构建，`native_runtime_linked=false`、`hardware_verified=false`、`deployable=false`。网页或单个文件的 `import-ioc` 始终不提供生成器验证结论。`preview-project` 可额外接收最后复核的 `expected_input_sha256`，不符即报 STALE_PREVIEW 并停止导出。

## FW5 可移植数据及计算运行时

`70284cf` 增加 `fw_compute_request`。入口与 command 共用字节解析、CRC、运行代、序号及最近一帧重放，但各自使用独立的指令能力。命令镜像仍然只接受 NOP、HALT、RESET、REPORT、COPY 和 FILL。数据端点还支持同步与异步 LOAD/STORE、WAIT、SIGNAL 及 ISA §4 的全部 15 个计算 op。C 运行时不接收 DDR 地址，不引用外部权重，数据只通过 `fw_port` 操作完整窗口票据。没有配置端口时拒绝窗口传输。

整批预检先模拟有效区、窗口使用、缓存行和八个事件槽，不改写本地池。仅允许一笔在途 DMA，WAIT 前即使通道空闲仍保留事件锁。专用于测试的 Fabric 有 1 MiB DDR 和两个 64 KiB 窗口。只有 FLUSH 才能提交写回，端点换代后测试 DDR 需要重新初始化。数值按小端字节解码，关闭融合乘加和 fast-math，逐项检查 I8 禁用值、I32 溢出、量化尺度、I4 行尾、活动注意力查询和失效输出。活动查询表上限是 16 项，满时拒绝新的 FIRST。内核不分配张量临时区，SOFTMAX 使用输出存储中间值，ATT_STEP 原地更新显式状态。

```sh
set -eu
cmake -S tests/firmware -B build/fw-compute -DCMAKE_BUILD_TYPE=Release -DSIANT_FW_BUILD_TESTS=ON
cmake --build build/fw-compute -j4
ctest --test-dir build/fw-compute -R '^firmware\.compute' --output-on-failure
python3 tests/firmware/test_compute.py build/fw-compute/siant-fw-compute -v
```

宿主驱动 `siant-fw-compute` 接收一行一个十六进制请求，端点 0 为计算节点，128 为模拟控制队列。辅助命令 `W 字节偏移 hex` 写入测试 DDR，`R 字节偏移 长度` 和 `L 逻辑地址 长度` 观察可见的 DDR 或本地数据。数值参数采用十进制。测试专用 `FAULT` 注入下一次 DMA 故障，`STATS` 返回 DDR 读、DDR 写、DMA 读、DMA 写的累计字节。ISA §7.2 结果为 `0000104100002041`，重复帧后统计仍为 `36 8 36 8`。这些入口没有真实设备访问能力。

### Arm 交叉编译与回放

`d68b7d0` 在 Ubuntu 22.04 amd64 的 Arm GCC 10.3.1 上交叉编译四个 C 文件和数学依赖。无启动向量的链接检查得到 10996 B 代码、1080 B 已初始化数据，不含调用者须提供的池、位图、节点结构、传输适配器或驱动缓冲区。最大单函数静态栈帧为 976 B，不代表调用链峰值。该提交的纯 command 镜像仍为 4688 B，`70284cf` 构建 SHA-256 为 `4fbc7e3af4304f20028498c29027381c728a576f6368e2fe9fd6a494c88715d9`。对 10 项端点测试另外启用了 AddressSanitizer 和 UndefinedBehaviorSanitizer，全部通过。

模拟器使用 [QEMU MPS2 AN500 的 Cortex-M7 模型](https://www.qemu.org/docs/master/system/arm/mps2.html)，核对运行时读出的 CPU 型号，并通过受限的 [semihosting](https://www.qemu.org/docs/master/about/emulation.html#semihosting) 输出自检状态。QEMU 仅运行由当前测试编译的 ELF，使用 bubblewrap 断网、只读加载软件和该 ELF，关闭串口、监视器和用户配置。MPS2 的 4 MiB SRAM 容纳了额外的模拟 DDR 与窗口。这里没有复现 H723 的片上总线、外设或实测性能。

测试平台采用 Ubuntu Jammy amd64 的 qemu-system-arm 6.2+dfsg-2ubuntu6.32。六份 .deb 在 `tests/firmware/m7/jammy.sha256` 中列出 Ubuntu 归档相对路径及 APT 索引摘要。将已有 .deb 置于 `out/qemu/ubuntu-pkgs`，下列命令仅在全新目录解包核对过的文件，不安装系统包。工具链和 QEMU 均不会由默认 CTest 下载。若已准备 `out/qemu/root`，直接从 cmake 命令开始。可选的 `TAPES` 目录由主线 Tiny 比对生成，包含六个 `tiny-{dense,zero}-{f32,w4a8,w8a8}.jsonl`。

```sh
set -eu
python3 tests/firmware/m7/unpack_qemu.py out/qemu/ubuntu-pkgs out/qemu/root
cmake -S tests/firmware -B build/fw-m7 -DCMAKE_BUILD_TYPE=Release -DSIANT_FW_BUILD_TESTS=ON \
  -DSIANT_FW_QEMU_ROOT="$PWD/out/qemu/root" -DSIANT_FW_TINY_TAPES="${TAPES:-}"
cmake --build build/fw-m7 -j4
ctest --test-dir build/fw-m7 -L fw-qemu -V
```

`e699f1b` 的 QEMU 自报 CPUID `411fc272`。基础用例 235 步通过。合入六份 Tiny 记录后共 15495 步，含 6 次独立夹具初始化、14157 个实际批帧、12 个 RESET、386 次重发、186 次 DDR 输入和 513 次逐层读回。12096 个 F32 的原始位模式及全部应答与宿主 C 逐字节相同。只有 zero 的三份参考 JSON 各有 24 个正负零符号位差异，宿主比对仅容许这种等值表示差别，送到 Arm 的预期值保留宿主真实字节。这批夹具数据 SHA-256 为 `72481ca29add7f95f0bbfb78f96996dc1e57fc2474f27e0bdd1d160d3d9c791f`。另在主线正式 `boards/rx0`、`boards/rx2` 上复核了各 88 项 HAL、68 项 Arm 检查，两个目录各记录 6 条断网目录错误和 73 条警告，无上述四项模板差异。

### 分段端口和命令流

`e7a7a91` 的 `firmware/runtime/port_hal.h` 定义了独立的 C 平台接口。调用方先检查 `fw_hal_init` 返回 `FW_HAL_BOUND`。节点号、32 B 对齐的 AXI 和 DTCM 池、位图容量和互斥范围、窗口数及长度、单段上限、两个独立超时、缓存策略、时钟与驱动回调均需明确提供。校验失败时不清空位图。有效配置也只能绑定到新实例或已经停稳的实例。端点和缓冲区不能在运行中移动。接收端按字节时间调用 `fw_stream_push`，每次接收后及静默期间调用 `fw_hal_take` 到返回零。输入缓冲与计算入口采用单执行上下文。

窗口预检只读，实际占用时再核验票据。启动第一段后允许执行无关计算，需要等待或通道复用时排空，并顺序完成后续段。对外仍以完整窗口为单位。分段传输只使用有效字节，缓存维护向上取整到 32 B。写回缓存的 LOAD 先清理并失效，DMA 和外设都停稳后再失效。STORE 先清理源区。非缓存区也执行交接屏障。平台须保证屏障和缓存操作真正完成，`drain` 即使在超时或取消时也必须保证停稳后才返回。不能证明停稳时须保持平台隔离。超时从取得窗口前计起，按无符号毫秒差处理单次回绕，各段共用总预算。短传输、提交失败和超时均隔离已取得的票据，LOAD 失效。成功时只在最后一段及缓存交接都完成后提交。交换控制器仍需独立 FLUSH 才可发布 DDR 结果。

宿主 `firmware.compute_hal` 和 QEMU 复用同一套绑定拒绝、非缓存与写回缓存、4097 B 尾段保护、64 KiB 分 16 段、换向、超时与计数回绕、短传输和撤销测试。模拟传输段上限 4096 B、帧超时 10 ms 和 DMA 总预算 20 ms 仅用于测试。M7 回放走 MCU 逐字节入口，宿主使用完整帧入口，控制队列使用测试 Fabric。上述六条 Tiny 重放的 15495 步在新入口再次通过，夹具摘要不变。Arm GCC 10.3.1 六文件链接检查记录代码 12576 B、已初始化数据 1080 B、最大单函数静态栈帧 976 B。无 H723 启动向量，无 OctoSPI/MDMA 引脚、物理指令或设备时序。真实交换驱动与对端未提供，`data` 和 `inference` 目标仍由 NO_FABRIC 拒绝。

共用串口解析器后，`node0` 的 command 构建标识变为 `1281dc7597c17783218cf1d916f4554f365b804bd9c20e3bba94cf58f549025c`。BIN 为 4736 B，SHA-256 为 `ca004a2f8cdd8d499c4241f5bb1868b4de58fe87d08d836b1bf20801773452ec`，`rehearse` 通过。命令入口仍只接受六种操作。这里的成功均为离线结果。

### 独立计算静态库及 H723 内存预算

在仓库根运行下列命令，生成目录和安装前缀使用新路径。所有依赖均来自本地 Arm GCC、CMake 和 Ninja。安装只写指定前缀。

```sh
set -eu
cmake -G Ninja -S firmware/runtime -B build/fw-lib \
  -DCMAKE_TOOLCHAIN_FILE="$PWD/firmware/h723/arm-none-eabi.cmake"
cmake --build build/fw-lib -j4
cmake --install build/fw-lib --prefix "$PWD/build/fw-lib/export"
sha256sum build/fw-lib/export/lib/libsiant-compute.a
python3 tests/firmware/test_budget.py -v
```

安装包含 `lib/libsiant-compute.a`、四个公开 C 头、可迁移的 CMake 包和 `share/siant/compute.json`。消费者可在同一 Arm 工具链中使用 `find_package(SiANTCompute CONFIG REQUIRED)`，链接 `SiANT::compute` 并包含 `port_hal.h`。清单给出编译器、目标选项、13 个源码与构建输入摘要、归档摘要和 27 个指令名。独立库不含启动代码、设备驱动、窗口缓存或 DDR。配置中必须由平台提供的内存边界、时间基准、命令通道、缓存与屏障、票据、交换及完成机制均列在清单中。ARM 实际链接和 QEMU 六条重放已使用安装后的同一归档。Ubuntu 22.04 的 Arm GCC 10.3.1 在上述选项下得到 SHA-256 `477cba2f727c6d53110d0abaaea6f59718aaba1bd8b4acfd7456d87385328281`。

`firmware.compute_budget` 将安装前缀搬到新目录并移走原构建目录，然后由独立工程通过公开头和 CMake 包链接。对四种合成分区，保留原生 command 工程的各内存区及断言，仅将启动入口改为库符号、向量表改成等大 NOLOAD 占位。通过 ELF 校验池、位图、诊断、串口缓冲及栈，并确认没有复位处理程序。额外缩小 SYSTEM 到 32 B 时要求链接器实际报溢出。

| 共享分区 | AXI 数据池 B | 两池位图 B | AXI 保留区剩余 B |
| --- | ---: | ---: | ---: |
| 00 | 262144 | 45056 | 20480 |
| 01 | 196608 | 36864 | 28672 |
| 10 | 131072 | 28672 | 36864 |
| 11 | 65536 | 20480 | 45056 |

每组另含 98304 B 的 DTCM 池、16384 B 栈和 D2 串口收发缓冲共 2112 B。计入运行时、应答、诊断与初始化数据后，DTCM 的 SYSTEM 剩余 11464 B。这些链接预算还需扣除实际启动、时钟、外设和交换协议驱动的占用，不能据此推断实板栈高水位或实际选项字节。

### H723 数据口候选核验

已有 `verify-st` 和 `verify-cubemx` 命令另输出 `data_candidates`、`arm.data`。数据来自固定版本 ST 的封装 XML、GPIO 复用库和 190 份已锁定头文件。可对照 [DS13313 引脚表](https://www.st.com/resource/en/datasheet/dm00701028.pdf)、[STM32CubeH7 v1.13.1](https://github.com/STMicroelectronics/STM32CubeH7/tree/v1.13.1) 与 [AN4839 缓存维护说明](https://www.st.com/resource/en/application_note/an4839-level-1-cache-on-stm32f7-series-and-stm32h7-series-stmicroelectronics.pdf)。

LQFP144 共列出 61 个 OCTOSPIM 引脚与信号组合，带封装脚位、复用号与当前已知占用者。示例通过匹配分配互不重叠的 CLK、NCS、IO0..7，并单列带 DQS 的组合。P1 的 PB10、PC10 和 PC11 有 USART3 冲突可能，PC2_C 和 PC3_C 的模拟开关尚未验证，因此不计入示例分配。示例只核对芯片候选与当前已解析占用。板级走线、未映射的输入字段、电压负载、端口管理器路由、DQS 与差分时钟需要额外资料。未选择控制器、端口、MDMA 通道、内核时钟、时序或外部协议，不能将候选清单作为数据口启用证明。

Linux 两个正式生成目录都交叉比对了公开数据库与 CubeMX 6.18.1 内置库的 61 项候选。在原命令端 68 项 Arm 常量断言之外，新增单列的 52 项数据端常量检查、5 个 HAL 回调签名和 CMSIS 缓存适配器的对象编译。USART3 的接收与发送对应 DMAMUX1 请求 45、46，接收通道 0 或 2、发送通道 1。MDMA 的 16 个通道使用独立请求，OCTOSPI1 的 FIFO 阈值和传输完成请求分别为 22、23，OCTOSPI2 分别为 32、33。交换两类请求会使测试编译失败。适配器仅编译，不运行、不链接到命令镜像。

### CubeMX 的 HAL 时基

`verify-cubemx` 单列 `hal_timebase`。既有 `generator_verified` 只涵盖资源核对。时基检查另查生成工程 .ioc 的中断与代码生成标志、TICK_INT_PRIORITY、目标源文件、向量第 15 项、头文件声明、唯一明确的处理函数及一次 HAL_IncTick 调用。缺项写入 `missing` 并标为 `incomplete`。纯资源比对仍可继续。通过这些限定源码检查时标为 `source_checked`。源码结论不证明 ELF 已把 SysTick 绑定到强符号，也不证明计时实际工作，`elf_binding_verified`、`hardware_verified` 和 `deployable` 均为 false。

首次生成的 rx0、rx2 以及 matched 虽然写有优先级 15，但缺少代码生成标志、声明、定义和计时递增，均被标为时基不完整。启用 SysTick 的 tick01 修订样本通过八项源码检查。测试还覆盖了弱定义、静态定义、注释、条件编译、重复函数、重复递增和向量替换。

### H723 命令镜像的独立开机自检版

默认 `build` 生成 `siant-command`，新入口 `build-selftest` 在独立新目录生成 `siant-selftest`。两者均为合成 command 目标。自检版具备启动向量及冷启动源码，但没有实物验收或部署资格。命令服务均只支持原六个 op。

```sh
set -eu
work=$(mktemp -d)
tools/firmware/siant-fw build-selftest --target configs/targets/node0.json --output "$work/package" > "$work/report.json"
cp -R "$work/package/project" "$work/source"
cmake -G Ninja -S "$work/source" -B "$work/rebuilt"
cmake --build "$work/rebuilt" -j4
python3 "$work/source/verify.py" "$work/rebuilt"
cmp "$work/rebuilt/siant-selftest.bin" "$work/package/artifacts/siant-selftest.bin"
cmp "$work/rebuilt/siant-selftest.hex" "$work/package/artifacts/siant-selftest.hex"
```

自检版在串口初始化前以板内 CPU 访问两个 32 B RAM 窗口，按 7 B 分段，复用计算引擎、整帧接收与票据代码。在 3 个 AXI 缓存行内执行 ISA §7.2 的矩阵和输入，使用紧凑偏移 0、32、64。验证异步读与 WAIT、GEMV、重复请求、异步写、回读、尾段保留以及复制到 DTCM。通过后清空工作区、有效位图和所用缓存行，再初始化独立的 IDLE 命令端点。没有外部 DDR、FPGA 协议、OctoSPI 或物理 MDMA 传输。

`boot_selftest.status=linked_only` 只表示自检代码已链接。运行结果预期由 `siant_diagnostic.self_test` 的低两位给出，位 0 对应初始化数据和 CRC，位 1 对应完整 RAM 回环。失败时进入故障处理并将 `0x20000 | error` 写入 fault，具体错误见 `firmware/selftest/ram_loop.h`。诊断结构偏移 96 起有八个小端 u32，依次为错误号、接收和发送字节、段数、提交数、重放数和两个结果位模式。正常预期为 `0, 36, 8, 8, 3, 1, 0x41100000, 0x41200000`。宿主测试遍历了 32 个节点号和容量、重叠反例。QEMU 在 MPS2 上执行了同一自检核心，读回 9 和 10，并通过后续全部 Tiny 重放。固件模拟部署入口只接受默认命令镜像，拒绝自检包混用。

Linux Arm GCC 10.3.1 实测独立复建后的自检 BIN 与 HEX 各自逐字节一致。Intel HEX 导出显式填充向量表与后续 8 B 对齐代码之间的零字节，保留与 ELF 加载段的严格一致性检查。入口增加 `doctor` 前的 `node0` 自检 BIN 为 18216 B，SHA-256 为 `bcaeb7878923a1deb8da5ee6aed8f799431bd67dbd1a135cd5c29a74a7ff6568`。默认命令 BIN 为 4736 B，SHA-256 为 `0fbdcfc52edb42b8ab2543dedbd1ed0630d64c2956c5da6371049e693e6c60ab`，构建标识为 `1f64c25a2efd9812c6a267ff68053bbc124e8066c945a45623004e2f2b6e2d51`。另验证 96 B AXI、32 B DTCM 的最小自检池、分区 11 及 -O2。

### 用真实 H723 BIN 做 CPU 级离线回归

`firmware.boot_model` 是可选验收，使用 [Unicorn 2.1.4](https://github.com/unicorn-engine/unicorn/releases/tag/2.1.4) 的 Cortex-M7 CPU 模型和合成 MMIO。预先取得 [PyPI 官方 Linux x86-64 wheel](https://pypi.org/project/unicorn/2.1.4/#files)，本测试不联网或向系统安装包。导入前按包名、16436886 B 文件长度和 SHA-256 `9d6e6dea140560de4ebd8446661f7ef84a357d428c14a3ef09dacd306ec8c239` 核对。仅在全新临时目录展开测试需要的 Python 和共享库文件。运行进程通过 bubblewrap 断网，仅只读映射运行库、模型和生成的夹具。

```sh
set -eu
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
cmake -S tests/firmware -B build/fw-boot -DSIANT_FW_UNICORN_WHEEL="$wheel"
ctest --test-dir build/fw-boot -L fw-boot -V
```

**CPU 型号更正。** 历史版本 `6a6e32b` 至 `e8f9492` 使用通用 MClass 模式。[Unicorn 2.1.4 的初始化代码](https://github.com/unicorn-engine/unicorn/blob/2.1.4/qemu/target/arm/cpu.c#L1971-L1973) 会覆盖显式指定的 CPU。Linux 复现实测模式 48 读回型号 11，即 Cortex-M33，Q8 内核的 `vcvt.f64.f32 d0,s0` 报非法指令。自 `30f0e70` 的共享 Board 起，仅用 Thumb 模式 16，设置 M7 后首次映射内存，强制读回型号 10。启动与 OSPI 回归均先在独立 CPU 上验证 1.5f 转双精度得到 `0x3ff8000000000000`。下列三份镜像的 203 次往返、12 个故障和后文的 OSPI 案例均已在正确型号上重新通过，原三份 BIN 摘要不变。QEMU MPS2 使用独立的模拟器。

脚本在新目录重建并核对两份 node0 镜像和一份重配置镜像，仅读取生成器自己的 BIN、符号和资源表。模型将 BIN 加载到 0x08000000，从最初两个向量设置栈和程序计数器。RAM 初值填充 0xA5，用来检查清零、启动拷贝和自检清理。固件实际执行启动指令、诊断、串口处理、DMA 配置和帧解析。模拟器提供就绪状态、时钟切换反馈、串口寄存器及 DMA 环形缓冲输入，并按场景显式调用真实向量指向的处理函数。验证了超时后恢复、CRC 丢弃、序号与重放、COPY 回读、拒绝计算请求、HALT、换代和两项发送完成条件。中断入口按子程序方式执行，合成时序不复现 NVIC 堆栈、抢占、实际 DMA 并发、电气或实物带宽。

| 合成配置 | 有效往返 | 接收环回绕 | 诊断 self_test |
| --- | ---: | ---: | ---: |
| 默认 node0，命令版 | 87 | 2 | 1 |
| 默认 node0，开机自检版 | 87 | 2 | 3 |
| 节点 31，分区 11，PCLK1，PB10/PC11，RX Stream7、TX Stream5，544 B 环，-O2 自检版 | 29 | 2 | 3 |

故障场景覆盖供电未就绪时禁止写入 RAM、分区或 Boost 位与配置不符、缓存或 MPU 初态不符、DMA 通道繁忙、自检输入损坏、接收环溢出、UART 过载、收发 DMA 错误及毫秒回绕后的发送超时。自检输入损坏在计算入口注入，要求错误号 8、fault 为 0x20008，已用缓存行清零且 UART 仍关闭。该模型不提供真实板卡启动、时序或部署证据。

### 发送失败与命令副作用

`firmware.boot_guards` 用同一固定 Unicorn 包为命令版和 RAM 自检版各执行四个独立故障场景。命令行运行 `python3 -B tests/firmware/test_boot_guards.py "$wheel"`。产生的 JSON 保留两个 BIN 摘要、CPU 型号、启动阶段、执行和链路错误计数、已发回复数及诊断码。

- 在初始化复制完成后损坏 `.data` 中的检查字，或把首次 CRC 调用的源指针指向另一组已清零字节。两种情况下阶段均停在 1，记录故障 14，UART、RX 与 TX 均未启用。
- 在正常 RESET 和 FILL 后，模拟 TX Stream 仍持有前一笔发送。COPY 实际已将 32 B 的 0xA5 写入 DTCM，执行数为 2。固件发现 TX 忙时记录故障 12，保留原缓冲区、启用位与剩余长度，没有发出第三个回复。
- 调用向量 16 的默认处理函数，显式注入相同的 IPSR 值，检查记录 0x10010。该测试只覆盖处理函数逻辑，未模拟 NVIC 入栈或抢占。

**接收不到回复时，已执行命令仍可能产生副作用。** [ISA §2.3](../ISA.md) 将重试限定为同代、同序号、请求字节完全一致的重传。已知设备故障或在途状态不明时，应停止交付结果并隔离链路，确认停稳后再按要求换代。RESET 应答不能证明另一笔在途 DMA 已取消。

### 从启动寄存器独立复核名义时钟

[时钟解码器](../../tests/firmware/m7/h723_clock.py) 只读模型提供的寄存器。`snapshot(board.get)` 生成含 24 个无符号 32 位值的字典，`decode(registers)` 在 25 MHz HSE 假设下按整数 PLL1P、D1 分频、AHB、APB1 到 APB4 以及 USART3 的实际选择器逐级求值。`verify(registers, uart_source="PLL2_Q", brr=40)` 还检查 LDO、VOS0、Boost、Flash 时序、振荡器和 PLL 就绪、时钟切换、串口和 SysTick。PCLK1 时显式传入 `uart_source="PCLK1", brr=43`。未使用的 PLL 输出和使能但分子为零的小数分频可与 HAL 初始化不同。超出本板型的活动时钟路径、非零小数分频和非整数分频结果会报错。

```sh
set -eu
st=/home/ryan/SiANT_Sim/out/st
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
work=$(mktemp -d)
python3 -B tests/firmware/test_clock.py "$wheel" "$st" > "$work/clock.json"
printf 'Clock snapshots %s\n' "$work/clock.json"
```

可省略最后的 `"$st"`，仅用 Python 解码器独立比对固件配置。设置 `SIANT_FW_UNICORN_WHEEL` 后会登记 `firmware.clock`，同时设置 `SIANT_FW_ST_ROOT` 时加入 [STM32CubeH7 v1.13.1](https://github.com/STMicroelectronics/STM32CubeH7/tree/v1.13.1) 的第二组计算。测试核对固定来源的 CMSIS 与 HAL 头文件及三个 C 文件的摘要，把 [SystemCoreClockUpdate](https://github.com/STMicroelectronics/cmsis-device-h7/blob/master/Source/Templates/system_stm32h7xx.c) 和 HAL 的 RCC 查询函数另编为不带复位入口的 Arm ELF。第二个 M7 实例只接收寄存器快照，独立求出九个频率值。运行前后对照全部寄存器，检查查询过程未改写它们。该 HAL 版本的 `HAL_RCCEx_GetPeriphCLKFreq` 未实现 USART3 分支，测试按 UART 驱动采用的 `UART_GETCLOCKSOURCE` 选择 `HAL_RCCEx_GetPLL2ClockFreq` 的 Q 输出或 `HAL_RCC_GetPCLK1Freq`。

九次交叉构建覆盖三种 TX 与三种 RX 的全部配对、DMA1 每条 Stream 分别作为收发通道、四种 ITCM 和 AXI 分区、两种优化等级。每份原生 BIN 都从复位向量运行，执行 RESET、FILL、COPY 和四个不同的 16 条 NOP 满帧，经过一次接收环回绕。报告按镜像保存 BIN 摘要、原始寄存器、反算值和 ST 函数查询值。额外检查 40 份受损快照，另在固件运行期间分别压低 12 个读回位，覆盖诊断码 3 到 8、10、15 到 19。每例均让实际固件耗尽自身的有界等待次数后进入故障处理，并检查启动阶段和发送状态。

PLL1P 为 520 MHz，AHB 和 AXI 为 260 MHz，四组 APB 为 130 MHz。USART3 选 PLL2Q 时为 120 MHz，BRR 40 对应 3000000 baud。选 PCLK1 时为 130 MHz，BRR 43 对应约 3023256 baud。另两个纯边界案例用 16 和 65535 验证 BRR 的最小、最大可表示值。所有时钟都基于给定的 HSE 和合成就绪信号。时钟源精度、电压稳定性、桥接能力及真实链路容差均未测量。

### 多节点 C 固件回放

`tests/firmware/replay.py` 读取模拟器 `siant-export-replay` 导出的 `layout.json`、`metadata.json` 和 `replay.jsonl`。Linux 本地构建 `siant-fw-replay` 测试库。库路径由测试人员或 CMake 指定，不能从回放文件或浏览器指定。主线含模拟器提交 `b02444c` 以后可联合重建。单独运行 `firmware.replay` 只需 C11、Python 3.10+ 和标准库。

```sh
set -eu
work=$(mktemp -d)
cmake -S tests/firmware -B "$work/firmware" -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build "$work/firmware" --target siant-fw-replay -j4
ctest --test-dir "$work/firmware" -R '^firmware.replay$' --output-on-failure
cmake -S . -B "$work/sim" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build "$work/sim" --target siant-export-replay -j4
"$work/sim/bin/siant-export-replay" --model tiny-dense --precision w8a8 --schedule pipeline \
  --ids 2,5,7,1,9 --output "$work/capture"
python3 tests/firmware/replay.py "$work/firmware/libsiant-fw-replay.so" "$work/capture"
```

驱动只处理单代数值记录，启动顺序为全部端点 REPORT，然后全部 RESET 到代 1。每个节点持有独立 AXI、DTCM、有效位图、流解析器、命令序号及控制队列。MCU 逐字节进入 `fw_hal_take`，控制队列通过 `fw_dispatch` 处理单条指令。共用的测试窗口与单节点 M7 夹具复用所有权、代号、就绪状态、分段和缓存交接检查。每批额外按 `metadata.locals` 核对局部张量的有效范围。所有批次按导出的依赖顺序串行执行，未复现实物并发、仲裁、链路或执行时间。

DDR 按声明的有效对象分配，虚拟位置为 64 位，可有空洞。数据和可写对象逐字节有效表共限 1 GiB，最多 65536 个对象、32 个节点、64 个 64 KiB 窗口。每个只读对象的初始镜像按偏移依次装入，单条 W 或 R 至多 65536 B。只有窗口 STORE 后的 FLUSH 能提交可写结果。拒绝跨对象访问、读未初始化区、重复或晚到的 W、未收回窗口的 R。所有权重装入后才接收工作批次。逐行比较应答和检查点的原始字节，保留正负零差异。读到文件末尾还会检查计数、代、窗口、活动查询及输入哈希。摘要用于完整性核对，无签名认证。

标准输出为单个 JSON。失败时返回非零并给出 `first`，按情况含记录行号、标签、端点、序号、首差字节及 DDR 绝对地址。成功时给出 `workload_by_endpoint`、DMA 字节和分段数、三份输入文件的摘要、按顺序拼接的应答摘要与检查点摘要。默认每秒向标准错误发送计数进度，`--progress 0` 可关闭。负例覆盖错代、过期窗口、异主读取和释放、4 GiB 以上的地址、写回只读对象、边界内的分配填充、重叠、越界、错 CRC、重复键、截断和单字节篡改。

四节点 lab-4、每节点两个窗口的 pipeline 实测如下。Tiny 输入为 [2,5,7,1,9]，SmolLM2-135M 输入为 [504]，均由导出器生成。每组总帧数包含 16 个启动帧。检查点在每个位置末尾比较逐层 Q、旋转后的 Q、各头新增 K/V、heads、h、x 和完整 logits，未逐次读取临时区。前三列来自模型和记录，末两列仅用于安排 Linux 离线测试容量。耗时包含单次 Python 启动、流式解析、校验和执行，未包含导出。

| 模型与精度 | 总帧 | 检查点字节 | 三份文件总字节 | 回放秒 |
| --- | ---: | ---: | ---: | ---: |
| Tiny Dense F32 | 2941 | 8960 | 1145388 | 0.108 |
| Tiny Dense W8A8 | 3556 | 8960 | 1292272 | 0.134 |
| Tiny Dense W4A8 | 3556 | 8960 | 1291844 | 0.153 |
| Tiny Zero F32 | 2941 | 8960 | 1145387 | 0.118 |
| Tiny Zero W8A8 | 3556 | 8960 | 1292271 | 0.129 |
| Tiny Zero W4A8 | 3556 | 8960 | 1291843 | 0.133 |
| SmolLM2-135M F32 | 24979 | 588288 | 1087643170 | 7.401 |
| SmolLM2-135M W8A8 | 14234 | 588288 | 277785700 | 3.139 |
| SmolLM2-135M W4A8 | 14234 | 588288 | 171666021 | 3.130 |

共 73553 帧、73409 工作批次、1569 个检查点、1818624 B 结果，逐字节一致。初值 756490752 B，LOAD 767786584 B，STORE 4551168 B，208809 段。Linux 单进程最大驻留内存 570388 KiB。SmolLM2-135M W8A8 的检查点 SHA-256 为 `8f89582ce139de75533af48f4266e92c67c89bad9b9cd8f61fbab573135dc062`。另以 AddressSanitizer 和 UndefinedBehaviorSanitizer 跑过六组独立测试及 Tiny Dense W8A8。所有数值均来自宿主 C 固件回放，没有实板或部署资格。

补充双窗口 paired 验证。仿真线随后导出的 Tiny Dense 三精度和 SmolLM2-135M W8A8、W4A8 共五组，合计 26086 帧、951 个检查点、1203456 B，与 pipeline 对应的结果摘要逐一相同。真实权重两组各 9586 个工作批次，覆盖同帧 WAIT 后重用事件以及跨窗口的异步 LOAD 和 STORE。未新增物理命令。

### 独立 Q8 原型和 CPU 微基准

`firmware/bench` 供离线比较和以后单独集成。它没有加入已发布的命令镜像或计算 SDK。DSP 对照先检查余长、双向 4 字节对齐、非法码和累加器余量。只有四个乘积的最坏绝对值之和 64516 不会导致任何次序的 32 位中间溢出时，才以 [SXTB16 和 SMLAD](https://arm-software.github.io/CMSIS_6/latest/Core/group__intrinsic__SIMD__gr.html) 做偶、奇两组。其余路径按原序逐项处理，遇到 −128 或中间溢出记录首个位置。反汇编核对两个双路乘加、四个符号扩展和两次右旋。宿主与 QEMU MPS2 Cortex-M7 均通过手册的 −118、19 种长度、7 个初始累加器、16 种对齐及各字节值在两个向量八个位置的 4096 个组合。没有据此宣称加速。

```sh
set -eu
cmake -G Ninja -S tests/firmware -B build/fw-bench -DCMAKE_BUILD_TYPE=Release
cmake --build build/fw-bench -j4
ctest --test-dir build/fw-bench -L fw-bench --output-on-failure
python3 tests/firmware/bench/report.py build/fw-bench/siant-fw-bench >build/fw-bench/report.json
```

报告使用数值 `op`、`fmt`、`flags` 和七个原始参数 `args`。`arithmetic_base_cycles`、`axi_bytes`、`dtcm_bytes` 为 P7 合成基准的逻辑特征。Linux 上按模拟器 `siant::cost_breakdown` 逐一复核了所有 370 个指令样例，含 NOP，ATT_END 按 2d。测量范围由 `scope` 指定。多个口径覆盖同一项时不得相加。

| scope | 个数 | 范围 |
| --- | ---: | --- |
| empty | 1 | 计数采样边界间的间接空调用，提供固定开销对照 |
| dispatch | 181 | 预组好的整帧入口，含帧解析、CRC、状态与范围校验、计算、重放缓存和应答构造。排除串口、组帧和外部结果核对。含一个 NOP |
| kernel | 180 | 已验证操作数上的裸内核调用，覆盖 15 条计算指令、20 种指令与格式配对、长度 5/32/129 和三种内存布局 |
| dsp | 9 | 受检查的 Q8 点积原型和结果写入，宿主用可移植分组实现，M7 用实际 DSP 指令 |
| traffic | 36 | AXI 或 DTCM 单独读并求和、写入或复制，各测 32/128/512/1024/4096/8192 B。复制的逻辑流量是有效长度两倍。此类与 empty 的 op、fmt 为 0 占位，不发送指令 |

每个样例先准备独占工作区，参考整帧派发取得期望字节，后续在计时段外比较结果。宿主每点预热 10 次，保留 100 组起止计数、回绕差值和独立计时刻度，另列最小、最大、中位数、最近秩 P95，未扣空调用开销。共 407 点、40700 条人工样本。所有点使用完全相同的计数序列，均有一次回绕。`source=synthetic_counter`、`fit_eligible=false`、`hardware_verified=false`，禁止当作性能、拟合或部署证据。宿主通过 ASan、UBSan。MPS2 另运行 407 点功能回归，包括故意损坏参考字节后必须失败。其 AXI/DTCM 只是逻辑布局。

以后可在受控测试固件中把两个独立 `fw_bench_pool` 放入对应存储区，调用 `fw_bench_prepare` 与 `fw_bench_run`。`fw_measure` 使用 32 位差值和独立单调微秒时基，最大时长加一个量化刻度乘时钟上界必须短于一圈。无时基、计数停滞、倒退、预算超时或读数超过限值均拒绝。超时检查只能在调用返回后发现问题，仍需平台看门狗。可选 `dwt_cmsis.c` 对照 [CMSIS Core CM7](https://raw.githubusercontent.com/ARM-software/CMSIS_5/5.9.0/CMSIS/Core/Include/core_cm7.h) 和已锁定的 CubeH7 头文件，检查 TRCENA、NOCYCCNT 和 CYCCNTENA 后仅读取 CYCCNT。此适配器通过 Arm 交叉编译和反汇编检查，后续另见 [DWT 读取路径](#dwt-读取路径)。真实采样前须由平台确认访问权限、计数器已启用、独立时基和中断策略。还要记录板号、硅版本、实测主频、链接区域、构建选项、缓存及预热策略、栈峰值和数值误差。

### ST HAL 的 OCTOSPI 与 MDMA 适配

`firmware/port/ospi.c` 提供单所有者、前台轮询的间接 SDR 端口。它链接原计算 SDK，不修改 `build`、`build-selftest` 或 SDK 的输入。测试锁定 [STM32CubeH7 v1.13.1](https://github.com/STMicroelectronics/STM32CubeH7/tree/v1.13.1) 的头文件和 [HAL OCTOSPI](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Src/stm32h7xx_hal_ospi.c)、[HAL MDMA](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Src/stm32h7xx_hal_mdma.c) 的两个 C 文件，校验值见 `tests/firmware/port/test_ospi.py`。限制参照 [RM0468](https://www.st.com/resource/en/reference_manual/dm00603761.pdf)。不分发厂商源码或产物。

```sh
set -eu
st=/home/ryan/SiANT_Sim/out/st
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
cmake -G Ninja -S tests/firmware -B build/fw-ospi -DSIANT_FW_ST_ROOT="$st" -DSIANT_FW_UNICORN_WHEEL="$wheel"
ctest --test-dir build/fw-ospi -L fw-ospi -V
```

只指定包根目录时交叉编译。指定已锁定 wheel 后另在 Linux 隔离进程中用 Unicorn 跑 Cortex-M7 指令。夹具 ELF 没有启动向量或 Reset_Handler。测试分别调用 ST 的 Init、Command、Receive_DMA、Transmit_DMA、IRQHandler 和 Abort_IT。合成外设根据固件实际写入的命令、地址、传输长度、MDMA 源和目的、方向和触发号搬运数据并更新状态位。模型不模拟总线时序、缓存内容、芯片勘误、外部协议、供电、布线或物理信号质量。

Linux 交叉编译的 SDK 摘要仍为 `477cba2f727c6d53110d0abaaea6f59718aaba1bd8b4acfd7456d87385328281`。最初单节点测试覆盖 38 种绑定、85 帧应答、77 段提交。四轮双向有效数据 262212 B，含 1 B、65536 B、4093 B 分段、两种完成次序、BUSY 尾部、OCTOSPI1/2、MDMA 通道 0/15 和缓存行维护地址。手册矩阵经两个 LOAD、GEMV 和 STORE 得到 [9,10]。15 项故障包含第二段短传输、时钟回绕与停滞、缺少一侧完成、错误和完成同时到达、取消、票据过期及提交失败。无法确认两端都停止时，另一次故障触发不返回的隔离入口。测试捕获该入口并检查缓冲区和票据未归还。隔离后的恢复未模拟。

接入前须由平台提供以下条件，缺一不可。

- 已完成板级引脚、电源、时钟、OCTOSPIM、延时和片选配置。明确实例、独占 MDMA 通道、内核时钟、对端频率上限、实际 AXI/ITCM 划分、MPU、缓存、超时和看门狗。两个 NVIC 向量必须关闭，前台独占 HAL 和外设。HAL 回调不得重入或等待。
- 双方约定只读和只写命令、指令宽度、地址宽度、各阶段线数、空周期、片选、可分段的线性窗口、长度和地址边界。当前仅支持单设备、每条命令独立、无 DQS 或交替字节的间接 SDR。FIFO 阈值、MDMA 缓冲与源目的数据宽度均为一字节。每段最多 65536 B。测试用的两个操作码、窗口地址和 30 MHz 上限只在 `tests/firmware/port/lab.c` 中成立。
- 外部控制器提供无阻塞票据查询、独占、提交和失败隔离，按节点、代、序号、窗口代号、长度、方向检查。对端必须保证未提交的部分写入不可见。平台另提供独立毫秒时基和不会返回的隔离动作。端口在 MDMA 完成后继续等外设完成、空闲、无残留和无错误。失败后协议 RESET 不会解锁可疑通道，需平台确认安全并重新初始化。

上述测试未定义硬件协议或分配真实板载资源，`hardware_verified=false`、`deployable=false`。

### 多节点端到端 Arm 指令回放

`firmware.ospi_peer` 在提供 ST 与 Unicorn 后运行，无需下载模型。双节点用例复用宿主测试的稀疏地址和原始帧，DDR 对象位于 4 GiB 以上。节点 0 经 LOAD、STORE 和控制端 FLUSH 写回 65536 B，节点 1 再从该对象读取并写回。四次传输共 64 段。第二段少一字节时，只搬运了 8191 B，没有提交。AXI 地址偏移 32 B 会在首段被拒绝。仅更改节点 1 写出的一个字节时，报告在末尾检查点给出第一个差异的绝对地址。另有宿主单测覆盖跨节点、错代、错误方向、重入、空段、错段、重复释放和未完整提交的隔离。

以下命令从主线导出 Tiny Dense W8A8 后运行四节点测试。也可使用已有的三文件导出目录。仅限 Linux 本地测试人员运行。

```sh
set -eu
work=$(mktemp -d)
st=/home/ryan/SiANT_Sim/out/st
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
cmake -S . -B "$work/export" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build "$work/export" --target siant-export-replay -j4
"$work/export/bin/siant-export-replay" --model tiny-dense --precision w8a8 --schedule pipeline \
  --ids 2,5,7,1,9 --output "$work/capture"
cmake -S tests/firmware -B "$work/arm" -G Ninja -DSIANT_FW_ST_ROOT="$st" \
  -DSIANT_FW_UNICORN_WHEEL="$wheel" -DSIANT_FW_OSPI_CAPTURE="$work/capture"
ctest --test-dir "$work/arm" -R '^firmware.ospi_(peer|cluster)$' -V
```

也可直接运行 `python3 tests/firmware/port/test_ospi.py "$st" "$wheel" "$work/capture"`。第三个参数换为 `--self-check` 可独立运行双节点正例与反例。标准输出依次为编译证据与回放摘要，进度发往标准错误。外部回放的隔离子进程最多 600 秒，CTest 总预算 720 秒。平台自检路径仍按 60 秒限制。脚本只复制指定目录中的三个常规数据文件，配置各限 8 MiB，记录限 1152 MiB。临时目录须容纳一份输入副本、提取的库和编译产物。主机库与 Python 代码从当前仓库生成，回放目录不能指定程序或库。

每个 MCU 有独立 Cortex-M7 CPU、堆栈、流解析器、指令状态、AXI 262144 B、DTCM 98304 B 和 45056 B 有效位图。最多四节点、八个 65536 B 窗口。两个 OSPI 实例交错覆盖，完成次序轮换，采用无缓存测试区与每段最多 4096 B。主机 C 仅对 MCU 的 REPORT、RESET 交叉核对并加入同一代。工作批次的全部 MCU 指令均在 Arm 上执行。主机 C 独立执行控制队列、DDR、窗口和票据服务。提交时按真实命令寄存器和 MDMA 编程结果核对方向、AXI 地址、窗口地址和分段范围，并通过同一 C 端的独占、搬运、释放接口交换数据。每次读回前检查控制端、所有 MCU、活动查询、两侧回调和提交计数都已收敛。

`arm_frames` 包含 MCU 启动帧，`arm_workload_batches` 排除启动和控制队列。读取和写入字节相对 MCU 计数。传输摘要 `transport_sha256` 按获取顺序计算。每个票据先取小端 u32 的代、序号、窗口、代号、长度、节点、读取标志，每段再取小端 u32 的 AXI 物理地址、窗口内偏移、字节数及原始搬运字节。应答和检查点摘要与宿主回放约定相同。测得的 `host_elapsed_s` 是隔离进程内回放时长，排除编译和暂存。批次按记录次序执行，没有模拟真实并行耗时或给出硬件吞吐结论。

在 `013d3c8` 对应的端口夹具上，14 组回放均报告型号 10，ELF 摘要为 `712c92c806f61967b41c0184bf8e662d964c0c1640ff59bdbbc94a4e9f114bdd`。下表使用前述 Tiny 五位置、SmolLM2-135M 单位置输入，按 Linux 固件分支当时可用的记录统计。以同版宿主驱动重跑后，全部共有字段与 CPU 回放一致，包括三份输入摘要、分端点计数、搬运及提交、应答和检查点摘要。下列耗时仅供安排隔离环境的超时预算。

| 记录 | 总帧 | Arm 工作批 | 传输段 | 检查点 | 检查字节 | 回放秒 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| pipeline，Tiny Dense 与 Zero，各三精度 | 20106 | 8188 | 9182 | 570 | 53760 | 每组 1.411–1.893 |
| pipeline，SmolLM2 F32 | 24979 | 11578 | 136859 | 333 | 588288 | 319.519 |
| pipeline，SmolLM2 W8A8 | 14234 | 6192 | 37804 | 333 | 588288 | 63.432 |
| pipeline，SmolLM2 W4A8 | 14234 | 6192 | 24964 | 333 | 588288 | 88.387 |
| paired，Tiny Dense 三精度 | 6882 | 2133 | 3621 | 285 | 26880 | 每组 1.114–1.262 |
| paired，SmolLM2 W8A8 | 9602 | 3057 | 36667 | 333 | 588288 | 64.441 |
| paired，SmolLM2 W4A8 | 9602 | 3057 | 23707 | 333 | 588288 | 80.618 |
| 合计 | 99639 | 40397 | 272804 | 2520 | 3022080 | |

其中 Arm 处理 40509 帧，含 112 帧 MCU 探测与换代，提交 48858 次，读取 991376008 B，写出 7560960 B。旧版单节点的 M7 型号误判在此组测试前已经纠正。该证据仍未包含共享调试板、真实链接时序和设备写入。

### 计算节点的命令入口

`firmware/port/console.h` 和 `console.c` 只依赖现有 `board.h` 与 `port_hal.h` 契约。板级入口完成 `fw_hal_init` 或 `fw_ospi_bind` 及 `board_init` 后，由前台循环持续调用 `fw_console_poll(&node)`，无字节时也要轮询。每次最多取一字节，然后读完所有已变得可用的应答。超时检查和收到字节用同一 `ops.clock_ms`。返回值依次为 `FW_CONSOLE_IDLE`、`FW_CONSOLE_BYTE` 或 `FW_CONSOLE_REPLY`，以有应答为先。诊断同步执行数与链路错误数。板级 `io_fault` 在接收前后、执行前后与发送后分别检查，触发 `board_fatal`。发送故障不能回滚已执行的数据操作，必须由外层隔离并重新建链。

`firmware.compute_console` 使用标准板级头及宿主替身运行。覆盖逐字节 RESET、超时遮挡帧、毫秒回绕、重帧不重算、FILL 回读和收发故障。上述接口独立于现有 command 工程和 SDK，生产配置未新增 data 或 inference 支持。

### 原生 USART3 和计算端口联调

`fw-uart` 将上面的命令入口、原生 `firmware/h723/board.c`、计算 SDK、ST 的 OCTOSPI/MDMA 及测试票据连接到同一份 CPU 模型夹具。RX Stream0 与 Stream2 分别生成板级头并单独链接，检查旧 Stream 的中断符号不存在，RX、TX 在 D2 的地址和大小与板型相符。接收环为 2048 B，TX 为 64 B，发帧恰好 52 B。收发和 SysTick 运行实际处理函数。DMA 完成后仍须等待 USART3 的 TC。测试注入寄存器反馈和字节，不模拟串口比特时序、NVIC 抢占、异常压栈或真实多节点并发。夹具仍无启动向量，不能直接部署，完整冷启动另见 `firmware.boot_model`。

```sh
set -eu
st=/home/ryan/SiANT_Sim/out/st
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
cmake -S tests/firmware -B build/fw-uart -DSIANT_FW_ST_ROOT="$st" -DSIANT_FW_UNICORN_WHEEL="$wheel"
ctest --test-dir build/fw-uart -L fw-uart -V
```

复用上一节的三文件目录时，在 `test_ospi.py "$st" "$wheel" "$work/capture"` 末尾加 `--uart` 或 `--uart-rx2`。命令入口为本地测试专用。两种夹具都从同一节点 0 样例导出资源，测试程序按记录指定各独立 CPU 的逻辑节点号。`uart_resource_sha256` 取选定 RX 方案的 FW1 检查报告，使用 Python `json.dumps(report, sort_keys=True)` 编码。`uart_received`、`uart_replies`、`uart_wraps` 来自原生 UART 收发流程。控制队列独立在宿主执行，不计入这些值。

双节点自检另运行手册 §7.2 样例。两次 PREFETCH 分别取 24 B 和 12 B。MCU 运行 LOAD、LOAD_ASYNC、WAIT、GEMV、STORE，控制端 RESERVE 和 FLUSH。原样重发两次，仍只提交三张票据，读 36 B、写出 8 B，DDR 读回 [9,10]。失效测试包含第二段短传、过期票据、地址偏移和错误结果，串口另测半帧超时跨毫秒回绕、拆帧、坏 CRC 后新帧、重复 532 B 最大帧、接收环溢出、USART3 和两个 DMA 通道错误、TX 超时。执行结果不会把失败的传输登记为完整成功。

| 记录 | RX Stream | MCU 请求总字节 | 回复帧 | 回复字节 | 接收环回绕 | 检查点字节 | Linux 回放秒 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Tiny Dense W8A8 五位置，pipeline | 0 | 127504 | 1476 | 76752 | 60 | 8960 | 13.196 |
| Tiny Dense W8A8 五位置，pipeline | 2 | 127504 | 1476 | 76752 | 60 | 8960 | 13.654 |
| SmolLM2-135M W8A8 首位置，paired | 2 | 500820 | 3065 | 159380 | 243 | 588288 | 92.611 |

三组记录按端点分别累加原始请求长度，独立核对回绕和发送计数。除 Linux 回放耗时外，全部共有字段与直接送入流解析器的 M7 记录相同，包含应答、检查点及逐段传输摘要。Arm GCC 10.3.1 下，RX0 夹具 ELF 的 SHA-256 为 `df548bdf8db9f540d086d64111b2f99c08e4878107795fb1abf8711173347382`，RX2 为 `ca040ebc3cc36936c85e1867af9c2b2b2613262e791c08bdf6afe615b8a3816e`。无 UART 夹具和原 SDK 摘要不变。

### 原生镜像的内存占用和余量

`memory_usage.py` 单独复核命令镜像和 RAM 自检镜像。工具按当前目标与仓库模板重建可信工程，逐文件核验输入，在隔离目录核对 ELF、MAP、HEX、BIN、资源表与构建记录，并用重建的 BIN 和 HEX 再次对照。不会执行输入包内的脚本。默认只接受命令镜像，显式 `--selftest` 只接受自检镜像。原有 `audit-build` 和 `rehearse` 仍限制为命令镜像。

```sh
set -eu
work=$(mktemp -d)
target=configs/targets/node0.json
tools/firmware/siant-fw build --target "$target" --output "$work/command" >"$work/command.json"
python3 tools/firmware/memory_usage.py --target "$target" --input "$work/command"
tools/firmware/siant-fw build-selftest --target "$target" --output "$work/loop" >"$work/loop.json"
python3 tools/firmware/memory_usage.py --target "$target" --input "$work/loop" --selftest
```

各区按左闭右开区间统计。`section_bytes` 包含段内填充，`gap_bytes` 为从区首到实际占用末端间未归入段的字节，`span_bytes` 为两者之和。`tail_bytes` 表示末端到分区上界的连续空间。它不包含区间内部空隙，也不表示可直接扩大其他池。Flash 按实际 PT_LOAD 的 LMA 和 BIN 全长计，包含重定位到 ITCM 和 DTCM 的加载副本。执行时 RAM 各自按 VMA 单列。DTCM 系统区上界为固定栈底，栈按预留长度全计，运行时峰值 `stack_peak_bytes` 未知。

Arm GCC 10.3.1 默认 node0 测量如下。两个构建的 BIN 摘要与上文一致。

| 镜像与区域 | 段字节 | 间隙字节 | 实际跨度 | 末端余量 |
| --- | ---: | ---: | ---: | ---: |
| command Flash | 4736 | 0 | 4736 | 519552 |
| 自检 Flash | 18212 | 4 | 18216 | 506072 |
| command DTCM 系统区 | 3480 | 24 | 3504 | 12880 |
| 自检 DTCM 系统区 | 4968 | 8 | 4976 | 11408 |
| 两者 AXI 有效位图 | 45056 | 0 | 45056 | 20480 |
| 两者 D2 DMA | 2112 | 0 | 2112 | 14272 |

另用 TX 起始偏移 0、长度 64 B，RX 起始偏移 2048、长度 1024 B 的工程核对，D2 间隙为 1984 B，跨度 3072 B，末端余量 13312 B。`firmware.build` 包含正常、重定位、交叉污染、篡改、重叠、段间空隙和最大边界回归。

### 逐指令执行记录与失败位置

`test_ospi.py "$st" "$wheel" --self-check` 的最后一条 JSON 含 `instruction_evidence`。同一测试可追加 `--uart` 或 `--uart-rx2`，分别检查原生 RX0 与 RX2。三个 ELF 使用上文相同的编译选项。每份记录给出本次 ELF 和 SDK 的 SHA-256、CPU 模型、资源限制、请求与回复摘要、实际成功执行的操作码、格式、标志和次数。内核在 M7 模型上执行，控制面在宿主执行。单独的 command 镜像仍只允许该镜像已声明的子集。

独立手写输入和预期字节覆盖全部 27 个 MCU 操作码、20 个算术操作码与格式组合。计入控制类 MCU 指令共 32 个操作码与格式组合，区分标志共 37 种。两节点分别完成探测和复位，再运行 4 个 MCU 批次和 8 个控制批次，包含 PREFETCH、RESERVE、FLUSH、DROP。实际取数 544 B，提交并逐字节核对 1056 B。三份 ELF 结果相同。

| 检查项 | SHA-256 |
| --- | --- |
| 输入回放 | `787fc7601ace068332161f1897fd51a6c2107a958c42db9f6086d6055a98ef6d` |
| 回复 | `ee2fb5b2e55048d94e80179fc86ad6f886f1174b6b6a8120e6fb0b7ff35471e7` |
| 传输 | `81f6293345ef94312d5ccf8d1a22ad3b1a598c1b4a4193a9caa14fb43feb0765` |
| 已提交内容 | `50aab897316026b132594b554b57643bd00588f61b32ae1c601eac09115c91d8` |

另注入未知操作码 0x40、DOT 的非法格式 4、打包 I4 中禁用的 −8。前两例在批首分别报错 0x0005 和 0x0006，第三例完成前 8 条后在下标 8 报错 0x000D。三例均未 STORE 或 FLUSH。无 ST 包时，`firmware.replay` 也可对宿主 C 实现执行同一组正常向量。此处只证明指定形状和数据在 CPU 模型中的行为。报告保留 `all_shapes_verified=false`、`hardware_verified=false`、`physical_protocol=null` 与 `deployable=false`。

### 原生 UART 接收环与数据搬运并发

带 `--self-check --uart` 或 `--self-check --uart-rx2` 的同一命令在末行输出 `uart_load`。用例使用原生 ELF 和 ST OSPI、MDMA 驱动，按 8N1 线长注入 DMA 数据、毫秒节拍和中断，显式暂停及恢复 M7 前台。寄存器读写、IRQ 到达时刻、对端和数据线均为模拟。测试只核验给定时序的行为，不测量处理器周期、总线仲裁、实际串口吞吐或硬件安全余量。

样例 UART 内核为 120 MHz，BRR=40，3 Mbaud 时每字节 10 位，每毫秒 300 B。16 条指令占 532 B，线长约 1.773 ms，52 B 回复约 0.173 ms。双向顺序传输一次约需 1.947 ms，尚需加入路由、排队、执行和往返余量。每端点仍限一批未完成，默认最多原样重传两次。20 ms 是本模板的组帧与发送停滞超时，主机等待上界须另算。

- 无前台服务且每圈 DMA 中断及时到达时，2048 B 空环允许积压 2047 B。在连续满速输入下，空环到达第 2048 B 约需 6.827 ms。已积压 `k` 字节时，在下一次消费前最多再接收 `2047-k` 字节。不同环长须相应重算，实际预算还要扣除调度和中断延迟。
- 额外的队列压力用例故意绕过主机停等，测试 3 个满帧加第 4 帧的 451 B 可以按序排空。积压 2048、2128、6000、15000 B 时，下次取字节前进入故障 11。16 个连续满帧在前一帧回复期间接收下一帧的前 52 B，跨四圈，共执行 256 条。TX 停滞 20 ms 且继续接收时先报 TX 超时 13。
- 检查 NDTR 暂为零、读 NDTR 后被 RX TC 抢占、单次 TC 延迟、已消费字节数和回绕计数及毫秒计数的 32 位回绕。跨两次回绕一直不处理 TC 会丢失计数。已消费 584 B 后，继续接收 1516 B 与 3564 B 均可观察到 NDTR=1996 和一个待处理 TC。后一条轨迹已有 1516 B 被覆盖。模型在此停止向解析器送入数据。实际系统必须在下一次回绕前处理先前的 TC，无法保证时需限制发送或增加外部流控。

数据搬运用例在第一个 4096 B 段已启动时暂停前台，满帧含一条 64 KiB LOAD 和 15 条 NOP。前三例故意在执行期间注入两次同请求重发，检查重复执行与错误缓存。各例只获取和释放一次票据。

| 注入条件 | 启动段数 | 已提交字节 | 回复与故障 |
| --- | ---: | ---: | --- |
| 累计 49 个毫秒节拍恢复 | 16 | 65536 | 三份相同 ACK |
| 达到 50 个节拍的搬运预算 | 1 | 0 | 三份相同 TIMEOUT，详情为序号 1 |
| 运行中 USART3 溢出 | 16 | 65536 | 进入故障 0x408，无回复 |
| 运行中接收环积压 2048 B | 16 | 65536 | 当前请求回复一次，下一轮接收报 11 |

主机失联时不能从缺少回复推断搬运未发生。需要隔离并确认链路停稳后再统一换代。CPU 模型没有独立验证真实 NVIC 延迟、屏蔽区长度、收发器和外部窗口端点的行为。

### 独立 NOP 批长样例

`siant-fw-bench` 默认维持原 407 个样例的范围和顺序。显式传 `--nops` 时只输出附加的 5 个派发样例，分别在一帧内执行 1、2、4、8、16 条 NOP，对应原始请求长度 52、84、148、276、532 B。每点预热 10 次，再保存 100 组人工读数。宿主 C 和 QEMU 另对全部 1 到 16 的批长各运行两次，并拒绝 0 和 17。第一项和原 407 点中的单条 NOP 属于同一设计点，不能分别作为训练与留出样本。

```sh
set -eu
cmake -G Ninja -S tests/firmware -B build/fw-bench -DCMAKE_BUILD_TYPE=Release
cmake --build build/fw-bench --target siant-fw-bench -j4
python3 tests/firmware/bench/report.py build/fw-bench/siant-fw-bench --include-nops --summary
```

生成完整报告时去掉 `--summary`。新序列在 `nop_sweep` 下单列。测量范围与原 dispatch 相同，含不同帧长的 CRC 和批次固定开销，排除 UART。所有人工读数保留 `source=synthetic_counter` 和 `fit_eligible=false`。

### DWT 读取路径

固定 CubeH7 头文件和 Unicorn 包准备好后，运行以下命令。所需环境变量与[多节点回放](#多节点端到端-arm-指令回放)相同。也可以在同时指定 `SIANT_FW_ST_ROOT` 与 `SIANT_FW_UNICORN_WHEEL` 的构建目录中运行 CTest 的 `firmware.bench_dwt`。

```sh
set -eu
cmake -G Ninja -S tests/firmware -B build/fw-bench -DCMAKE_BUILD_TYPE=Release
cmake --build build/fw-bench --target siant-fw-bench -j4
python3 tests/firmware/bench/test_dwt.py "$st" "$wheel" build/fw-bench/siant-fw-bench
```

`dwt_fixture.c` 用同一份计算静态库、微基准和 `fw_read_dwt` 组成无复位入口的测试 ELF。Arm GCC 10.3.1 产物 SHA-256 为 `4fcd575d0e477935ad0a0bd24dc8873dd598e099092f8d927284d3d4bbba9933`。AXI 工作区始于 0x24000000，DTCM 工作区始于 0x20000000，各 16384 B 数据及 2048 B 有效位图。上下文和栈在两区之外。测试运行于 Cortex-M7 CPU 模型，分别在两个地址空间执行各自的指令和内存访问。

407 个原样例和 5 个附加批长分别在模型上运行一次，核对全部操作数字段、逻辑计算与访存特征、结果签名和宿主输出。每次都让模拟的 CYCCNT 从 0xffffff9b 回绕到 22，独立保护时钟的低 32 位同时回绕。另有 17 个边界检查，覆盖采样前和采样后禁止跟踪、缺少计数器、计数未启用、保护时钟失败与倒退、读数停滞、超时、上界相邻值。成功或失败时均检查实际执行次数，区分采样开始前拒绝和任务完成后采样失败。共观测到 843 次读取 CYCCNT，没有写入跟踪或调试寄存器。

这些计数由测试程序逐次注入。输出固定 `source=synthetic_counter`、`mmio=synthetic`、`hardware_verified=false`、`fit_eligible=false`、`deployable=false`。该测试只验证实际 Arm 指令如何取样及处理失效，真实时钟、计数权限、频率漂移和中断干扰仍需板上验证。

### 基准原始表与标定接口

```sh
set -eu
cmake -G Ninja -S tests/firmware -B build/fw-bench -DCMAKE_BUILD_TYPE=Release
cmake --build build/fw-bench --target siant-fw-bench -j4
work=$(mktemp -d)
python3 tests/firmware/bench/report.py build/fw-bench/siant-fw-bench --export "$work/bench" --summary
ctest --test-dir build/fw-bench -R '^firmware.bench_bridge$' --output-on-failure
```

仅对自己编译的本机测试程序运行。导出复用 `tools/firmware/bench_data.py`，只接受本测试的人工序列，自动包含额外 NOP 批长。程序不会写入已有非空目录。输出含完整的 `report.json`、逐次计数 `raw.csv`、独立设计表 `design.csv` 和绑定前三项及宿主程序 SHA-256 的 `manifest.json`。测量资格始终为假，工具没有将人工计数升级为设备数据的选项。

- `raw.csv` 共 41200 行。保留来源、资格、样例号、样本下标、范围、原始参数、派发条数、请求字节、算术与流量特征、签名、起止值、回绕差与保护时钟间隔。预热阶段不在表内。计数值是人工刻度。
- `design.csv` 只有 197 行特征和预先分好的训练或留出标签，不含起止值、周期差或观测值。派发取 5 个独立 NOP 批长。两种池各取 6 个复制长度，逻辑字节计读写之和。20 个算术操作码和格式组合各取 3 个长度与 3 个存放方案的整帧派发。中间长度的三种方案全部留出。裸内核、DSP 原型、空调用、单独读写和重复的单条 NOP 不进入设计表。
- `firmware.bench_bridge` 逐行对照原始计数，并验证 [fit.py](../../tools/calibration/fit.py) 拒绝直接将上述四份产物当作观测输入。另从独立设计表读取特征，在测试临时内存中用已知整数公式产生 `source=synthetic` 的观测，核对 23 组参数、131 个训练点和 66 个留出点，197 个残差均为零。相同设计点跨集合、缺少不同派发批长、擅改来源或计数、错误表字段都会触发失败。标定工具输出的 `samples.csv` 存放观测、预测和残差，不能代替原始采样记录。

**真实标定仍缺以下资料。**

1. 登记目标的板号、芯片与硅版本、运行镜像 SHA-256、编译器与浮点选项、链接区域和内存分区。需要可追溯的实测频率、供电与时钟条件、缓存和 MPU 策略、中断与并发负载策略。
2. 确认 DWT 访问权限、计数是否连续、独立单调保护时钟的精度与频率上界。对空调用、不同派发批长、每个实际操作和存放方案分别记录预热、校验结果、原始计数、异常、回绕和中断。事先确定扣除采样开销、统计和排除失效样本的方法，保留原始证据及其摘要。
3. 用独立复核的设备数据形成 `siant-observations-v1`，写明来源、条件、训练与留出划分。操作样本含一次派发，采样开销只扣一次。各组至少三个训练点和一个不重合的留出点。派发与本地流量训练需两个不同规模，算术拟合需至少两个不同的算术主导工作量。未满足辨识条件时需补测。人工表没有实测来源，校验格式本身不能证明设备身份。
4. 数据、DDR 和控制链路的测量须另有接线与对端定义、可信时间戳、长度、方向与换向记录。原生 MCU 计数无法单独提供这些证据。未测项仍保留合成标记。

### 模型中可观测的栈边界

`firmware.stack` 在配置固定 Unicorn 包后可选执行。只指定包时覆盖命令和 RAM 自检两个镜像，同时指定 ST 根目录时再覆盖 DWT 与原生 RX0 计算端点。命令行也可以复验。

```sh
set -eu
python3 tests/firmware/test_stack.py "$wheel"
python3 tests/firmware/test_stack.py "$wheel" "$st" build/fw-bench/siant-fw-bench
```

命令镜像经复位入口完成供电、ECC 清零和数据初始化，在进入 `main` 时确认栈仍为空，随后开始跟踪。测试执行 RESET、FILL、COPY、16 条 NOP 的满帧及其重放，最后在发送中注入 DMA 故障。独立计算夹具从 UART 服务入口开始观察，包括逐指令向量、64 KiB 搬运、执行期间重发、超时和串口故障。DWT 夹具从第一条准备调用开始，覆盖全部 412 个样例。

每份报告绑定 BIN 或 ELF 的 SHA-256。对每次栈写入，记录写入地址与当时的 SP，另保留最深写入指令的 PC。初始化后的栈底前空隙填入哨兵字节，逐次拦截越界写并在结束时重查全部哨兵。额外的 Thumb PUSH 样例恰好触及栈底时通过，低 4 B 时失败，直接修改哨兵也会失败。

Arm GCC 10.3.1 生成的四份镜像都使用 16384 B 测试栈，栈顶 0x20020000，栈底 0x2001c000。两种深度均从栈顶向低地址计算，单位为字节。

| 路径 | 最深写入 | 写入时最深 SP | 检查过的栈底前空隙 |
| --- | ---: | ---: | ---: |
| command 首次进入服务 | 120 | 104 | 12880 |
| command 至 TX 故障 | 556 | 544 | 12880 |
| RAM 自检含后续命令 | 2196 | 2200 | 11408 |
| 412 个基准点 | 1764 | 1768 | 9512 |
| UART 计算节点指令向量 | 1804 | 1792 | 10144 |
| UART 与 MDMA 并发的四种轨迹中的最大值 | 1828 | 1816 | 10144 |

写回 SP 的时刻和数据存储的时刻可以不同。只有写入时才采样 SP，未写入的局部空间、未执行分支、异常入口自动压栈、浮点上下文、真实嵌套中断和抢占时序都可能增加峰值。表中是本次回放观察到的下界。报告保留 `stack_peak_bytes=null`，不可据此缩减保留区或判定真实目标安全余量。

### 从冷启动和收发过程复核 H723 串口资源

`firmware.routes` 用固定 Unicorn 包执行本地复建的 M7 镜像。单独配置 `SIANT_FW_UNICORN_WHEEL` 时，原生 command 和 RAM 自检各覆盖 RX0 与 RX2，合计 4 个镜像、16 个阶段和 58 项解码负测。同时传入 `SIANT_FW_ST_ROOT` 与 `SIANT_H723_SUITE` 时，再检查 Linux 归档中的 8 个工程。以下命令在仓库根目录执行，路径可替换为其他只读归档所在目录。

```sh
set -eu
mkdir -p build
work=$(mktemp -d "$PWD/build/fw-routes-XXXXXX")
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
st="$PWD/out/st"
TMPDIR="$work" python3 -B tests/firmware/test_routes.py --wheel "$wheel" \
    --st-root "$st" --suite "$st/h723ze-suite-v3" --output "$work/report"
```

完整验收共 12 个镜像、36 个阶段、40 例发送忙故障和 62 项解码负测。`summary.json` 含每个偏差的镜像名、字段、实际值和预期值，以及 `snapshots.json` 的 SHA-256。后者保存每份 BIN 的 SHA-256、寄存器快照、NVIC 写入顺序、注入前后原始字节、首次写入位置和诊断值。输出目录须新建或为空。测试使用 [board_suite.py](../../tools/boards/board_suite.py) 的工程检查和构建函数核对生成源树、报告、ELF、MAP、HEX 和 BIN，核对归档总表和三份启动报告的摘要链。总表的 SHA-256 用于追溯本次输入，重新生成时可以变化。只将本地重新构建的 BIN 放入断网隔离环境，不调用 CubeMX 或执行归档提供的脚本。

- 直接核对 PD8/PD9 的 AF7、推挽、速度和上拉，排查 PB10/PB11、PC10/PC11 同信号复用。OCTOSPI 组合工程另查 10 个引脚。跟踪时钟门控、USART3 帧格式及分频、DMAMUX1 请求 45/46、两组 DMA 的 16 条 Stream、传输方向、单字节宽度、RX 循环、允许的中断、地址与长度。RX 的 2048 B 和 TX 的 64 B 位于 SRAM2，必须对齐且互不覆盖。
- 合成 MMIO 的普通内存无法反映 NVIC 写一置位与写一清零的语义。按 CPU 写入顺序重建使能集合，逐项核对 VTOR、向量入口、优先级、掩码和别名。IRQ 11 或 13 对应 RX，IRQ 12 对应 TX，IRQ 39 对应 USART3。原始 HAL 和 OCTOSPI 空循环只查启动状态，此时 DMA 尚未启用。接入命令端点的 8 个镜像还在发送中、DMA 完成、串口完成三个时刻取样。HAL 在 DMA 完成后转入 USART TC 中断，原生路径轮询 TC。
- 解码负测只修改独立快照的副本，要求指出具体字段。40 例故障注入在执行中的 HAL 命令镜像里完成。两个场景先调用真实 `HAL_UART_Transmit_DMA` 发起 17 B 的合成传输，分别停在 DMA 进行中和等待 TC。另八个场景逐项设置 EN、TCIE、DMAT、串口发送状态、DMA 状态、DMA 锁、错误 Stream 指针和空句柄。句柄布局与状态常量从固定 ST 头文件交叉编译取得。COPY 的 32 B 已写入 DTCM 时，下一帧应答若无法开始，必须保留上一笔 TX 源与描述符，报告故障 12 并屏蔽中断。未收到应答不能证明 COPY 未执行。

逐例比对两版的注入初态，UART、DMA、HAL 句柄和 TX 源的值全部相同。在 `89faa13` 与旧版 v1 样本上，40 个场景都覆盖了 TX 源。EN、TCIE、DMAT、错误 Stream 指针和空句柄这五类共 20 例，在 20 万条指令的观察窗口内未报告故障。4 个原生镜像的 RX/TX 都缺少 DMA_SxCR.TRBUFF。按 [ST ES0491 第 2.5.1、2.19.3 节](https://www.st.com/resource/en/errata_sheet/dm00625312-stm32h72xx73xx-device-errata-stmicroelectronics.pdf#page=30) 和固定 CubeH7 HAL 的 USART 路径，核对收发两路的第 20 位。在 `a85ed06` 与 Linux v3 复建的镜像上，该位均已设置，40 个场景均为零次 TX 源和描述符写入，故障码均为 12。

以上结果仅证明 CPU 可观察的配置和软件处理路径。请求传播、总线竞争下的 DMA 锁定、真实中断抢占、引脚电气、时钟稳定性、PCB 连接和外部数据协议仍需另行验证。所有报告保持 `hardware_verified=false` 和 `deployable=false`。

### 19 位线性孔径的独立搬运测试

`firmware.ospi_linear19` 在 Linux 上使用固定的 STM32CubeH7 根目录、GNU Arm 10.3.1、宿主 C 编译器、CMake、Ninja、Bubblewrap 和 Unicorn 2.1.4 包。提供 `SIANT_H723_SUITE` 时还会只读检查 Linux 归档中的两份 OCTOSPI 工程。下例假定归档位于仓库的 `out/st`。省略两条命令的 `--suite` 即可只测独立 ELF，届时 `linux_projects` 为 0。

```sh
set -eu
mkdir -p build
work=$(mktemp -d "$PWD/build/linear19-XXXXXX")
export TMPDIR="$work"
st="$PWD/out/st"
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
set -- --st-root "$st" --wheel "$wheel" --suite "$st/h723ze-suite-v3"
python3 -B tests/firmware/port/test_linear19.py "$@" --output "$work/report"
python3 -B tests/firmware/port/test_linear19.py "$@" --verify "$work/report"
```

`--output` 只写新目录。`summary.json` 绑定 `evidence.json` 的 SHA-256。详细记录包括输入摘要、逐段地址与方向、长度、数据首末字节和摘要、提交与重复应答、短写诊断及有序的绑定反例。`--verify` 从源码重新编译并在隔离进程中重跑，再逐字节比较两份 JSON。失败返回非零退出码，标准错误给出处理阶段和具体差异。不会运行报告携带的脚本或镜像。

- 独立的 `SIANT_TEST_LINEAR19` 夹具只在合成 Cortex-M7 MMIO 中执行。调用固定版本 ST HAL 的 OCTOSPI1、MDMA 通道 0 初始化和收发函数，检查请求 22、FIFO 阈值 1、低优先级、单字节宽度、方向切换及片选高电平 2 周期。内核时钟输入为 260 MHz，预分频 4，名义总线频率 65 MHz。测试读写字和前台票据只用于这个软件模型。
- `DeviceSize=19` 对应 `DCR1.DEVSIZE=18`，八个 65536 B 窗口覆盖 `0x00000..0x7ffff`。HAL 发出的命令仍使用 24 位地址字段。每个 4096 B 分段都按实际写入的 AR、DLR、CCR、MDMA 源地址、目的地址与请求号核对，禁止截断或取模掩盖越界。
- 第一次从窗口 0 读满整窗，经 AXI 写入窗口 7 后提交并 FLUSH。第二次交换方向并换一代票据和数据。检查 64 个分段、4 次提交、2 次不重复执行的 STORE 重试和 131072 B 逐字节回读。窗口 7 末段从 `0x7f000` 开始，实际覆盖最后的 `0x7ffff`。
- 第二个场景在窗口 7 最后一次写入少送 1 B。预期第 10 行 STORE 失败，错误 14、明细 4，已搬运 65535 B，只有此前的 LOAD 提交。重试返回同一错误。主动请求 FLUSH 得到错误 11，DDR 可见写入为 0 B。此负例的内层记录明确保留预期的 `ok=false`。随后 11 项绑定反例覆盖多一字节、交叠、地址宽度、整数回绕、时钟上下界、设备位域、分频器、MDMA 请求和 FIFO。
- 可选 Linux 套件核验复建 RX0、RX2 两个原始 OSPI 工程，核对两套引脚数据库、器件、生成源树、联编产物和归档中的只绑定记录。此项比对独立夹具与板型的关键参数，不执行归档镜像或启动 CubeMX。归档的拒绝授权回调保持原样。独立 ELF 没有复位向量，不运行 CubeMX 时钟初始化或 HAL UART，不能用于验证真实传输协议或板级速率。

Linux GNU Arm 10.3.1 实测独立 ELF 摘要为 `604b2d6800fd31e8428689cb9ac369c9e47bcabb20e2180057dd4b96942fe2db`。每次同时复建三份旧的 24 位稀疏窗口测试 ELF，与 `a85ed06` 的已归档结果逐项核对。三条路径的摘要保持不变。

| 旧夹具 | ELF SHA-256 |
| --- | --- |
| direct | `712c92c806f61967b41c0184bf8e662d964c0c1640ff59bdbbc94a4e9f114bdd` |
| RX0 | `e23d9af69fdb04884b6cab13b5b86e3047b79a3fb4c4aacf8135ea009e102d96` |
| RX2 | `d163a932d3ed1d5d35ff3164b965d3a5c9b8b9399496a4fdc3643f1046baaf32` |

### 从 Linux 生成的 HAL 初始化进入 19 位搬运样例

`firmware.ospi_hal19` 在设置 `SIANT_FW_ST_ROOT`、`SIANT_FW_UNICORN_WHEEL`、`SIANT_H723_SUITE` 时加入 CTest，并串行执行。依赖与上节相同，另需已验收的两路 Linux OCTOSPI 工程。可用下列命令从本地归档重新形成证据，省略 `--output` 即只检查、打印摘要。

```sh
work=$(mktemp -d "$PWD/build/hal19-XXXXXX")
st="$PWD/out/st"
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
suite="$st/h723ze-suite-v3"
export TMPDIR="$work"
set -- --st-root "$st" --wheel "$wheel" --suite "$suite"
python3 -B tests/firmware/port/test_hal19.py "$@" --output "$work/report"
python3 -B tests/firmware/port/test_hal19.py "$@" --verify "$work/report"
```

程序沿用上一节的 Linux 板卡校验，核对两份原工程的器件和引脚数据库、源文件、.ioc、资源报告、原始 ELF、BIN、HEX、MAP 及只绑定记录。仅从刚复建的临时工程取用原始 `main`、系统、MSP、中断和 ST 驱动对象。另行链接 `board_hal.c`、命令连接器、OCTOSPI 端口、计算库和测试入口。归档工程、拒绝授权的探针与既有回放保持不变。全程无需启动 CubeMX。

- 独立 ELF 不含复位向量或 `Reset_Handler`。模型按 VMA 装入代码和数据、置零工作区、提供栈顶，按原启动文件次序调用 `ExitRun0Mode`、`SystemInit`、`main`。检查关键初始化调用次序、供电、时钟、GPIO、OCTOSPIM、DMA、MDMA 和 NVIC 使能写入。根据最后一次 UART HAL 调用的返回分支，确认进入正常主循环后，模型才按符号调用专用测试入口。调用沿用原始的 `huart3`、`hospi1` 和 MDMA 句柄。
- 每路分别在新 M7 模型中验证三个场景。成功场景中，串口侧执行 HAL 环形接收、DMA 发送与 UART TC 完成回调。共 41 对 52 B 帧，含 35 次 STORE 重放，每次均核对应答及执行次数。接收共 2132 B，跨过 2048 B 环一次。两次分别从窗口 0 搬至窗口 7、从窗口 7 搬至窗口 0，各 64 B。核对 4 次提交、128 B DDR 回读和各段实际编程的寄存器。
- 第二次 STORE 在最后 1 B 前停止，只送出 63 B。该条及其重试均返回错误 14、明细 4，窗口 0 的 FLUSH 返回错误 11。前一次已发布 64 B，失败区域发布 0 B。由于失败窗口被隔离，全局非空闲本身就会阻止普通读取。因此另用空闲的窗口 1 对目标的 64 个字节逐一 PREFETCH，均须返回 HAZARD 和该字节地址。随后同一窗口成功 PREFETCH 第一笔已提交区。
- 去掉模型授权回调后，即使输入窗口已预取，首个 LOAD 也应返回错误 14、明细 3。不得发出任何 OCTOSPI 指令或执行任何 MDMA 分段。两个预期拒绝场景在内层回放中保留 `ok=false` 和首差报文位置，外层检查逐项比对错误码、明细、计数和数据。

`--output` 仅创建新目录，保存 `summary.json` 与 `evidence.json`。后者记录源文件和对象摘要、原始归档及两份独立 ELF 的身份、内存布局、时钟、指令、原始数据、重复应答和失败证据。`--verify` 从当前源码重建、重新运行并逐字节核对两份报告，无需信任报告中声明的摘要。Linux v3 与 GNU Arm 10.3.1 下两份测试 ELF 的 SHA-256 如下。

| 测试路径 | ELF SHA-256 |
| --- | --- |
| RX0 | `2fdc800df2d354e85d6abb82bfcd6ea27e5e001d93fdb28916094725b50899bd` |
| RX2 | `6051a11936f1c60a544657431a2c08a5d163b9d1953c0a6a7f72577b075bd351` |

Linux v3 定向验收通过新增 CTest 1/1，覆盖两路共 6 个场景。隔离重建的两份 JSON 与首次输出逐字节一致。使用已有输出目录被拒绝。将报告副本中 RX2 的末段短写量从 63 改为 64 并同步重算摘要，重建反查仍在 `verify_report` 阶段拒绝。仅执行该新增用例，未重跑整个板卡套件。

范围限于隔离的指令执行及合成 MMIO。DMA 搬字节、状态标志、票据、对端和 DDR 均由模型提供，中断通过符号调用，不包含芯片复位、向量取址、实际抢占或电气时序。生成工程设置 19 位器件孔径及 260 MHz 外设内核时钟，4 分频后的 65 MHz 是名义值。测试夹具选用 24 位命令地址字段。读写指令字只在这个合成模型中有意义。报告没有实物协议、带宽或上板资格，不导出测试镜像。

### 实时反馈的独立 M7 适配层

`tests/firmware/port/feedback_port.py` 提供 `run_arm(engine, manifest, config, st_root, wheel, rx)`。路径参数使用 `Path`，Tiny 的 `manifest` 为 `None`。`rx` 为 `None`、`0` 或 `2`，分别选择直连、原生 USART3 的 DMA1 Stream0 和 Stream2。返回值是原 `test_ospi.build` 的头部字典和控制器的结果字典。调用方提供本次可信构建的 Linux x86-64 `siant-feedback-engine`。文件名、可执行权限和 ELF 格式检查无法证明二进制的来源，不能用此入口接收未知程序。

- 输入仅含 `model`、`precision`、`schedule`、`prompt_ids`、`max_new_tokens`、`eos_id`、`image_sha256`。允许 F32、W8A8、W4A8 三种小写标识和 `pipeline`、`paired` 两种调度。最多生成 3 个 token，固定提示词及终止规则见下表。Tiny 的 `image_sha256` 必须为 `None`。SmolLM2 使用 `siant_image.load_manifest(..., verify_image=True)` 核对镜像、精度和词表，复制后再次核对 `weights.bin` 的 SHA-256。
- 每次从本仓库构建测试 ELF 和控制端 C 库，解包固定摘要的 Unicorn，进入全新 Bubblewrap 命名空间。仅只读挂载测试输入、必要代码和运行库，临时工作目录位于隔离的 tmpfs。没有静态回放记录、后续 ID 或参考输出输入。父进程关闭标准输入，受信控制器在隔离内部通过匿名管道与 C++ 引擎交互。
- 现场控制器固定来自 `tests/integration/firmware_feedback.py`，由集成线提供。入口调用其 `execute`，传入真实的 `fw_replay.load_driver` 返回值和构造 `ArmCluster(..., Model)` 的工厂。适配层不选号。原 M7 逐调用守护不变。Tiny 全例上限 600 秒。SmolLM2 最多 7 个计算位置，整个隔离进程上限 4200 秒。两者均为宿主看门狗时间，不计入仿真成本。

| 模型 | 提示词 | EOS |
| --- | --- | --- |
| tiny-dense | `[2,5,7]` | `None` |
| tiny-zero | `[2,5,0]` | 0 |
| smollm2 | `[504,3575,282,4649,314]` | 0 |

配置 `SIANT_FW_ST_ROOT` 和 `SIANT_FW_UNICORN_WHEEL` 后，`ctest --test-dir <构建目录> -R '^firmware\.feedback_port$' --output-on-failure` 独立验证配置边界、替换镜像、错误返回、看门狗、文件隔离和三路握手报文。此项用只做管道握手的测试子进程，四颗 M7 与四个控制端点执行 REPORT、RESET。Linux 定向 CTest 通过 1/1，包含 6 个单元用例。该测试无需组装集成线的控制器或模型。

另在 Linux 临时集成副本使用控制器 SHA-256 前缀 `515bae44` 和仿真线 `9e171a7` 的引擎 `db62553b` 做三项实时验证。逐项核对输入序列等于提示词接前序采样值，输出等于各相应位置的 top1。下表帧数包含控制与 MCU 的请求，各行均在合成 MMIO 下执行。未在本项运行 SmolLM2、整套矩阵或任何实物。

| 路径 | 模型与调度 | 实际输入 | 生成结果 | 帧数 | 检查点字节 |
| --- | --- | --- | --- | ---: | ---: |
| 直连 | tiny-dense F32 pipeline | `[2,5,7,7,21]` | `[7,21,21]` | 2941 | 8960 |
| RX2 | tiny-dense W4A8 paired | `[2,5,7,7,18]` | `[7,18,18]` | 2384 | 8960 |
| RX0 | tiny-zero W8A8 paired | `[2,5,0]` | `[0]` 后 EOS | 1420 | 5376 |

### 四颗 M7 复用生成的 HAL 初始化做实时反馈

`tests/firmware/port/feedback_hal19.py` 的 `run_hal(engine, manifest, config, st_root, wheel, suite, rx)` 复用上节的输入限制、权重核验和可信引擎。额外传入已验收的 Linux 板卡套件路径 `suite`，`rx` 只能为 0 或 2。返回构建头部和控制器结果，保留原 ARM 帧、窗口、串口和校验计数。此路径的 `console` 为 `hal_usart3`。两份字典的 `hal19` 分别记录归档与构建标识、四颗 CPU 的运行证据。

- 每次调用都在宿主核验两路归档并复建原始工程。对选定的 RX 路径再次核对单节点 HAL19 对象、测试 ELF 与链接布局。用同一批对象另行链接无向量测试 ELF，新增的 `--wrap=fw_ospi_bind` 只在真正绑定前复制配置并填入逻辑编号 0 至 3，随后调用原绑定函数。未提供编号、越界或重复绑定均拒绝。编号来源为 `test_wrap`，与器件 UID、板号无关。
- 每颗 M7 拥有单独的 CPU、MMIO、AXI、DTCM、状态和 DMA 环，四颗均按同一 RX 选择执行 `ExitRun0Mode`、`SystemInit`、`main` 和真正的 HAL 初始化。之后运行固件解释器、HAL USART3 收发以及 OCTOSPI1 和 MDMA0 的前台完成处理，不在位置间重启。对端仍为同一个 C 窗口和 DDR 模型。每段都要匹配挂起请求、有效租约、方向、窗口、真实编程地址和长度，保留 19 位线性孔径、24 位指令地址及 4096 B 分段限制。
- 测试入口一直在隔离命名空间中运行。普通命令、初始化、中断和 TX 保留 HAL19 的指令及时间上限。多条指令或数据计算批次从处理请求到开始应答之间，沿用原生计算路径每次 5 秒的守护。Tiny 整例 600 秒，SmolLM2 至多 7 个位置共 4200 秒。CPU 之外的 DMA 搬运、时钟就绪、IRQ 触发、票据及 DDR 由模型提供。此路径没有物理协议，不测带宽，不含真实复位过程，不能部署。

独立用例 `firmware.feedback_hal19` 依赖 `SIANT_H723_SUITE`、`SIANT_FW_ST_ROOT`、`SIANT_FW_UNICORN_WHEEL`。它不启动生成引擎。两路分别在四颗 MCU 相同的逻辑地址写入不同内容，完成所有 LOAD 后才允许 STORE。32、63、4096、4160 B 四份合计 8351 B，覆盖 8 个窗口、10 个分段和 8 次提交。随后让节点 1 读取节点 0 的窗口，检查错误 11、无持有租约且 MDMA 记录不变。Linux 定向 CTest 通过 1/1。

| 选路 | 四节点专用测试 ELF SHA-256 |
| --- | --- |
| RX0 | `404ce214dba12d23e990e4dc9e9d7a7fa2754714bf48f00737ba2a501bdd9301` |
| RX2 | `43eef7afd33f30384674d753dc798b1056aa7d839bf076483f93b15e898bd152` |

使用上节同版本控制器和引擎在 Linux 临时集成副本核对 tiny-dense W4A8、paired、RX2。提示词 `[2,5,7]`，实际输入 `[2,5,7,7,18]`，输出 `[7,18,18]`。四节点分别完成 305、185、122、122 次串口应答，回绕 17、12、9、9 次。提交数分别为 511、331、220、220。检查点 SHA-256 为 `f2edec30a325ba8e3853c3ebc4557bc47d8a8fba2845d842dc0ef9f353c22720`。复建后完整 JSON 逐字节一致。与上节原生 RX2 核对 55 个共有字段，54 个逐项相同，只有 `console` 标识分别为 `hal_usart3` 和 `native_usart3`。两者 `transport_sha256` 均为 `7714fc2798a422f3dc52cb9369fd11b1d550ed5daf7ec62bfed6877bbe95e42d`。本项不含 SmolLM2 实跑或全量矩阵。

### 从已承诺的 KV 前缀验证完整位置

在 Linux 可信构建中启用 `SIANT_TEST_FIRMWARE=ON`，构建目标 `siant-fw-resume-plan` 和 `siant-fw-replay`。新增的 `firmware.resume` 不需要权重、CubeMX 或实物。单独配置固件子目录时没有 `siant_core`，会跳过该目标。

```sh
cmake -S . -B build/prefix -G Ninja -DCMAKE_BUILD_TYPE=Release -DSIANT_TEST_FIRMWARE=ON
cmake --build build/prefix --target siant-fw-resume-plan siant-fw-replay --parallel 2
ctest --test-dir build/prefix --output-on-failure -R '^firmware\.resume$'
python3 -I -B -S tests/firmware/port/resume_hal19.py \
  --planner build/prefix/bin/siant-fw-resume-plan --manifest "$manifest" \
  --mode c --driver build/prefix/tests/firmware/libsiant-fw-replay.so \
  --schedule paired --input "$seed" --metadata-sha256 "$(cat "$seed.sha256")" \
  --steps 2 --output "$result"
```

- `manifest` 指向六种固定转换之一的 SmolLM2 清单。仅允许本次可信构建的 Linux x86-64 规划器和 C 库。ELF 类型检查与 SHA-256 记录不能给未知二进制授信。四 M7 将上述 `--mode c --driver ...` 换为 `--mode hal --st-root "$st" --suite "$suite" --wheel "$wheel" --rx 2`，RX 仅 0 或 2。依赖及硬件边界与上节相同。
- `seed` 目录只含 `metadata.json`、`keys.bin` 和 `values.bin`。两者均为小端二进制 F32，形状 [30 层, 3 个 KV 头, past, 64]，C 连续顺序，仅含位置 [0,past)。元数据和输出 JSON 使用 `json.dumps(doc, sort_keys=True, indent=2, allow_nan=False)+"\n"` 的 ASCII 字节。元数据恰好给出 `schema="siant-kv-prefix-v1"`、`name`（如 `canonical-w4a8`）、`past`、`input_id`、`image_sha256`（weights.bin）、`sha256`（两文件名到散列）。从可信独立来源提供原始元数据文件摘要。摘要只能约束输入一致性，前缀的历史来源和首个 ID 须另行核对。
- 每段 1 至 16 步，`0 ≤ past < past + steps ≤ 512`。允许 `paired` 或 `pipeline`，每节点双窗口、128 行注意力块和流式归一化权重。C++ 规划器只接收当前 ID，使用 `plan_step` 输出原始请求，不载入模型数据或运行数值参考端。沙箱内无预期输出、后续贪心 ID 或原档路径。控制器核对固定的 5 个提示词。位置 4 起从实际读回的 49,152 项 logits 取最高分，平分取较小 ID，选到 EOS=0 即失败。
- 八个端点 REPORT、RESET 后，仅在只读 DDR 区加载权重、RoPE 和历史。两个 KV 缓存仍为无效。每头每块按 PREFETCH、LOAD、RESERVE、STORE、FLUSH 经真实窗口与固件命令提交，最后一块按实际长度。用完整读回、首个未写位置不可见、每位置全部 KV 行及注意力块覆盖、当前步激活可见性、CRC、序号、窗口代次和 DMA 对账共同核对。四 M7 保留原 USART3、19 位孔径和 24 位命令地址，端点 128 至 131 及 DDR 由宿主 C 模型提供。中断与寄存器为合成 MMIO。每步看门狗上限 600 秒，整个隔离会话上限为步数乘 600 秒，原有单次调用守护保持不变。
- `result` 必须为不存在的路径且父目录已存在。成功才原子发布 `report.json` 和 `checkpoints.bin`，每位置实际 333 个检查点共 588,288 B，逐层按 q、q_rope、三组 K/V、heads、h、x，最后全量 logits。未到 512 行另发布 `next/`，把提交后读回的新 KV 行追加到各头，核对完整 DDR 摘要后输出下一 ID。报告 `steps` 与旧 host.steps 同字段，`traffic` 单列启动、恢复、执行三段，`observations` 记录实际链路计数。独立对照须比较检查点本身，不能仅凭 `ok` 推断数值正确。
- 同进程批量接口为 `with resume_hal19.prepared(planner=..., manifest=..., schedule=..., mode=..., ...) as run`，然后 `report = run(input_dir, metadata_sha256, steps, output_dir)`。所有路径用 `Path`。仅复用固定且逐次复核的只读构建产物。每次独立创建 Bubblewrap 命名空间、进程和节点，分段衔接只验证 KV 与输入词元的连续性，实际设备状态、UART 环和序列号不跨段继承。

以 `0aaad35` 的 Linux 环境定向执行 `firmware.resume` 通过，6 个单元用例含真实 C 端 129 行恢复、错误首块和代次、越界、陈旧激活、篡改元数据、带符号零和拒绝覆盖。另用 canonical W4A8 在 C 后端验证位置 0、127→128、255→256、383→384、510→511，逐步与已有 512 位 C 档的 `host.steps` 和检查点摘要一致。127→128 的 pipeline 和 paired 结果逐字节相同。分别运行 127、128 并用前段 `next` 接续，也与一次运行两步的检查点及后续 KV 一致。

### 从空缓存开始的持续运行

分段验收还在 Linux 的原始 HAL19 RX2 路径上复核了 canonical W4A8 paired 127→128。两位置的 1,176,576 B、下一份前缀三文件、请求与回复摘要、分段流量均与 C 端逐字节匹配。USART3 共 6,572 帧、1,159,024 接收字节、565 次接收环回绕。窗口提交 11,310 次，MDMA 分段 52,994 个。检查点 SHA-256 为 `4ea86ab82e175392a3b43df146d93cfe2c72096ea90d61433df3e19bdf4408bf`。

独立的持续运行器不接受任何历史 KV 或起始位置。从位置 0 建立一次全体端点会话，只允许固定提示词和实际读回的贪心反馈。`positions` 可为 1 至 512，`interval` 仅 8 或 16。每次取证不清空 DDR，不重启四节点、UART 环、窗口代次或序号。每位置有原有 600 秒看门狗，隔离会话上限为 600 秒乘位置数，保留各次 M7 调用和 HAL 中断的原有限制。

```sh
cmake --build build/prefix --target siant-fw-steady-plan siant-fw-replay --parallel 2
python3 -I -B -S tests/firmware/port/steady_hal19.py \
  --planner build/prefix/bin/siant-fw-steady-plan --manifest "$manifest" \
  --mode hal --st-root "$st" --suite "$suite" --wheel "$wheel" --rx 2 \
  --mmio pages --schedule paired --positions 1 --interval 16 --output "$result"
```

- 宿主 C 运行将 `--mode hal` 到 `--mmio pages` 的板卡选项替换为 `--mode c --driver build/prefix/tests/firmware/libsiant-fw-replay.so`。可选 `--profile` 把各类帧的宿主墙钟耗时写到 stderr，仅供排查离线执行开销。所有测试继续要求可信、新构建的 Linux 二进制，沿用上节的镜像锁。
- 输出目录必须不存在。启动前写入 `origin.json` 标识实际阶段文件和镜像，`through-015` 表示完成零基第 15 个位置。各快照含本组真实 `checkpoints.bin`、`report.json`、未到容量时的累计 `next/`。每次都从已提交的整个 DDR 前缀重新取摘要，与检查点中提取的累计 KV 核对。512 位终态另存 `terminal/keys.bin` 和 `terminal/values.bin`，末词不回送。中途异常只保留已完成的快照。只有收齐全部快照、规划器与沙箱干净退出后，才发布根 `report.json`。`session_complete` 指请求的范围完成，`full_context` 仅表示到达 512 位。`reference_compared=false` 明确需要在外部对照，不能把运行器自身的成功标记当成独立数值验收。
- HAL 的 `--mmio hooks` 为原始模型，`audit` 给原模型增加按序外设观察，`pages` 使用固定 14 个 4 KiB 外设页的 Unicorn MMIO 映射。只把对应地址的原读写回调分派给外设区，保持原始 M7 ELF、RAM、命令、DMA、错误和时限不变。后两者在每个快照的 `cumulative.mmio` 中提供读写宽度计数、页状态和逐次访问摘要。访问摘要依次拼接小端 `<IBBI` 的地址、Unicorn 访问种类、宽度及值。普通内存访问不计入外设摘要。原始脚本和板卡归档入口不使用此选项。
- `firmware.steady` 用例覆盖非法位置范围和提示词、禁止恢复、缺失终止行、跨位置单调序号和代次、错误快照和拒绝覆盖。配置 `SIANT_H723_SUITE`、`SIANT_FW_ST_ROOT`、`SIANT_FW_UNICORN_WHEEL` 后，`firmware.steady_mmio` 额外验证两路 HAL。每路比较两种模型的四节点状态、41,028 次外设访问及页内容摘要。覆盖全 8 窗口和最末字节、128 DMA 段、重复命令、接收环回绕、HAL tick 从 0xfffffffe 跨零、1/2/4 字节读写、页外异常和无租约命令拒绝。Linux 定向 CTest 以上两项及 `firmware.resume`、`firmware.runtime` 共 4/4 通过。真实计时、抢占顺序、片外协议和物理启动仍待硬件核验。

### MMIO 观察口径与适用范围

`firmware.steady_ingress` 是独立的短审查，不改变持续运行的固件或 CPU 入口。在原始 M7 访存钩子同时观察 PC、方向、地址和宽度，检查每个请求恰好对应一个外设事务。再用实际 ELF 的 `arm-none-eabi-objdump -d` 结果核对已执行位置的操作码。Unicorn 的独占存储 STREX 路径会产生一次比较读和一次写，分别核对，不能把两次访问当成两条指令或实物周期数。寄存器的运行时地址来自 CPU 观测。此检查不证明未执行路径。

- Linux 两路独立脚本均通过。每路四节点实测 [10273, 10273, 10209, 10273] 次访问，按 PC、方向和宽度分组各 500 项。模拟 HSE 不就绪，在固定 60,000 条指令预算内未启动 UART，另核对 60 项。该负测只说明等待状态，不推断实际晶振启动时间。额外的合成 Thumb 探针对所有 14 页的首尾执行 168 次对齐访问，覆盖 1、2、4 B 读写及重叠回调顺序。
- **已知差异**。人工注入 `ldr r0,[r1]`、r1=0x52005001 时，原始审查路径记录并拒绝地址偏移 1、宽 4 的非对齐读取。Unicorn 的页映射会将其拆成偏移 0 和 4 的两次宽 4 读取。跨页未映射处也可能在触发异常前拆分。故 `pages` 下的摘要仅代表外设看到的事务。需要原始非对齐拒绝证据时应单独运行 `audit`。不将页模型用于判定任意机器码等价。
- 独立运行相同配置的 `--mmio audit` 与 `--mmio pages`，用 `python3 -I -B -S tests/firmware/port/check_steady_mmio.py --audit "$audit" --pages "$pages"` 只读比对。两份结果都须完整。它核对当前测试入口源码、运行物清单、部署限制、各快照与累计状态，逐字节比较检查点和 KV，并比较四节点按序访问摘要及所有页摘要。此项验证两种观察方式之间的一致性，模型参考另行核验。散列绑定已提供的文件，不能证明文件的作者或采集过程。
- 固定 `d9387a0`、RX2、canonical W4A8、paired、从空缓存执行位置 0，对照通过。四节点各 1,100,678、965,354、965,366、884,706 次外设事务，共 3,916,104 次。真实读回 588,288 B，SHA-256 为 `c3b1863def65ebc67567f4c50d19c22a7b2bd9d8b1797f0ed165f4354ef3e84c`。另在临时副本上修改资格、时钟、IRQ、访问摘要、执行计数、MDMA、访问总量、宽度、KV、检查点、孔径或路径标识，12 例全部拒绝。
- 较早的连续 C 原型在加入可选 MMIO 参数前启动，控制器 SHA-256 前缀为 `9b01c952`。canonical W4A8 paired 完成 512 步，共 5,115,392 个工作批次，32 次分段取证，逐位置与原 512 位 C 记录相符，全部检查点 SHA-256 为 `861bb22051ea2c24e220409e641ab4d1b48fd1e779926935f90fa008165b22e5`。正式复验需按相应版本的运行物清单核对，不将此原型归为 `d9387a0` 的执行记录。

### 原生链接记录的独立复核

在 `4b291b8` 的临时命令工程副本中，追加第二个不同地址的 `siant_diagnostic` 并同步副本的两份摘要，原 `audit-build` 仍返回预检通过。旧逻辑核验了加载字节和部分符号的首条匹配，无法排除冲突记录。测试中的 BIN、HEX 始终保持原样。

本次改动仅影响离线工具 `rehearse.inspect_bundle` 和调用它的 `audit-build`、`rehearse`、`review.py`、`memory_usage.py`。按同一工具链从已知模板独立重建命令或 RAM 自检工程。输入目录里的脚本和构建指令均不执行，原始 ELF、MAP 等摘要仍单独核验并保留。

- 对照 GNU 链接映射的记录、顺序、对象名和重复行。不同绝对路径会改变汇编调试数据长度，只归一化 `.debug_line`、`.debug_line_str` 和 `.debug_str` 行的地址与长度。
- 对照 GNU ARM ELF32 的 ELF 头、程序头、装载权限、分配节、ARM 属性和完整符号及字符串表。非装载 DWARF 内容不作跨目录等值判断，允许由此产生的文件偏移变化。该结果不证明调试行号、源路径或构建日志来自相同目录。
- Linux 跨目录重建和原有故障测试通过。额外五个副本的摘要都与各自内容匹配，重复映射段、冲突符号地址、程序段权限、代码节权限及 `fw_request` 符号地址变化均被预检拒绝。未改变固件构建身份、部署资格或 Host 放行条件。

复核命令如下。第二条使用已锁定的 Unicorn wheel。

```sh
python3 -B tests/firmware/test_rehearse.py -v
python3 -B tests/firmware/test_review.py --wheel "$wheel" ReviewTests -v
python3 -B tests/firmware/test_build.py OfflineBuild.test_relocatable_rebuild \
    OfflineBuild.test_other_board_layout OfflineBuild.test_corruption \
    OfflineBuild.test_ram_loop_build_relocation_and_profile_isolation -v
```

### CubeMX 复位向量到 HAL19 窗口读回

`firmware.ospi_reset19` 在 Linux 的两个独立隔离测试中分别验证 RX0 和 RX2，每路一颗 Cortex-M7。原有 OSPI 绑定工程保留 `no_grant`，原有 HAL19 无向量 ELF、四节点解码口、归档及生成工程均不改动。这里的命令与数据流量只经过 CPU 模型、合成 MMIO 和 C 对端，不能根据这些记录放行 Host、估计实物性能或执行烧录。

#### 装载与移交

1. 按 Linux 6.18.1 和 H7 1.13.1 套件复核并重建已生成的 H723ZE 工程。重用未修改的启动汇编、`main`、系统初始化、IRQ、MSP、ST HAL 对象以及原 HAL19 测试对象。独立的 `reset19.ld` 在 `0x08000000` 保留 179 项向量，复位代码、其余程序及 `.data` 装载源放在 `0x08080000` 及以上的模型专用地址，超出本型号 512 KiB Flash。临时链接结果仅供模型执行，结果目录只有两个 JSON。
2. 从实际向量取 MSP 和入口，在 Unicorn 中执行生成的 `Reset_Handler`、`ExitRun0Mode`、`SystemInit`、拷贝和清零循环、newlib 初始化及原 `main`。在 `__libc_init_array` 入口核对逐字读写、指令 PC 和内存内容。每路五次启动各复制 30 个 32 位字并清零 1,244 个字。确认生成工程已到达成功空循环，再由模型显式调用测试入口 `hal_prepare` 和 `hal_service`，保留 SP、HAL 句柄和寄存器。原生成代码不会自行跳转到测试入口。
3. 使用同一 CPU、SRAM 和 C 控制端执行四次复位。模型恢复 CPU 上下文与合成外设复位值，保留全部 SRAM、DDR 及对端租约。分别校验启动汇编清除的控制状态和固件绑定清除的 45,056 B 有效位图。宿主按帧重建 262,144 B AXI 池、98,304 B DTCM 池、位图、RX 环和 TX 缓冲，核对四次复位前所有字节的摘要。旧结果仍在本地内存，未重新初始化的读取返回 HAZARD。

#### 实测边界

- 每路 83 条 MCU 与控制端记录，实际串口路径接收 3,273 B，完成 53 次应答。另一次在 TX DMA 已启动且尚余 52 B 时复位，一次在 MDMA 传输中断开。RX0、RX2 的接收环回绕各经真实向量 27、29 运行一次。中断由模型按向量表调用，未模拟电气时序或完整 NVIC 仲裁。
- 未安装模型授权时，LOAD 在发出 OSPI 指令前失败。授权后通过 C 对端 PREFETCH、M7 的 LOAD 与 LOAD_ASYNC、WAIT、F32 GEMV、STORE 和对端 FLUSH，将两个 F32 读回为 `9.0`、`10.0`，小端字节为 `0000104100002041`。成功 STORE 重放 32 次，未重复提交。
- 第一次运行中复位保留 31 B 已解析前缀和 DMA 中尚未消费的 21 B，复位后单独重送尾部没有应答。旧重试返回 SEQUENCE，旧授权不沿用。异常 STORE 只搬运 7/8 B，重试不会重发，FLUSH 失败，逐字节探测 8 B 全部不可见。末次复位发生在 MDMA 已启动、尚未交付字节时，C 对端仍持有第 5 代窗口 7 的租约，拒绝 FLUSH、下一代 RESET 及结果读取。测试中没有替对端承认完成或模拟回收成功。
- 这些实验只验证隔离测试镜像和 C 对端的行为。真实供电、引脚、电气时序、物理复位保留范围、真实片选命令及授权和异常回收协议仍需独立实物与协议证据。

#### 复建

需要既有 Linux 套件、GNU Arm 工具链、锁定的 Unicorn wheel 和 bwrap。测试不启动 CubeMX。设置 `SIANT_TEST_FIRMWARE`、`SIANT_FW_ST_ROOT`、`SIANT_FW_UNICORN_WHEEL` 和 `SIANT_H723_SUITE` 后可按 CTest 名称选择。下列命令的输出目录需尚不存在，复核时只读报告并重新构建、执行与逐字节比较。

```sh
st=/home/ryan/SiANT_Sim/out/st
suite="$st/h723ze-suite-v3"
wheel=/home/ryan/SiANT_Sim/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl
set -- --st-root "$st" --suite "$suite" --wheel "$wheel"
python3 -B tests/firmware/port/test_reset19.py "$@" --output build/reset19-report
python3 -B tests/firmware/port/test_reset19.py "$@" --verify build/reset19-report
```

### 四个复位向量实例间的窗口交接与租约中断

`firmware.ospi_handoff19` 独立使用上面的 Linux 套件和复位夹具。RX0 和 RX2 各运行一次，四颗 M7 使用同一测试 ELF、各自的 SRAM、UART、OCTOSPI1 和 MDMA0。控制端、八个窗口和 DDR 由同一进程内的 C 对端维护。每次都从向量进入生成工程的 `Reset_Handler`，在成功空循环处由模型移交，沿用原测试对象，额外链接既有的 `feedback_hal19_node.c` 和 `--wrap=fw_ospi_bind`。四个测试编号只在模型内提供。启动先确认旧编号未被保留、缺少编号时绑定失败，之后才显式指定 0 至 3。每路启动五次，节点 A 额外复位一次。每次检查复制 32 个字、清零 1,244 个字及计数器与有效位复位。

#### 每路的 88 项动作

- A 做矩阵向量乘法，B、C、D 分别对上一步结果乘以 2、0.25 和 −1。每次先由生产节点 STORE，再经其控制端 FLUSH 到 DDR，下一节点通过独立窗口 PREFETCH 和 LOAD。四份 DDR 读回分别为 `[9,10]`、`[18,20]`、`[4.5,5]`、`[-4.5,-5]`。三次交接中，错误所有者的 FLUSH 都被拒绝。发布前逐字节读共 24 次和整段读共 3 次均为 HAZARD，发布后重放旧序号仍得到缓存的拒绝，新序号才可读。
- B 预取已提交的 A 结果，合法的 52 B LOAD 帧在 B 的 RX 环偏移 240 处等候。随后 A 将 `[27,30]` 搬入窗口 2 的第 2 代。最后 8 B 搬完且 MDMA 和 OSPI 通道均停稳后，在 C 对端收到 release 之前中断 A。仅重置 A 的 CPU 和合成寄存器，保留 A 的 SRAM 和 C 对端的旧租约，核对 B、C、D 的 PC 与 SRAM 均未改变。
- B 不再补发任何 UART 字节，直接消费原先在途的帧。三次 probe 均成功，acquire 返回 BUSY，B 回应 IO 错误 14、明细 6，旧输入字节仍在，对应有效位已清除。A 返回 IDLE，拒绝旧序号。C 对端拒绝另外三个节点编号发起的释放尝试、四处检查点读回和 11 次 Host 操作，含重试、FLUSH、PREFETCH 和八个端点换代。最终记录为 10 段、9 次提交、40 B STORE、32 B FLUSH。未代填成功应答或强制释放。
- 在第二个独立的 C 集群中，A 正常完成 STORE，B 的同一请求延迟到重试时执行。正常前缀、完整应答与首次读回逐字节匹配，之前被阻断的 11 个请求均成功，A 的替换值经 FLUSH 可读。此对照使用宿主 C MCU 端点。M7 的预期值与应答由隔离外的校验器计算，另行复算每颗 M7 的本地池、有效位、收发缓冲和有序传输摘要。

中断位置和中断顺序由模型指定。以上是合成对端的租约与可见性检查，不能证明物理节点身份、异步并发时序、总线仲裁、断电行为、旧租约超时回收或恢复放行。销毁测试进程即结束该故障场景。仍无实物访问、部署权限或可烧录输出。

#### 复建与反例

沿用上节设置的 `st`、`suite`、`wheel` 变量。只写入新的结果目录，两个 JSON 中保留请求、回复、传输、资源、启动和故障证据。

```sh
set -- --st-root "$st" --suite "$suite" --wheel "$wheel"
python3 -B tests/firmware/port/test_handoff19.py "$@" --output build/handoff19-report
python3 -B tests/firmware/port/test_handoff19.py "$@" --verify build/handoff19-report
```

在 Linux 试验目录分别改动两路的引导、节点、报文、缓冲、有效位、MDMA 位置、提交、对照结果及租约状态等，每路 36 项均被外层校验拒绝。另在副本上把最后一段搬运字节从 8 改为 7 并同步总表摘要，完整重建仍拒绝该副本。

### HAL19 分段续跑的可选 MMIO 观察

原有 `resume_hal19.py`、`resume_entry.py` 与历史 hooks 报告保持不变。独立入口 `resume_mmio.py` 只接受 HAL、RX0 或 RX2 及显式的 `--mmio audit` 或 `--mmio pages`。同名 Python 模块提供 `prepared(..., mode="hal", mmio="pages")` 和 `prepared(..., mode="hal", mmio="audit")`。每次调用均从头构造四个独立 M7，复用同一批已核验的 Linux 生成对象，保留原解码控制器、隔离、每次 CPU 调用的守护和每段 600 × 位置数的秒数上限。装载权重、恢复历史和解码均占用这份总预算。恢复和单位置另各有 600 秒上限，最迟仍在总截止时刻终止。

- `audit` 用原有寄存器钩子执行，并记录实际访问。`pages` 用 `d9387a0` 的 `steady_mmio.py` 按外设页派发到相同回调，保留原固件指令、MMIO 宽度计数、按序值摘要与末态页摘要。适用范围限于本测试程序观测到的对齐访问。非对齐访问可能被 Unicorn 拆开，见 `firmware.steady_ingress`。两者都不适用于估计实物周期。
- 原 `siant-fw-resume-v1` 报告新增顶层 `mmio`，只有 `mode`、`nodes`、`runtime_files` 三项。四行 `nodes` 按编号排列，包含 `counts`、`accesses`、`page_state_sha256` 和 `guest_trace_sha256`。观察覆盖启动、恢复和解码。原 `observations.mmio` 仍为 `synthetic`。
- 原 `runtime_sha256` 仍取全部静态运行文件相对路径与 SHA-256 映射的规范 JSON 摘要，清单存入 `mmio.runtime_files`。与原入口相比，`fixtures/firmware_feedback.py` 存放新适配器 `resume_mmio_entry.py`，另存原始 `fixtures/resume_entry.py`、`fixtures/steady_mmio.py` 以及只含 ASCII 模式名和一个换行的 `fixtures/mmio.txt`。动态配置和输入 KV 不在静态清单中，由原输入报告约束。每一种模式单独建档。复核时需独立指定所用模式和运行物，不能把不同模式的片段拼成同一条执行记录。
- 仍是无向量的 HAL19 测试 ELF。分段从已有 KV 输入恢复，连续 512 位置试验由 `steady_hal19.py` 从空缓存另行执行。

以下例子沿用前文 Linux 变量。需指定已审核的 `siant-fw-resume-plan`、锁定权重清单、输入目录及从独立来源取得的元数据摘要，输出目录必须尚不存在。

```sh
python3 -I -B -S tests/firmware/port/resume_mmio.py \
    --planner "$planner" --manifest "$manifest" --input "$seed" --metadata-sha256 "$seed_sha" \
    --mode hal --rx 0 --schedule paired --steps 1 --mmio pages \
    --st-root "$st" --suite "$suite" --wheel "$wheel" --output build/resume-pages-sample
```

#### 本轮样本和限制

- 从空 KV 开始，canonical W4A8、paired、RX0、pages 完成位置 0。9,586 个解码批次，23,707 段 MDMA，四节点共 3,916,104 次外设事务。588,288 B 读回、下一份 KV、元数据与原 hooks 及 C 档案逐字节相同。检查点摘要为 `c3b1863def65ebc67567f4c50d19c22a7b2bd9d8b1797f0ed165f4354ef3e84c`。按 45 项静态文件重算出 pages 身份 `e30a5f34ec0477a46bc855de6907e988b3f039dcaecba5f080c0ef6b8435d13b`。单独比对后确认与旧 hooks 报告的差别仅为新增观察字段及运行文件摘要。
- 另在临时目录用同一 RX0 ELF、F32 权重和计划器执行位置 0 的首层。paired 有 526 个工作批次，pipeline 有 716 个。含 GEMV 的批次分别占原路径帧循环时间的约 93% 和 91%。同一核上，paired 的 hooks、audit、pages 帧循环实测 22.39、28.02、17.81 秒，pipeline 分别为 25.81、31.72、21.03 秒。各调度内的完整应答、HAL 和 MDMA 记录相同，audit 与 pages 的 458,957 和 476,959 次外设访问按序摘要及末态页一致。11 个检查点共 13,056 B，与 Full 首层原始读回相同。
- 首层测量不含编译、权重装载、历史恢复或后续 29 层和输出头，不计为整个 F32 位置的证明，也不能据此外推出长上下文的超时余量。若原路线超时，应保留失败记录，在新目录用明确的运行文件和模式从该组第一段重新执行。

### 从复位向量执行四节点 W4A8 解码

`tests/firmware/port/test_vector_feedback.py` 在 Linux 复建归档中的两路 H723ZE OSPI 工程，沿用 `cba79d8` 的两份四节点测试 ELF 和向量布局，逐路核对文件摘要。四个 Cortex-M7 CPU 实例各用独立 SRAM、外设状态和同一路 RX 配置。手工读取向量表的初始栈指针和复位地址后执行生成工程的 `Reset_Handler`，逐字观察从 Flash 装入的 32 个初始化字和清零的 1,244 个字，再核对时钟、引脚、DMA、NVIC 和 HAL 初始化顺序。CPU 运行到生成的 main 成功空循环后，由模型显式移交给独立服务。身份来自测试链接器包裹，未编号时先验证绑定失败。

- 真实执行向量指向的 SysTick、USART3、RX DMA、TX DMA 处理程序。到达时机和被中断上下文由模型控制。OSPI 和 MDMA 使用前台调用 HAL 处理函数，未安装相应向量中断。每节点核对内核调用、串口 IRQ、DMA 环回、授权、提交和分段计数。
- 先向四对 MCU 与控制端发完八次 REPORT，再依次发送八次 RESET。此时 OSPI 仍无授权。确认四节点均已就绪且无在途租约后，通过独立测试钩子接入 C 窗口租约和 DDR。实际指令经 HAL 串口处理，OSPI1 使用 19 位线性孔径、24 位命令地址与 MDMA0。每段最多 4,096 B，核对授权代次、方向、窗口地址与实际 AXI 字节。输出必须 STORE、FLUSH 且集群空闲后才能采样，主机不向本地池直写权重或中间结果。
- Tiny 使用新启动的 `siant-feedback-engine`，每次只送当前输入。控制器按本次 DDR 实读 logits 在宿主选择最高分，平分取最小 ID。C++ 同步计算的期望字节只用于逐条比较。另起四个宿主 C 端点复算每个请求与读回，再在隔离外核对历史 `b5ea543` 的 host 摘要和无缓存 Python 参考。每路另起三套同样入口的四节点会话，分别不给予授权、将窗口探测代次加一、在首段少传一个字节。检查首个 LOAD 批次的原始错误帧、重发缓存、池和有效位、无提交与无 FLUSH。
- SmolLM2 沿用只生成指令的 `siant-fw-resume-plan`，加载锁定的 canonical W4A8 镜像，空 KV 进入位置 0，不恢复历史帧。比较 M7 与独立 C 的请求、应答、流量、KV 和全部检查点，在隔离外核对原 Full 档案首位置摘要。该样例只包含一轮预填充。

本轮使用 Linux x86-64、Python 3.10.12、bubblewrap 0.6.1、CMake 3.22.1、Ninja 1.10.1、宿主 GCC/G++ 11.4.0、GNU Arm Embedded GCC 10.3.1 和 ARM binutils 2.38。生成来源为 Linux CubeMX 6.18.1 与 STM32CubeH7 1.13.1。只接受锁定的 Unicorn wheel 和两份已复核的私有 ARM ELF 摘要。宿主文件格式检查不能认证陌生程序，仅传入由可信源码编译的 Linux 测试程序。下列命令假定 `root` 指向存放现有离线资产的仓库，编译和调用在可信源码树根目录进行。无需启动 CubeMX。每个 RX 使用独立的只读运行文件和 bwrap 隔离，运行预算 600 s，每批计算仍沿用原 5 s 守护。

```sh
st="$root/out/st"
suite="$st/h723ze-suite-v3"
wheel="$root/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
manifest="$root/out/models/93efa2f097d5/w4a8/manifest.json"
b=build/vector-feedback
cmake -S . -B "$b" -G Ninja -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release \
    -DSIANT_TEST_FIRMWARE=ON -DSIANT_FW_ST_ROOT="$st" -DSIANT_H723_SUITE="$suite" \
    -DSIANT_FW_UNICORN_WHEEL="$wheel"
cmake --build "$b" --target siant-feedback-engine siant-fw-resume-plan --parallel 1
ctest --test-dir "$b" -R '^firmware\.vector_feedback19$' --output-on-failure
entry=tests/firmware/port/test_vector_feedback.py
python3 -I -B -S "$entry" --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --engine "$b/bin/siant-feedback-engine" --output "$b/tiny"
python3 -I -B -S "$entry" --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --planner "$b/bin/siant-fw-resume-plan" --manifest "$manifest" --rx 0 --output "$b/first-rx0"
python3 -I -B -S "$entry" --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --planner "$b/bin/siant-fw-resume-plan" --manifest "$manifest" --rx 2 --output "$b/first-rx2"
```

输出使用新目录。`summary.json` 保留逐路摘要，`evidence.json` 保留运行文件散列、ELF 对象、启动、总线与控制器证据，`checkpoints.bin` 仅存各路共同的原始小端 F32 读回。将相同命令的 `--output` 换为 `--verify` 可重新构建、执行并逐字节比较三件文件。CTest 只注册 Tiny 双路。SmolLM2 独立选择 `--rx 0` 或 `--rx 2`。

同一报告的复验需要相同源码、编译产物、wheel 和相同归档内容。可换用新的临时构建目录。同一配置重新生成的时间日志、归档总表或工具链变化仍可能改变证据。换用新来源时请在新目录单独核验，勿替换现有散列。输出保留 ELF 及对象文件摘要，临时可执行文件随私有构建目录销毁，不发布镜像。

#### 本轮离线结果和实板边界

- Tiny Dense 的两路独立解码均从 `[2,5,7]` 产生 `[7,18,18]`，末个 token 未再回送。每路共 734 个 MCU 帧（含启动）、1,282 次提交与 1,282 个 MDMA 段。四个节点分别调用 `fw_kernel` 381、311、235、235 次。95 次读回共 8,960 B，SHA-256 为 `f2edec30a325ba8e3853c3ebc4557bc47d8a8fba2845d842dc0ef9f353c22720`。M7 与宿主 C 逐字节一致，无缓存 Python 核对 2,240 个数的最大绝对误差约为 `5.96e-8`。额外对照 `ca7983f/hal-feedback` 中同配置的无向量运行，旧节点字段仅初始化序列有差异。
- 每路负例分别收到错误码与细节 `(14,3)`、`(11,0)`、`(14,4)`。前两者未发出 OSPI 命令，短传输实际移动 31/32 B。三者均无提交、无输出发布。本轮另在两路报告内存副本分别注入 12 种错误，覆盖读回、生成 ID、授权、提交、复位地址、内核执行次数、IRQ 次数、向量、设备孔径、启动和部署标志，24 例均被拒绝。
- SmolLM2 RX0 的输入为 `504`，最高分 ID 是 `3427`。本例只送入五个提示 token 中的第一个，生成列表为空。执行 9,586 个工作批次，包含 3,057 个 MCU 帧，另有 8 个 MCU 启动帧，5,385 次提交，23,707 个 MDMA 段。四个节点分别执行 2,207、2,025、2,025、1,785 次内核调用。与同一 RX0 无向量分段记录的请求、应答、KV 及传输摘要相同。333 次读回共 588,288 B，与 `accept-0aaad35-20261227/review/streams/canonical-w4a8/reference.bin` 的前 588,288 B 逐字节相同，摘要为 `c3b1863def65ebc67567f4c50d19c22a7b2bd9d8b1797f0ed165f4354ef3e84c`。

程序与数据初值从 `0x08080000` 起装载，已经超出 H723ZE 的 512 KiB Flash。只有向量表位于真实 Flash 地址范围。四个 CPU 实例在单机顺序推进，保留每个实例的状态。本测试可核对复位代码、既有处理程序、测试服务、窗口传输与内核解码之间的软件行为。授权只在合成模型内成立。实物仍需确定 PCB、真实窗口对端和授权协议、上电与复位、片上存储及缓存策略、中断抢占、DMA 一致性、信号质量与时序预算。本轮未测板上诊断、吞吐或周期，不授予接入 Host 或部署资格。

本轮 Linux 定向测试 `firmware.vector_feedback19` 通过 1/1。新临时目录再次执行 Tiny 双路 `--verify`，三件输出逐字节相同。重复写入已有目录和 Tiny 单独指定 RX 的参数组合均被拒绝。本提交执行了 SmolLM2 RX0 首位置，RX2 复现命令供独立验收。未在该向量入口执行长序列、其他精度或整个仓库的全量测试。

### H723ZE 片内地址与资源审计

`tests/firmware/port/test_limit19.py` 只用于 Linux 隔离 CPU 实验。以 `6aa8be4` 的向量测试为对照，先在临时目录从两份已核验的 CubeMX 原工程重建对象，核实前一版 ELF、生成对象、身份包装及 C 端点，再用独立的 `limit19.ld` 重排同一组对象。旧版将代码和数据初值放在 `0x08080000` 以外是隔离选择。两份 ELF 都能以原有池、完整处理程序和原有计算内核放入 xE 地址范围。

#### 单颗 MCU 的链接预算

区间左闭右开。数字均为字节，四颗 MCU 各自拥有一份。D1 使用 64 KiB ITCM 与 320 KiB AXI 的实验分区。未把其余 SRAM 或 ITCM 折合成可用张量池。

| 区域 | 地址区间 | 已占或保留 | 尾部剩余 |
|---|---|---:|---:|
| 向量槽 | `0x08000000..0x08000400` | 716 | 308 |
| 其余 Flash | `0x08000400..0x08080000` | 41,256 代码和只读数据，128 初始化源 | 481,880 |
| DTCM 工作池 | `0x20000000..0x20018000` | 98,304 | 0 |
| DTCM 系统区 | `0x20018000..0x2001c000` | 128 数据，4,976 BSS | 11,280 |
| DTCM 栈 | `0x2001c000..0x20020000` | 16,384 | 0 |
| AXI | `0x24000000..0x24050000` | 262,144 工作池，12,288 与 32,768 有效位图 | 20,480 |
| SRAM2 | `0x30004000..0x30008000` | RX 2,048，TX 64 | 14,272 |

三段非空 PT_LOAD 的物理数据共 42,100 B，包含 GNU 链接图中 25 B 代码区填充和 6 B 数据区填充。计入向量槽空洞，Flash 高水位为 42,408 B。最末四字节留给 Unicorn 返回点，可继续使用的连续尾部为 481,876 B。栈、池和 DMA 区均为 NOBITS。没有为实板引导器、持久参数或其他保留扇区作分配，实际部署仍需单独核定应用分区。

- ELF32 的入口为 `0x080058ed`，向量基址为 `0x08000000`，初始 MSP 为 `0x20020000`。逐个核对 179 个向量字、关键符号、各段权限、地址和 MAP。三个非空段分别为向量只读、代码可执行只读和 DTCM 初始化数据读写。模型只在 512 KiB Flash 内按 LMA 装入原始载荷，空白处填 `0xff`，不预装 RAM。生成的复位程序把 `[0x0800a528,0x0800a5a8)` 的 32 字复制到 `0x20018000`，再从 `0x20018080` 起清零 1,244 字，到 `0x200193f0` 为止。逐次核对读写地址和执行位置。
- 每路七个地址区各用同一组对象重新链接，额外填充本区空余量再加 1 B，必须收到 GNU ld 指定区域恰好溢出 1 B 的错误。另一个反例只占用模型返回点，必须触发独立的返回点冲突检查。12 个私有 ELF 字节扰动和 2 个 MAP 扰动必须分别被拒绝。测试后不保留修改过的 ELF。
- Tiny 追踪预留栈的全部 CPU 存储。四节点均观察到最深 1,868 B 的写入，位于 HAL 的 `MDMA_SetConfig`。每路记录存储次数分别为 2,400,481、1,696,474、1,218,198、1,218,203。SmolLM2 为遵守原 600 s 看门狗，只追踪深度至少 1,864 B 的存储，同时核对关键调用的 SP 和最终栈字节水印。DTCM 系统余量、AXI 及 DMA 尾部均设访问守护和末态校验。中断按受控次序调用，不模拟物理异常入栈和任意抢占，不能把观察值当作最坏深度。
- 本轮 SmolLM2 canonical W4A8 paired RX0 从空 KV 运行输入 `504` 的首个预填充位置，333 次读回共 588,288 B，与 `6aa8be4` 和原 Full 前缀逐字节相同。最高分 ID 为 `3427`，次高为 `13936`。四颗 CPU 的观察最深栈写入均为 1,892 B，最深改写字节与该地址一致。
- 输出对照从旧版结果中分离每路的 ELF 身份、IRQ、处理程序地址和新增内存观测。复位入口、启动存储指令和空循环位置按真实代码起点换算偏移，原始二进制检查点不做任何变换。两路 Tiny 直接比对 `6aa8be4` 各 8,960 B 通过，生成均为 `[7,18,18]`。

#### 独立复建

沿用前节的 Linux 工具、配置变量和两份可信宿主程序。新测试接受 `--reference`，只在隔离 CPU 返回后从外部读取原始 `checkpoints.bin`。省略此项仍核对前一版的读回及执行摘要。报告为 `summary.json`、`evidence.json` 和 `checkpoints.bin`，原参数下将 `--output` 改为 `--verify` 可重新计算全部三件文件。使用新目录保留历史证据。

```sh
entry=tests/firmware/port/test_limit19.py
ctest --test-dir "$b" -R '^firmware\.limit19$' --output-on-failure
python3 -I -B -S "$entry" --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --engine "$b/bin/siant-feedback-engine" --reference "$b/tiny/checkpoints.bin" --output "$b/limit-tiny"
python3 -I -B -S "$entry" --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --planner "$b/bin/siant-fw-resume-plan" --manifest "$manifest" --rx 0 \
    --reference "$b/first-rx0/checkpoints.bin" --output "$b/limit-first-rx0"
```

复用原厂商归档校验。片内测试 ELF 和 MAP 仅在私有临时目录中生成，退出清理，未对该 ELF 作 BIN 或 HEX 转换。生成的 main 仍到达原空循环，转入测试服务由模型显式完成。逻辑编号、OSPI 对端、窗口授权与中断投递均由测试环境提供。即使位置和容量都符合合同，仍无可部署镜像、物理协议、实板运行或 Host 放行资格。

Linux 定向 CTest `firmware.limit19` 通过 1/1。另以 CLI 执行 Tiny 双 RX 和 SmolLM2 首位置 RX0 并核对原文件。本轮没有在片内入口上运行实模 RX2、其他精度或长序列。两份严格链接的测试 ELF SHA-256 分别为 `7af949e9187fec13d420fdb7b8ea17ef4c2f1ec195835fc85ef7f6fd6f79e818` 和 `da2e6d60924b3ba16da3c92ba5bbab45a06a36b32a08af1de638e3210e0d9757`。

### 从复位程序自行进入测试服务

`tests/firmware/port/test_auto19.py` 沿用 `d40dd2a` 的 H723ZE 片内布局。每个有效实例从向量表读取初始 MSP 和 Reset_Handler，一次连续执行到 `board_receive`。启动阶段不再由模型从空循环重设 PC、LR 或直接调用 `hal_prepare`、`hal_service`。后续 IRQ 仍由模型依向量表手工投递，不含物理异常压栈、抢占时序和抖动。

- 重建前一版 Linux 厂商归档后，只在私有临时目录另存 `Src/main.c`。先用限定编译选项将未修改源码编译一次，与已有的 `main.c.obj` 逐字节比对。RX0 和 RX2 副本都只在 `MX_USART3_UART_Init()` 之后、唯一空白 `USER CODE BEGIN 2` 区内的零基偏移 2,851 处插入 56 B，位于第 105 行。内容为测试函数声明和调用，保留 CRLF。核对插入前后所有字节。重复、缺失或改错锚点，重复调用，改动前缀或后缀六种扰动都必须失败。
- 报告中的 `routes[].audit.insertion` 记录原文、前缀、后缀、副本和两个新对象的摘要以及插入文本。另列原对象清单、临时链接对象清单、身份包装对象和启动 ELF 身份。启动汇编、HAL、控制台、解释器、计算内核和链接脚本沿用原件。测试中的 `main` 包含上述调用，原始 CubeMX 工程本身未作改动。
- 链接时解码复位程序及服务调用点的 Thumb-2 BL 指令。执行时比对 `main` 与后续七次调用的目标地址和 LR，同时核对七次调用处的栈对齐。首次绑定故意使用未分配编号，须失败。随后 M7 执行的测试函数写 `requested_node`，包装器成功调用 `fw_ospi_bind` 后再写 `bound_node`。模型分别记录写入指令地址、值与调用顺序。未经身份分配的实例不得产生任一次写入。
- 身份只来自隔离模型为测试变量提供的五个 32 位数，分别表示模拟槽位和固定的四槽编号表。默认值全部是 `0xffffffff`。Tiny 在每个 RX 都单独测试原始默认值、非法槽位、超界编号、编号重复和排列错位。五者依次产生状态 1 至 5，返回生成的空循环，未开始服务或数据搬运。这项检查只确保本地表与测试约定相符，不提供实物发现、可信身份或防止不同实体冒用同一槽位的能力。
- 有效身份与总线授权分开。四节点和四个控制端的 16 个启动帧完成后才由既有模型显式授权。Tiny 对无授权、旧租约、短传输分别要求错误码与 detail 为 `14/3`、`11/0`、`14/4`，重复应答必须完全相同，测试中不得提交任何失败传输。

#### 运行范围和预算

两路在原片内布局上增加测试函数、调用和状态变量。`.text` 为 41,440 B，初始化数组合计 8 B，复制数据 148 B，清零区 4,980 B。加上 716 B 向量，Flash 有效载荷为 42,312 B，计入空洞的高水位为 42,620 B，扣除模型末尾 4 B 后可用尾部为 481,664 B。DTCM 系统余量 11,256 B。未改动 16 KiB 栈、AXI 和 DTCM 张量池、位图或 DMA 分区。新增 20 B 初始化变量和 4 B 零初始化变量。沿用 ELF、MAP 和 CPU 地址守护。另用同一组测试对象和早期外置代码布局创建一次临时重定位对照，只用于校验向量、加载段和符号。CPU 只装入片内地址测试 ELF。

成功路径使用向量 PC `0x080058f1`，`main` 调用测试函数的位置为 `0x080006d0`，测试入口为 `0x0800705c`。编号写入位于 `0x080070ee` 和 `0x0800703e`，首次进入 `board_receive` 的地址是 `0x08005e60`。身份无效时返回 `0x080006d4` 空循环。地址对应本节限定编译器及代码版本。

Tiny Dense W4A8 paired 在 RX0 和 RX2 各从空 KV 启动。每路有 734 个 MCU 帧、1,282 次提交与 1,282 个 DMA 分段。四个节点分别执行 381、311、235、235 次计算内核。五个位置读回 8,960 B，均与 `6aa8be4`、`d40dd2a` 和现场运行的 C 端点逐字节相同，贪心输出为 `[7,18,18]`。新增调用保留了测试入口的栈帧，观测到的最深写入从 1,868 B 增至 1,892 B。每个 RX 使用各自的 ELF、IRQ 及资源摘要。跨版本对比把启动、身份、IRQ、内存观测、镜像及串口资源从公共摘要中分离，逐项单独核对。

SmolLM2 canonical W4A8 paired 在 RX0 从空 KV 运行输入 `504` 的首个预填充位置。四节点接收 3,065 个 MCU 帧，完成 5,385 次提交、23,707 个 DMA 分段，分别执行 2,207、2,025、2,025、1,785 次计算内核。333 次读回共 588,288 B，与现场 C 端点、两版向量测试和 Full 的首位置逐字节相同。最高分 ID 为 `3427`，次高为 `13936`。四节点在深度至少 1,864 B 的存储追踪中均观察到最深 1,916 B，实际改写水印相同。仅覆盖首个位置，未验证该新入口下的长上下文。

#### 复核方法

使用前述 Linux 工具链和同样的归档、Unicorn wheel 及宿主程序。只对测试 ELF 运行指令级仿真。测试 ELF、控制副本、临时修改过的源文件和 MAP 在私有临时目录内，退出后清理。原始工程在测试中只读，结果目录只产生摘要、证据和浮点检查点三件文件。使用同一组参数改为 `--verify` 可复建核对。SmolLM2 可将下例 `--rx 0` 改为 `--rx 2`，输出到另一新目录。

```sh
entry=tests/firmware/port/test_auto19.py
ctest --test-dir "$b" -R '^firmware\.auto19$' --output-on-failure
python3 -I -B -S "$entry" --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --engine "$b/bin/siant-feedback-engine" --reference "$b/tiny/checkpoints.bin" --output "$b/auto-tiny"
python3 -I -B -S "$entry" --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --planner "$b/bin/siant-fw-resume-plan" --manifest "$manifest" --rx 0 \
    --reference "$b/first-rx0/checkpoints.bin" --output "$b/auto-first-rx0"
```

该入口验证生成程序能通过测试函数进入计算服务。输入编号、串口流量、OSPI 对端和窗口授权仍由模拟器提供。默认拒绝路径没有真实板级身份源或授权方式。物理链路与时序、缓存一致性、带宽、异常栈上界、实际供电和时钟均未得到实测确认，不具备部署或 Host 放行资格。

### 可选实验，合并 W4A8 投影权重搬运

`tests/firmware/port/test_packed19.py` 只接受 `97d53fd` 的独立测试引擎、canonical W4A8 映像、paired 双窗口和 stream 归一化模式。普通生成、分段恢复和稳态入口不使用该计划。每次指定一个 RX，在独立 Linux 命名空间中由四个 M7 模型按 `5fe02d5` 的复位、初始化和服务入口执行。两路各自的测试 ELF、UART、IRQ、容量和超时约束与原版相同。实验通过独立的宿主程序产生新指令序列，原固件保持不变。

每次从空 KV 开始，向调度程序发送 `prefill 504` 和 `stop`。对宿主 C 端点及四节点 M7 分别启动全新的调度进程和工作目录，逐次核对完整请求、实际应答和检查点。外部原始检查点文件不进入隔离目录。窗口授权和故障注入沿用合成环境，不模拟真实硬件时序。

#### 第一位置的实际工作量

两列均使用同一份模型输入。工作批次与工作指令均不计初始 REPORT、RESET。串口总量只统计四个 MCU 的实际收发，计入建链的 832 B，不含控制端。

| 量 | 普通 paired | 实验合并 |
|---|---:|---:|
| 含控制端的工作批次 | 9,586 | 8,386 |
| MCU 工作批次 | 3,057 | 2,577 |
| MCU 工作指令 | 15,647 | 13,723 |
| 同步 LOAD | 2,021 | 2,505 |
| 异步 LOAD 和 WAIT，各自 | 2,220 | 1,016 |
| 计算内核调用 | 8,042 | 8,042 |
| 搬运提交数 | 5,385 | 4,665 |
| MDMA 分段 | 23,707 | 23,707 |
| 读入 AXI 的字节 | 84,879,172 | 84,879,172 |
| 从 AXI 写回的字节 | 1,468,416 | 1,468,416 |
| 串口双向字节 | 721,640 | 625,512 |

减少 480 个 MCU 工作批次和 1,924 条指令。按请求固有开销 20 B、实际应答 52 B、每条指令 32 B，串口共减少 `480 × 72 + 1,924 × 32 = 96,128 B`。没有减少计算内核调用次数或所传的权重字节，不能据此推算实物加速。两路的 333 次检查点读回共 588,288 B，逐字节匹配原始首位置。最高分 ID 为 `3427`，次高为 `13936`。本实验未沿该入口执行后续位置。

另从本次检查点按层提取 KV。每层长度 13,056 B，从层内偏移 4,608 B 开始连续取三个 KV 头共 1,536 B，逐头按 K、V 排列。第一位置的 46,080 B 合计 SHA-256 为 `f64e8bca3e332f4cb6c2566ab41766864ceb60ccb64bdec8c101fb7647a1ace8`。检查点、logits、KV、工作请求及应答摘要均可单独对照同一测试计划生成的 Full 仿真首行。

#### 源区间、目标地址与可见性

- 对每条成功的 PREFETCH 记录节点、窗口、代次和 DDR 区间，依次关联 MCU 的 LOAD 或 LOAD_ASYNC、实际租约、OCTOSPI 地址与 MDMA 目标。每次搬运按寄存器中的分段宽度和地址核对，在 CPU 模型的 AXI 区读取刚到达的字节。结果中的 `result.arm.observations.loads` 保存每次完整载入的源区间、目标和摘要，字段次序见 `load_fields`。
- 3,521 次载入中有 2,343 次来自模型映像，在隔离区外按 manifest 重新计算每次载入的字节摘要。共读 82,355,524 B。检查全部区间起止点的覆盖次数，恰好完整覆盖 82,354,944 B 的映像，并额外读取词元 504 的 576 B 嵌入和 4 B 尺度。其他 2,523,648 B 由模型外的 DDR 对象提供。
- 独立按清单展开 30 层的 Q、O、Gate、Up、Down 共 150 张矩阵，逐个检查 1,080 个不重叠区间，合计 49,766,400 B。每个节点有 270 次。每份 Q 或 O 分片一次读取 144 行，Gate 或 Up 依次读取 226、226、226、90 行，Down 依次读取 42、42、60 行。目标在两个 65,088 B 槽之间交替。四节点的首个 Q 分片皆为 41,472 B，按十段 4,096 B 和末段 512 B 核对实际地址及摘要。
- 各节点的 `start_packets` 中有 121 帧采用 `LOAD X`、`LOAD W`、`QUANTIZE` 顺序。其中 120 帧来自 30 层投影，另 1 帧是 `lm_head`。最后一项仍然使用 I8，只有开头的 `LOAD_ASYNC W` 和配对 WAIT 改为同步 `LOAD W`，没有合并该张量的相邻权重片段。
- 另一次全新启动在节点 0、序号 5 的合并帧中，将第二条指令的最后一段缩短为 511 B。AXI 中已到达的 41,471 B 与原权重前缀相同。末字节的权重值是 `0xcf`，实际仍保留初始值 `0x6b`。该区全部 41,472 个有效位均为零。该指令没有提交，后续 QUANTIZE 不执行，旧票据不能再用。错误码、指令下标、完成数和详情依次为 `14/1/1/4`。相同请求重发一次，响应逐字节相同，计算池、有效位、提交计数和外设搬运计数不变。接收环按当前位置写入本次重发的 116 B，逐字节核对新内容。

#### 显式运行

依赖前文的 Linux 工具和 `test_auto19.py` 首位置报告。需在包含 `97d53fd` 的源码中单独构建 `siant-packed-feedback`。只接受已核对的 Release 构建，记录实际引擎的 SHA-256 和构建类型。Unix Makefiles 与 Ninja 的对象链接顺序不同，复核某份报告时沿用生成该报告的引擎。推荐将下述目录设在私有构建区，使用同一套源代码版本及编译器。

```sh
cmake -S . -B "$packed_build" -G 'Unix Makefiles' -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build "$packed_build" --target siant-packed-feedback --parallel 1
for rx in 0 2; do
  python3 -I -B -S tests/firmware/port/test_packed19.py \
    --st-root "$st" --suite "$suite" --wheel "$wheel" --manifest "$manifest" \
    --packed-feedback "$packed_build/bin/siant-packed-feedback" --rx "$rx" \
    --reference "$b/auto-first-rx0/checkpoints.bin" --output "$b/packed-rx$rx"
done
```

每个 RX 单独输出 `summary.json`、`evidence.json` 和 `checkpoints.bin`。将 `--output` 改为 `--verify` 重新执行并核对三份文件。该独立实验不注册为默认 CTest，不发布测试镜像，未获得实物验证、物理接口授权或部署资格。

#### 加强计划核对后的独立复验

仿真侧 `046e563` 在执行前核对节点、阶段依赖、DDR 来源、权重片段与写回目标。Linux 端使用独立入口 `tests/firmware/port/test_packed19_v2.py`，只接受这版的 Release 测试引擎。旧入口继续只接受 `97d53fd`。两者均需显式指定引擎和未合并方案的首位置读回文件。

在含计划核对提交 `046e563` 和此独立入口的检出目录，用全新构建目录重建测试程序。环境变量、参考文件和 Linux 工具版本同前。下列两个输出目录必须尚不存在。

```sh
cmake -S . -B "$checked_build" -G 'Unix Makefiles' -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build "$checked_build" --target siant-packed-feedback --parallel 1
for rx in 0 2; do
  python3 -I -B -S tests/firmware/port/test_packed19_v2.py \
    --st-root "$st" --suite "$suite" --wheel "$wheel" --manifest "$manifest" \
    --packed-feedback "$checked_build/bin/siant-packed-feedback" --rx "$rx" \
    --reference "$b/auto-first-rx0/checkpoints.bin" --output "$b/packed-v2-rx$rx"
done
```

- 每个 RX 用相同的四个 CPU 模型从复位向量启动。隔离环境有 47 个文件，逐个核对新版引擎、运行配置和入口。将复用的 `fixtures/packed19_entry.py` 对应至原入口名，其余 44 个文件组成的路径到摘要映射必须与同 RX 的 `778ce00` 对照相同。原方案的检查点、旧实验报告和对照摘要均留在隔离环境外。
- `summary.json` 和 `evidence.json` 同时记录 `plan_revision`、`engine_build` 和 `v1_control`。对照中 `inputs_sha256` 是上述 44 项的路径到 SHA-256 映射的摘要，`audit_sha256`、`result_sha256`、`coverage_sha256` 分别覆盖原始链接及启动审查、全部运行观察与故障记录、独立算出的载入覆盖。计算时采用 `json.dumps(value, sort_keys=True, indent=2, allow_nan=False)` 末尾加一个换行的 UTF-8 编码。嵌套的 `v1_control.evidence_sha256` 标识当时的 Unix Makefiles 对照文件。顶层 `summary.json` 的 `evidence_sha256` 标识本次实际生成的报告。
- 将 `--output` 改为 `--verify` 时须指定原路由和同一份引擎。复核将重新执行并比较所有输出文件。已确认的两种链接顺序分别记录为 `unix_makefiles`、`ninja`。跨版本、跨 RX、跨引擎摘要的报告均不能互相替代。

两路在新计划核对下仍逐字节读回相同的 588,288 B。另用 Full 仿真档案的首位置比较请求、应答、KV、logits、检查点和计数，共 17 项相符。两路各自的 3,521 条载入记录、首张权重末片短 1 B 的响应和重发行为也与 V1 一致。范围仍限于单次 `prefill 504`，不证明四核 M7 运行了完整 512 位置。该实验使用模拟授权和外设，未验证实物时延或外部协议，不提供固件包。

### 从 CubeMX 生成的 main 连续完成 SmolLM2 贪心解码

`tests/firmware/port/test_chain19.py` 复用 `5fe02d5` 的片内测试 ELF 和启动检查。原始 CubeMX 文件只读，临时副本仍在原位置插入 56 B 的 `fixture_start` 调用。四颗模拟 M7 各从向量表、初始化汇编、HAL 和该调用进入服务。启动后同一组 CPU、同一份 C 控制端、DDR 与模拟授权在七个位置间连续保持。四个实例按调度顺序执行，未同时计时。

使用普通 paired 计划、canonical W4A8、stream 归一化和空 KV。隔离进程先执行 M7 会话，再用新计划进程和独立的宿主 C 端点执行同一流程。复用原始 `firmware_feedback.execute`，每一步从实际 FLUSH 后的 DDR 读回 logits 并作贪心选择。C++ 子进程只接收当前输入，不接收后续 ID、历史输出或参考文件。调用限制、命令数和七位置的 `7 × 600 s` 总时限不变。

- 五个提示 ID 为 `[504,3575,282,4649,314]`。单独输入第一个 ID 时最高分为 `3427`。提示完整后，第一个实际生成 ID 为 `3807`，经两次回送得到 `[3807,281,260]`。末词 `260` 没有再回送。
- `result.positions` 记录每个位置最先出现的两条 PREFETCH 和对应 MCU 工作帧、两次实际搬运的窗口、代次、地址及 AXI 字节摘要，并记录位置末的传输、IRQ、每颗 CPU 的本地池和有效位摘要。独立依据 manifest 中嵌入表和尺度的起点及当前输入 ID 重算 DDR 偏移。读取每词的 576 B 码值和 4 B 尺度核对 M7 中的实际数据。载入首个生成 ID 的码值从 DDR 偏移 `2192832` 开始。
- `checkpoints.bin` 是七个位置连续的小端原始 F32。每个位置 30 层，每层依次保存 Q、旋转后的 Q、各头交替的 K/V、注意力输出、H 和 X 共 13,056 B，最后是 49,152 个 logits。逐位置核对所有 333 次读回，每个位置 588,288 B，总计 4,118,016 B。另从原始 logits 复算前两名的 ID 和位模式，并按字段记录各层拼接结果的摘要。
- 只在外层读取 Full 的 `reference.bin`，允许完整 512 位置文件或精确的七位置前缀。验证范围限前七个位置，还需与 `runs/b5ea543/feedback/canonical-w4a8-paired.json` 的原始 C 结果和旧 M7 传输摘要相同。

Linux RX0、RX2 各得到 2,331 次读回。两路与 Full 原始档逐字节相同，SHA-256 为 `8bde6c1d3f038924f543c3b8b28d8a5a11a698500410f88a81ced1427f5b7dad`。每条路径共运行 67,102 个工作批次、56,294 次内核调用。MCU 串口收到 3,933,324 B，发出 21,407 帧应答。搬运共 37,695 次提交、165,949 段，读入 595,121,884 B，写回 10,278,912 B。将各节点与 `runs/ca7983f/hal-feedback` 中相同 RX 的直接装载档对比，所有共有观察字段中只有初始化记录不同。四颗 CPU 观察到的最深栈写位置均距栈顶 1,916 B，该值只适用于本次执行路径。

```sh
for rx in 0 2; do
  python3 -I -B -S tests/firmware/port/test_chain19.py \
    --st-root "$st" --suite "$suite" --wheel "$wheel" \
    --engine "$b/bin/siant-feedback-engine" --manifest "$manifest" --rx "$rx" \
    --reference "$full/reference.bin" --output "$b/chain-rx$rx"
done
```

### Tiny 传输出错后的两种恢复试验

`tests/firmware/port/test_recover19.py` 在 RX0 和 RX2 分别用两组独立的四核实例制造同一故障。一次只走协议 RESET，另一次由 CPU 模型重新走复位向量和生成的 main。每组都在自身原有的四个 Unicorn CPU 和同一个 C 控制端上完成故障及后续步骤。启动 ELF 与 `5fe02d5` 相同，未改变原测试或固件。

#### 已提交第一位置，再打断第二位置

Tiny Dense W4A8 paired 先完成位置 0 的 19 次读回。位置 1 输入 ID 5，节点 0 在 epoch 1、序号 61 的第二条指令中向窗口 0、代次 61 写回 128 B。测试将该段的实际移动量限制为 127 B，保留原有短传输处理程序。AXI 地址 `0x24000400` 处的 128 B 与独立 Python 解码器中 ID 为 5 的词嵌入相同，进入对端暂存区的 127 B 与此前缀相同。

- 原 MCU 请求撤销时，对端仍持有租约。此时尝试新代 RESET、用错误窗口代次撤销及观察未提交位置，都必须失败。随后只有原 MCU 按原票据完成撤销。提交维持 252 次，搬运段数从 252 变为 253，FLUSH 字节数保持 4,864。
- MCU 错误码、失败指令下标、已完成数、详情为 `14/1/1/4`。在两次重发之间插入同代序号零 RESET，收到 SEQUENCE，下一序号仍为 62，重发的两次应答均与原错误逐字节相同。控制端 128 尝试序号 134 的 FLUSH 到 DDR 偏移 18,816，得到 WINDOW 错误，未发布此行。四个 MCU 之外的控制队列由宿主 C 执行。

#### 协议 RESET 后可以报告 READY

`routes[].protocol_only` 在同一次故障后发出合法的 epoch 2 RESET，再向八个端点探测 REPORT。全部报告 READY，代号为 2，下一序号为 1。旧 DDR 检查点无法读出，旧有效位清零。C 对端已空闲。M7 上的 AXI 和 DTCM 工作池原有字节不变，四颗 CPU 的启动计数仍各为一次，串口未重新初始化，测试授权仍在。

节点 0 的租约获得、成功提交、未成功提交计数仍为 `102/101/1`，测试端口的故障数仍为 1。四核联合检查 `ArmCluster.idle()` 因而不通过。该对照不再发送工作批次。仅凭协议 READY 或 C 对端空闲无法证明已经重新运行启动程序，也无法证明满足联合检查的全部条件。它没有验证在真实设备上是否必须断电、复位或采用哪种恢复机制。

#### 模型重新走复位向量后从头推理

`routes[].result` 在各自的原 CPU 对象上重置模拟内核与 MMIO，保留 SRAM 原字节、原控制端和 C 统计。逐颗撤销原测试授权，通过向量、装入初值、清零 BSS、HAL、`fixture_start` 与新的绑定流程。检查首次绑定前的脏内存、清零后的有效位、DMA、串口计数以及栈的连续监测。部分实例重启时不放行。四颗 MCU 完成后先确认 REPORT 返回 IDLE，四个控制端则仍报告原代和各自的下一序号。全部加入 epoch 2，核对 19 个旧读回均不可见，再使用模型授权。

- 启动新的宿主计划进程，重新从第一个输入开始，不沿用失败位置的 KV。只读初值的 36 块数据逐块核对，重复写入须被原 C 对端拒绝。调度器使用原定的 epoch 1。独立适配器把恢复会话的普通请求与期望应答调整至 epoch 2 并重算 CRC，预先探测的旧控制端应答按已经确认的历史序号核对。实际应答保持原值。报告中的 `replay_sha256` 仍针对原计划输入流，`restored_frames_sha256`、`restored_replies_sha256` 记录调整后的正常建链及工作帧，不含另列的负例。
- 第一个输入窗口已有效时，仅把 epoch 2 请求换回旧代的相同请求，MCU 必须拒绝且仍期待序号 1。对端也单独检查 epoch 和窗口代次，`(2,1)、(1,1)、(2,2)、(2,1)` 的状态依次为 `0、1、1、0`。额外负例占用一次 UART 收发，接收 84 B，发送 52 B。正常 734 次收发与负例合计 735 次。
- 恢复后同一 STORE 写满 128 B，原目标及序号的 FLUSH 成功。五个位置 8,960 B 与原始无故障运行及独立宿主 C 运行逐字节一致，生成 `[7,18,18]`。恢复阶段完成 1,282 次提交、1,282 段搬运。跨代保留的 C 计数共 1,534 次提交、1,535 段搬运。汇总同时列出原始计数和扣除故障前基数后的本代计数。

```sh
python3 -I -B -S tests/firmware/port/test_recover19.py \
  --st-root "$st" --suite "$suite" --wheel "$wheel" \
  --engine "$b/bin/siant-feedback-engine" \
  --reference "$b/auto-tiny/checkpoints.bin" --output "$b/recover19"
```

以上试验沿用前文的 Linux H723ZE 归档和工具，`$full` 表示 canonical W4A8 Full 原始档目录。普通引擎限已核验的 Unix Makefiles 或 Ninja Release 构建。使用新目录，输出 `summary.json`、`evidence.json` 和 `checkpoints.bin`。将 `--output` 换为 `--verify` 可用相同来源重新运行并逐字节核对。只在临时目录链接测试 ELF，退出即清理。

这些试验不提供量产身份、租约撤销协议、故障后的实物重建策略、真实上电复位或掉电取证。中断仍由模型按向量投递，未测实际异常压栈、抢占、链路抖动、板上功耗或带宽，不能用宿主运行耗时推算芯片性能。测试结果无部署或 Host 放行资格。

### UART 引脚归属和完整 DMAMUX 请求号

原 `verify-st` 的 `pin_table[引脚].selected` 曾把所有有占用者的 USART3 候选都算作本串口已选。现在该字段根据实际解析出的 RX/TX 引脚设置，同时核对 `resources.pins` 中的占用者。保留标签本身不能选中 USART 引脚。已验证三种收脚和三种发脚的九个组合、保留标签与内部名称重名、自动择脚、错误占用者。默认 node0 和样例 .ioc 的 `verify-st` 输出与修正前逐字节一致。

`tests/firmware/test_routes_exact.py` 在 Linux 重建旧 `test_routes.py` 的全部镜像和观察值，再独立核对寄存器。原夹具和历史快照不变。已验证的 Linux v3 归档重建出原 `summary.json` 和 `snapshots.json`，后者 SHA-256 为 `899b9cab1c918229bda5e3cae4bcf5394ed4e28fad53650993342477b3fdc548`。用 `--reference` 可强制逐字节比较这两份旧文件。省略它也会完整重建。新目录额外保存 `exact.json`，含候选、观察阶段、实选信号、按故障分类的拒绝计数和读取程序摘要。

- H723 的 `DMAMUX_CxCR_DMAREQ_ID` 在固定 CMSIS 头文件中为 `0xff`。旧观察结果有完整寄存器，原局部检查使用了低七位。当前审查读取全部八位，两个有效通道必须分别为 45 和 46，其他 14 路必须为零，本实验不启用同步和事件功能。每个阶段分别把请求号 45 改为 173、46 改为 174，72 个反例全部拒绝。
- 固定封装 XML 与 GPIO 数据库给出 6 个 USART3 和 61 个 OCTOSPIM 复用候选。检查 MODER、AFR 和实选端口时钟，禁止额外映射同信号，包括 PC10 AF9 的 IO1 与 PC11 AF9 的 NCS。标为 `_C` 的候选用于检测潜在冲突，其模拟开关和物理连通性仍待查证。
- HAL 观察覆盖 GPIO A–G。原生观察只捕获 A–D，另要求 E–G 的时钟均关闭，不推断其寄存器值。12 个镜像共 36 个观察阶段，在副本逐项激活额外映射、去掉原映射、修改请求号和门控等，2,644 个反例全部拒绝。没有修改设备、引脚配置或原始快照。

```sh
python3 -I -B -S tests/firmware/test_routes_exact.py \
  --st-root "$st" --suite "$suite" --wheel "$wheel" \
  --reference "$routes" --output "$b/exact-routes"
```

`$routes` 为原始路由检查的两份 JSON 所在目录。设置 `SIANT_FW_ST_ROOT`、`SIANT_H723_SUITE` 和 `SIANT_FW_UNICORN_WHEEL` 即可运行独立 CTest `firmware.routes_exact`。该测试沿用 Linux 归档并在本地私有目录编译和执行模型，不重新启动 CubeMX。结论仅适用于指定归档、固定实验接线和合成 MMIO。

### v3 与自动启动测试 ELF 的完整地址核对

`tests/firmware/test_image_audit.py` 用 Linux 本地工具和锁定来源重建 v3 的八个工程，逐一核对项目报告和 ELF、MAP、BIN、HEX 的同格式原件。另在临时目录按 `5fe02d5` 的方案重链 RX0、RX2 两个 `auto19` 测试 ELF。只比较静态数据，未启动 CPU、CubeMX 或任何设备。自动启动测试只生成临时 ELF 和 MAP，无 BIN、HEX 或下发包。两个 ELF 的哈希须与前文实际运行时相同。

`tests/firmware/h723_image.py` 解析每个非空分配节、每条 PT_LOAD、启动符号、向量、构造表和 GNU MAP。链接器标明的 512 KiB Flash 上界为 `0x08080000`，右边界不含在内。`.data` 在 Flash 的装载地址和 DTCM 的运行地址分别记账。NOLOAD 节与栈只占运行空间。核对实际拷贝、清零起点和终点，允许清零区覆盖 `.data` 与 `.bss` 之间已确认的对齐缝隙。链接器的 `._user_heap_stack` 是空间预留。取对齐后的 `_end` 加 512 B 得到堆末端，按实际 MSP 和保留长度求出栈底，二者之差为表内余量。自动启动 ELF 无堆，单设 `.stack`。

| 同一配置的 RX0、RX2 | 每镜像分配节 | Flash 首地址至末端跨度 B | 清零起点到 BSS 起点 B | 堆前对齐 B | DTCM 余量 B |
| --- | ---: | ---: | ---: | ---: | ---: |
| CubeMX HAL | 9 | 16,748 | 0 | 4 | 129,096 |
| CubeMX HAL 加 OSPI | 9 | 19,384 | 0 | 4 | 128,896 |
| HAL 命令 | 14 | 23,032 | 12 | 0 | 11,936 |
| HAL RAM 自检 | 14 | 35,060 | 4 | 0 | 11,424 |
| 自动启动测试 | 12 | 42,620 | 0 | 0 | 11,256 |

前两行是生成器原工程，各留 1 KiB 栈，尚未分配本地池。后三行各留 16 KiB 栈、96 KiB DTCM 池、256 KiB AXI 池、45,056 B 有效位图及 SRAM2 的 2,048 B 接收和 64 B 发送区。AXI 和 SRAM2 的尾部分别余 20,480 和 14,272 B。这些为链接预算，不反映运行时最坏栈深或授权上线条件。

#### 稀疏 HEX 和连续 BIN

两份 HAL RAM 自检的向量表结束于 `0x080002cc`，代码因 8 B 对齐从 `0x080002d0` 开始。BIN 和对应 PT_LOAD 在中间的四个地址填零，HEX 未列这四个地址。两者在全部 35,056 个有效节字节上一致，若缺省字节保持 `0xff`，在 35,060 B 范围内复算的 SHA-256 与 BIN 不同。报告在 `exports.sparse_addresses`、`bin_sha256`、`if_missing_stayed_ff_sha256` 分别记录地址和两种口径的摘要。其余六份标准制品没有此类空洞。

自动启动测试在向量表和代码间保留 308 B，测试返回哨兵另占 Flash 顶部 4 B，合计可用尾部 481,664 B。此测试仅对 ELF 作布局检查，不推定烧录器对未列地址的实际行为。

已有 FW3 `rehearse` 只接纳锁定的原生工程。原生预检要求 HEX 映射与 ELF 非空装载字节一致，连续 BIN 的整段擦除扇区必须与 ELF 擦除扇区完全一致。保护判定覆盖整扇区，模拟写入和读回按完整 BIN 进行。已从 v3 同期的 native 原档核对命令和 RAM 自检，分别为 4,736 和 18,216 个连续字节，都只占第 0 扇区。没有把 HAL RAM 的四字节空洞当作原生项目授权或真实读回证据。

#### 重建和反例

```sh
python3 -I -B -S tests/firmware/test_image_audit.py \
  --st-root "$st" --suite "$suite" --output "$b/images"
python3 -I -B -S tests/firmware/test_image_audit.py \
  --st-root "$st" --suite "$suite" --verify "$b/images"
```

设定 `SIANT_FW_ST_ROOT` 和 `SIANT_H723_SUITE` 可运行 `firmware.image_audit`。复建只输出 `summary.json` 和 `evidence.json`。测试用已确认的 GNU Arm 10.3.1、GNU ld 2.38 和 Linux v3 文件，工具、链接布局或测试插入点变化须重新核对。保留原有的 `board_suite` 比对入口与报告，独立测试不改变装载、授权或模拟运行路径。

本次 10 个镜像、116 个非空分配节通过。对字节副本注入 316 项错误，包含额外分配、重复符号、BSS 错位、重叠、异常 PT_LOAD 标志和空洞处理等，均得到预期诊断。另用两条自动启动路线各自完全相同的一组对象重链，先确认成功镜像逐字节一致，再分别在向量、代码、DTCM 池、DTCM 系统区、栈、AXI 和 SRAM2 区补足余量并额外加 1 B。14 次 GNU ld 失败均明确指示对应区超出 1 B。第二次在新临时目录重建，报告逐字节一致。

### 四节点 W8A8 残差本地复用实验

`tests/firmware/port/test_norm19.py` 只用于 `a5cc167` 的 `siant-norm-feedback` 测试引擎。固定 canonical SmolLM2 W8A8、paired、流式增益、四节点和首个输入 ID 504。普通引擎和其它精度不在白名单内。执行一次 prefill，未把首位置的最大 logit 当成五词提示后的生成结果，也没有运行后续位置。

每次从 Linux v3 只读来源重建相应 RX 的自动启动测试 ELF，核对与 `5fe02d5` 的原始测试镜像摘要一致。四个 CPU 模型各自通过向量和 Reset_Handler 启动，测试专用 main 插入点、节点编号、合成授权和 16 帧握手沿用前述边界。M7 通过 USART3 收到实际命令，使用 OCTOSPI1、19 位孔径、24 位命令地址和 MDMA 通路。DDR 和控制端仍由宿主 C 承担。bwrap 单次 600 秒预算内先跑 C 对照，再跑 M7，最后另起会话做错误注入。隔离环境没有原始 Full 记录。所有测试镜像都在临时目录退出时清理。

1. 在 MCU0 上记录 61 组归一化。第一组在 X 中读取反量化词向量，其余 60 组从已有的 Y 原位读写。每组只传入 2,304 字节 G。前驱残差与归一化结果分别 STORE、FLUSH，经实际提交后再检查。独立核对 370 对请求应答及 185 个 MDMA 区间，覆盖词表行、缩放、前驱残差、增益和输出。
2. 在 `fw_kernel` 实际入口读出 R2 指向的指令、源和增益地址对应的 AXI 数据及有效位。核对增益和源摘要、Y 写回、X 及 G 和 Y 的尾部保护。另在 122 个 FLUSH 后仅在四个节点和窗口都空闲时作只读核验，前后检查合成 SysTick 计数、帧计数、中断、HAL 调用、传输和控制端统计不变。这 281,088 字节不计入 333 个常规检查点，也没有插入新帧。
3. `norm19_audit.py` 在隔离外从镜像逐行解出词向量和增益，从普通 Full 记录首位置取每层的 h 与 x。按 binary32 每次运算舍入，独立重算各行归一化并按位比较，不折叠正负零。检查点原始字节另存 `checkpoints.bin`。报告在 `result.arm.common.path` 记录选定的原始帧，在 `result.arm.observations` 记录真实执行入口、MDMA 和额外观测计数。
4. 在独立负例会话重跑到第 175 工作帧，保持源为 Y、将目标改为 Y+4 并重算 CRC。实际应答为 HAZARD，指令下标 1，完成数 0，冲突地址 16,919,684。前一条 LOAD 在整批预检中触发一次非消耗式窗口查询。内核和 DMA 没有执行，本地池与有效位未变。重发得到相同错误，未完成的预留保持不可读。本例终止会话，不据此推断硬件复位或恢复行为。

#### 复现

须使用同时包含测试引擎与该夹具的代码版本。参数 `st`、`suite`、`wheel` 同前，`root` 指向含 `out` 和 `runs` 的本地目录。旧镜像和轮子摘要保持不变。GNU Arm、GNU ld 和宿主编译器版本、构建器及链接顺序都可能影响二进制摘要。代码明确锁定已核对的两份 Release 引擎，更新工具链时须重新审查。未将该长测加入日常 CTest。

```sh
mkdir -p "$PWD/build"
d=$(mktemp -d "$PWD/build/norm19-XXXXXXXX")
export TMPDIR="$d"
cmake -S . -B "$d/release" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build "$d/release" --target siant-norm-feedback --parallel 1
for rx in 0 2
do
  python3 -I -B -S tests/firmware/port/test_norm19.py \
    --st-root "$st" --suite "$suite" --wheel "$wheel" --rx "$rx" \
    --engine "$d/release/bin/siant-norm-feedback" \
    --manifest "$root/out/models/93efa2f097d5/w8a8/manifest.json" \
    --reference "$root/runs/accept-0aaad35-20261227/review/streams/canonical-w8a8/reference.bin" \
    --output "$d/rx$rx"
done
```

使用 `--verify` 代替 `--output` 会从新临时目录重新构建和执行，并逐字节核对三个文件。参考文件可为整个 512 位置档案或仅其前 588,288 字节。此入口只核对第一个位置。报告中保留被导入的 `test_chain19.py` 等文件的来源摘要，即使只调整该脚本中无关的允许列表也应保留不同的构建记录。

#### Linux 首位置实测

采用 Ninja Release 引擎 `5d4c362dc613bc1c8768829e302570d021228e6da68cb63b8f3e5e14bd6f15f0` 和原版 `test_chain19.py`（摘要前缀 `2dfd4ecb`）。两路各自使用独立进程。每路的宿主 C、四个 M7 实例和普通 Full 首位置的 588,288 字节全等，top1 为 6515，top2 为 3290。握手后每路执行 9,464 个工作批次，其中 MCU 2,996 个，控制端 6,468 个。累计执行 6,122 次计算内核、5,324 次 DMA 提交、36,606 个分段，读 137,822,788 B，写 1,468,416 B。

| 内容 | 两路 SHA-256 |
| --- | --- |
| 333 次常规读回 | `8f89582ce139de75533af48f4266e92c67c89bad9b9cd8f61fbab573135dc062` |
| 122 次额外观察，按每次残差、归一化结果顺序拼接 | `9770c349f0f70ce0553749c842b458e322cffce9113d225a49f9f71b253257d3` |
| 工作请求帧 | `7e4ff4ce48830baf21f094f28534263d1a93db6c38faa263937a4d0fd8ca799b` |
| 工作应答帧 | `b382e5d82587f9301aba8ca7b7d5e53b9e1b13d72774b7414894516e40fbfcf0` |
| 窗口租约和传输 | `c0da1469a91f6d343339765fc5214c8d4f77f4d9314631df0440682560095449` |

另取 `runs/dc076eb/long/canonical-w8a8-paired.json` 中普通方案的位置 0，工作批次为 9,586，读回摘要与本次相同。该实验在 61 处各省去一次残差预取与 MCU 载入，共少 122 帧、140,544 B 残差载入。两路命令行都拒绝普通引擎、不同精度镜像、不同参考首位置、RX1 和已有输出路径。另对两路报告的内存副本各做 15 个变异检查，包含 CRC、末字节、MDMA 范围、读回次序、指令、增益、内核入口和错误重放，均被拒绝。

本次四个 CPU 实例的最深栈写入均为 1,916 B，只覆盖本次实际路径。USART 中断按向量手工驱动，OCTOSPI 与 MDMA 回调仍通过前台模型驱动。未模拟异常硬件压栈、真实仲裁与缓存时序。尚无实物握手、可部署协议、板级带宽或端到端硬件加速比。报告保持 `physical_protocol=null`、`hardware_verified=false`、`deployable=false`。

### IRQ19 · 从实际中断路径复核硬件异常栈的模拟差额

`tests/firmware/port/test_irq19.py` 对应 FIRMWARE §4.2。Linux 上分别从 v3 RX0、RX2 的已有生成源重建 auto19 测试 ELF，经过 Reset_Handler、实际 HAL 初始化和测试插入点。保留原始测试语义及摘要。用例只取模拟编号 0，不能据此推断四节点异步调度。

**两种观察方法**

1. Unicorn 原地址。向量 15、RX 27 或 29、TX 28、USART3 55 按旧模型直接调用，保存与恢复上下文。40 次有效 REPORT 使 2,048 B 环回绕一次。独立触发 DMA 同时完成和两种传输错误。记录 CPU 指令、字面量读取、RAM 与外设状态、实际访问地址和最深栈写入。此处未模拟异常入口、自动压栈和仲裁。
2. QEMU 6.2 MPS2 AN500。独立编译 Cortex-M7 试验线程，从七份**处理之前**的状态驱动处理程序。QEMU 挂载只读试验 ELF，收不到预期结果。只复制上一步观察到的 301 / 313 个不同指令位置和条件块中被跳过的一个半字。指令编码保持原样，地址减 `0x08000000`，其余半字填 UDF。检查 17 个字面量，其中四个 DMA 常量迁至 RAM 映射。只允许九个指定句柄字段中的外设或回调指针随之调整。保留 DTCM 原地址。全量核对代码与映射、NVIC 分组与优先级、有效向量、单步 PC、异常进出顺序、EXC_RETURN、返回寄存器和所有 1,362 个状态字的变化。此处使用外设寄存器快照，不模拟真实外设请求和清标志电路。

AN500 的原 IRQ39 使能和置位回读均为零，未进处理程序。仅在显式对照组将 USART3 入口放到 IRQ31（向量 47），43 条实际处理指令顺序与原址一致。DMA 使用原向量，优先级字节为 0x50，SysTick 为 0xf0。同时挂起后依次为 RX0 的 27→28→15 与 RX2 的 28→29→15，每路两次尾链。另测关 RX、BASEPRI 0x50 / 0x60。嵌套用测试前导在 SysTick 中挂起两路 DMA，返回 Handler 后尾跳原 SysTick。该触发点由试验设置。

| 情形 | 直接处理程序栈 B | 额外异常帧及对齐 B | 从入场前 MSP 向下的实测 B |
| --- | ---: | ---: | ---: |
| SysTick | 0 | 32 | 32 |
| DMA RX、TX 或三源尾链 | 40 | 32 | 72 |
| USART3 经 IRQ31 | 24 | 32 | 56 |
| RX 或 TX 传输错误，均锁存 0x410 | 32 | 32 | 64 |
| TX 入场前 MSP 仅按 4 字节对齐 | 40 | 36 | 76 |
| TX 已有浮点上下文，主动保存或延迟预留 | 40 | 104 | 144 |
| 人工嵌套，普通 / 浮点线程 | 40 | 64 / 136 | 104 / 176 |

扩展帧核对 S0…S15 和 FPSCR。延迟保存场景的预留区保持填充值。普通 TX 在预留栈只剩 72 B 时恰好落到 `0x2001c000`，只剩 64 B 时落到 `0x2001bff8`，越过保留区 8 B 仍返回。判定来自栈哨兵和帧内容，未启用 MPU。以上深度只覆盖相应位置。原地址 REPORT 的最深写入为 1,384 B，不能直接将两个独立峰值相加作为栈最坏值。

**故障边界。** AN500 单独破坏 RX 向量 Thumb 位或栈中 xPSR.T，均收到 UsageFault，CFSR 为 `0x20000`。此处的观察处理程序只存在于试验线程。另在两路原址镜像对向量 3、6 和未用的 DMA 29 / 27 直接执行八条指令。三处均重复同址 `0xe7fe` 自旋，无写入，旧诊断仍为阶段 3、错误 0。因此旧阶段字段单独不能证明节点存活或准入。没有验证芯片异常升级、不可访问的栈、DMA 实时竞争、OSPI / MDMA 自动中断或实板时序。所有输出保持 `synthetic=true`、`hardware_verified=false`、`deployable=false`、`worst_case_bytes=null`。

#### Linux 复建

需原 GNU Arm 工具链、bwrap、已校验的 ST v3 套件、Unicorn 2.1.4 wheel 和 Ubuntu Jammy QEMU 根目录。使用已有生成源，不运行 CubeMX。在仓库根目录执行。

```bash
root=/home/ryan/SiANT_Sim
st=$root/out/st
wheel=$root/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl
d=$(mktemp -d "$PWD/build/irq19.XXXXXXXX")
for mode in output verify
do
  taskset -c 22 nice -n 14 python3 -B tests/firmware/port/test_irq19.py \
    --st-root "$st" --suite "$st/h723ze-suite-v3" --wheel "$wheel" \
    --qemu-root "$root/out/qemu/root" --"$mode" "$d/result" || exit 1
done
```

首验两路各 20 项，另各 23 个证据变异均按预期拒绝。新临时目录复建后逐字节一致。采用 `test_chain19.py` 摘要前缀 `2dfd4ecb` 的源树，`evidence.json` SHA-256 为 `76ab5af409955ead31d7954da6950c591971e3ba5ba1a5845a811683840b6ec0`，`summary.json` 为 `0e6792a22427e181f9035d41f1e80b6b901860094489c84a6c6c33538f2b9012`。测试同时绑定两份原址 ELF 和六份 AN500 实验 ELF。修改被记录的辅助源码时需要单列新证据，不能覆盖旧报告。只保存 JSON，所有试验 ELF 均在临时目录内清理。
