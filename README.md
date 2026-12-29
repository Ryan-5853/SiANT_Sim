# SiANT-Sim

**SiANT（Silicon Ant）的 PC 端多 MCU 推理仿真平台**。目标是在真实集群搭好之前，先验证一份模型计划能否放进各节点的内存、算出正确结果，并找出限制吞吐的计算、搬运或同步环节。长期目标是让同一份经过验证的任务计划和指令批次可交给真实硬件后端。

**Linux 优先，原始设计见 Git 标签 `design-v0.1`。** 已确认的 D1–D7 保持不变。分支职责见[并行开发约定](docs/PARALLEL.md)，当前进度和未验证项见[交接单](docs/HANDOFF.md)。

**[本轮 Linux 验收和实物验证边界](docs/progress/linux-review.md)**　先看 `runs/<提交前七位>/deliverables/SiANT-Review.html`，再按 `post-merge/` 下的六份回执核对通过数。离线包包含源码与精简证据，模型和原始运行文件保留在 Linux 实验目录。

## 当前可用的功能

- **板卡**　[Linux CubeMX 实验](docs/progress/boards.md)提供 STM32H723ZET6 的两套 DMA RX 配置、HAL 命令节点、RAM 开机自检和 OCTOSPI1 资源工程。仓库保留受控的 `.ioc`、生成脚本和验证器。厂商包、编译产物与模型数据单独存放在 Linux 服务器。
- **模型**　[模型和数值验证](docs/progress/models.md)覆盖 Tiny、SmolLM2-135M 的 F32、W8A8、W4A8、512 位置和两种四节点调度。Qwen3.5-0.8B 的两种量化精度也跑通了 512 位置文本对照，使用独立实验路径，v0.1 设备仍无法直接执行。
- **联调**　[固件、时序与验收](docs/progress/acceptance.md)说明如何复现调度对照、用固定回放或 DDR 读回的实时选词核对 C 与 Cortex-M7 固件、检查资源余量和保留原始样本。管理台支持本地模拟设备、离线更新演练、终端和运行记录查看。

[短程闭环](docs/progress/acceptance.md#实时选词和四节点-hal-初始化)覆盖直连、原生 USART3 两路和 Linux CubeMX 生成的 HAL 初始化两路。**四个 Cortex-M7 软件实例**已在基础 W4A8 成对调度 RX2、基础 W8A8 成对调度 RX0 上分别从空缓存连续执行 512 个位置。每路从 DDR 读回分数后选词 508 次，实际回填 507 次，恢复次数为零。另有 216 个独立区间覆盖 24 条路径，F32 只按分段报告。详见[记录与复核命令](docs/progress/linux-review.md)以及[宿主 C 的 12 次连续对照](docs/progress/acceptance.md#宿主-c-固件连续生成到-512-位置)。

[Qwen3.5 单节点文本实验](docs/progress/qwen-greedy-512.md)从五词提示独立生成 W8A8、W4A8 两条 512 位置历史。原始权重另走有序 CPU 参考，各自逐位核对 127,139,840 个分数。输出词元分别以 8 和 11 为周期，不能据此判断文本质量。

尚未接入真实板卡。示例工程按实验假设选用电源、晶振和引脚。未核实实物布线、外部交换协议、调试路由和烧录目标，所有 ARM 实验镜像均保持禁止部署。文中的 token/s 与时间来自事件模型，实测值留空。

## 快速验证

在 Linux 仓库根目录执行。仿真器使用 C++20、CMake 3.22+、Ninja 和 Python 3.10+。可直接运行单节点、六批 GEMV 和四节点 W8A8。分发时保留整个构建目录中的 `bin/`，其中含模拟器、配套引擎和 Python 模块。模型与配置用显式路径指定。

```sh
cmake --preset debug
cmake --build --preset debug
ctest --preset debug
run=$(mktemp -d)
build/debug/bin/siant-sim --experiment configs/experiments/p1-fill.json --output "$run"
cat "$run/result.json"
```

单节点实验应报告 `OK`。AXI 地址 `0x01000000` 起的 32 字节均为 `A5`，命令口 104 B，合成耗时 346,830 ns。输出目录必须为空或尚未创建。查看 `manifest.json`、`result.json` 和 `events.jsonl` 核对输入、结果与时序。改用 `release` 预设可复核优化构建。

六批 GEMV 将 2×3 矩阵和一个向量从 DDR 搬入 MCU，计算后写回 DDR。运行以下实验，`result.json` 应显示 1,140,673 ns、读 36 B、写 8 B，`output_hex` 为 `0000104100002041`，即小端 F32 的 [9, 10]。`plan.json` 包含对象分配和六批操作。

```sh
gemv=$(mktemp -d)
build/debug/bin/siant-sim --experiment configs/experiments/p2-gemv.json --output "$gemv"
cat "$gemv/result.json"
```

### 四节点与串行对照

下面的实验使用合成数据。无需模型、FPGA 或实板。`p3-w8a8` 对全部 4,096 行做数值校验，并把原始事件和可视化轨迹分别保存在 `events.jsonl` 和 `trace.json`。

```sh
cmake --preset release
cmake --build --preset release
mkdir -p runs
cluster=$(mktemp -d runs/w8a8.XXXXXX)
sim=build/release/bin/siant-sim
"$sim" --experiment configs/experiments/p3-w8a8.json --output "$cluster"
printf 'Report directory %s\n' "$cluster"
```

四节点默认结果为 104,242,505 ns，完成 16,777,216 次乘加。更换节点数或缓冲策略时，用[对照工具](tools/experiments/compare_w8a8.py)在新目录生成八组运行记录、`comparison.csv` 和 `comparison.json`。

```sh
study=$(mktemp -d runs/scaling.XXXXXX)
python3 tools/experiments/compare_w8a8.py --simulator build/release/bin/siant-sim --output "$study"
```

每种调度以自身单节点耗时为加速比基准。各节点拥有独立的命令口和数据口，共享 DDR 与控制口。窗口大小均为 64 KiB，8 节点双缓冲须 16 个窗口，其他配置为 8 个。这里统计的是一次矩阵向量乘的虚拟时间，不代表模型吞吐量或板级测量。

### 离线固件

```sh
tools/firmware/siant-fw check --target configs/targets/node0.json
```

需要交叉编译时，安装 GNU Arm 工具链后可运行独立的生成与构建。下方输出到一个新目录。生成器不会连接设备，实物部署仍未验证。

```sh
fw=$(mktemp -d)
tools/firmware/siant-fw build --target configs/targets/node0.json --output "$fw"
ls "$fw/project" "$fw/artifacts"
```

上述入口使用原生寄存器模板。服务器另有 Linux 专用的 CubeMX 6.18.1、H7 1.13.1 和第三套 STM32H723ZET6 验证工程。下面的命令从受控源码复建 8 个工程并核对 10 个镜像的时钟，原目录保持不变。安装、从空目录生成、引脚与 DMA 清单和实板限制见[板卡实验记录](docs/progress/boards.md)。

```sh
tools/firmware/siant-fw doctor
suite="$PWD/out/st/h723ze-suite-v3"
tools/firmware/siant-fw doctor --vendor-root out/st --input "$suite/boards/hal-tick-rx0"
lab=$(mktemp -d)
python3 -B tools/boards/board_suite.py verify --suite "$suite" --st-root out/st \
  --wheel out/unicorn/unicorn-2.1.4-*.whl --clocks "$lab/board-clocks.json"
python3 -B tools/boards/pin_review.py --suite "$suite" --output "$lab/pins"
head -n 5 "$lab/pins/pin-review.csv"
```

### 从 Tiny 到真实模型

Tiny 数据在本地生成，使用 `ctest --preset offline -R '^integration.tiny_replay$'` 验证。已在服务器配置好模型目录与参考环境时，可在仓库根目录运行固定 W8A8 前缀、贪心和 Timing 回放。下列命令需要前述 Release 构建。

```sh
exp=$(mktemp -d)
OPENBLAS_NUM_THREADS=1 build/model-venv/bin/python -B tools/experiments/decoder_suite.py \
  --simulator build/release/bin/siant-sim --images out/models/93efa2f097d5 \
  --precisions w8a8 --output "$exp/decoder"
cat "$exp/decoder/metrics.csv"
```

数值检查采用相同运算次序的独立 CPU 参考。与外部框架的比较单列，固定 F32 前缀在 1,029,504 个元素中有 20 项超过既定混合容差，尚不能宣称跨框架全部通过。

### 模拟管理台

在 Linux 仓库根目录使用 Node.js 22.15+、npm 和 Python 3.10+。管理端使用仓库内的固件工具与登记样例。以下离线安装需要 npm 缓存，已有依赖时可直接执行第二行。服务在前台运行，按 Ctrl+C 退出。

```sh
npm ci --prefix apps/manager --offline --ignore-scripts --no-audit --no-fund
node apps/manager/server.mjs --port 8787
```

要查看刚才的四节点结果，在保留了 `$cluster` 变量的终端将启动命令换成下面这行，或将变量换成已有结果目录。服务启动时加载固定的 `manifest.json` 和 `result.json`，在[仿真结果](http://127.0.0.1:8787/#/simulation)展示只读摘要。Timing 只报告时序，仿真节点不能选择为更新目标。

```sh
node apps/manager/server.mjs --port 8787 --simulation "$cluster"
```

服务器同时保存了板卡总表与配套时钟记录。要查看板卡与一组真实权重的仿真结果，在 Linux 仓库根目录使用以下启动命令。管理台按总表哈希绑定时钟读数，拒绝混用不同套件的记录。

```sh
node apps/manager/server.mjs --port 8787 \
  --cubemx-report "$PWD/out/st/h723ze-suite-v3" \
  --cubemx-clocks "$PWD/runs/lab-h723-v3/verify-clocks.json" \
  --simulation "$PWD/runs/d4273f8/canonical/w8a8-greedy/run"
```

客户端可以在另一个终端建立 SSH 隧道，将 `user@server` 换成 SSH 登录地址。

```sh
ssh -N -L 127.0.0.1:8787:127.0.0.1:8787 user@server
```

服务只监听 Linux 本机的 [127.0.0.1:8787](http://127.0.0.1:8787/)。隧道连接期间在客户端打开同一地址。在设备树中选择 MCU 01 可测试模拟文本或 HEX 收发，MCU 02 可发送只读 REPORT 探测。模拟设备无真实路由和烧录权限。板型示例是合成输入，禁止据此给实际板卡烧录。

在总览中勾选 MCU 后可以预检并提交模拟更新，故障场景可核对每颗的执行记录。队列保存在 `apps/manager/runs/mock-jobs.sqlite`。外设预览仅检查登记样例，可导出 JSON 后按[固件复建步骤](docs/progress/firmware.md#预览导出与独立复建)生成独立工程。面板不会改写板型或部署固件。

### 三线联合回归

上述离线安装依赖本机 npm 缓存。联合回归还需宿主 C 编译器、Node.js、npm 和与 lockfile 匹配的 Playwright Chromium，详见[网页进度](docs/progress/webui.md)。普通仿真构建不需要这些依赖。执行下列命令无需预先启动服务。

```sh
cmake --preset offline
cmake --build --preset offline
ctest --preset offline
```

如已安装 Arm GCC 及 binutils，可将以上三条命令的 `offline` 替换为 `cross`，另测镜像生成、独立复建和产物校验。测试按需启动临时回环服务。集成检查用同一批请求分别驱动 C++ 模拟端点和宿主编译的 C 固件端点，交给管理端解码 REPORT。另以 FW1 导出的板型和实验档的合成成本共同驱动 P1。完整测试依据见[仿真进度](docs/progress/sim.md)、[固件进度](docs/progress/firmware.md)、[网页进度](docs/progress/webui.md)和[主线交接](docs/HANDOFF.md)。

在已有实验数据的 Linux 仓库可直接用一条命令验证当前提交。它会新建输出目录，导出干净源码，离线安装管理台依赖，然后校对测试清单与结果。加入 `--rebuild` 会额外调用 Linux CubeMX 做三次串行复建与中断测试。完整环境及替换本地路径的方法见[联合验收](docs/progress/acceptance.md)。 `--compact` 完成后只保留回执、清单和日志。完整实验会串行重算两套 Qwen 长档，请预留临时空间。

```sh
check=$(mktemp -d)
python3 -B tools/acceptance.py --preset cross --compact --assets "$PWD" --output "$check/lab"
cat "$check/lab/acceptance.json"
```

## 从哪里开始

| 你要做的事 | 先读 | 完成时应该拿到什么 |
|---|---|---|
| 搭建第一个节点、核对芯片约束 | [STM32H723 节点约束和标定](docs/STM32H723.md) | 分区与访问权限、缓存和 DMA 交接规则、内核标定表 |
| 实现编码器、解释器或控制链路 | [SiANT ISA v0.1](docs/ISA.md) | 帧与指令的逐字节约定、事件和窗口状态、错误码、收发测试向量 |
| 实现计算内核、转换器或参考验证 | [算子规范 v0.1](docs/OPERATORS.md) | 类型、布局、公式、工作区、分块、KV 提交、模型适配与手算结果 |
| 实现调度、计时和验收 | [仿真与联调手册](docs/SIMULATION.md) | 确定性事件顺序、参数化资源、单帧和四节点测试、性能口径 |
| 配置 STM32 外设并生成可部署工程 | [固件生成、编译与部署](docs/FIRMWARE.md) | 外设资源配置、CubeMX 接入、完整工程、自动编译、烧录及实板验收 |
| 网页查看计算板、更新固件和与 MCU 通信 | [WebUI 与板卡管理](docs/WEBUI.md) | 状态来源、设备树、终端、批量更新、服务接口和离线验收 |
| 接入用户后续提供的调试板 | [调试路由接口](docs/DEBUG_ROUTER.md) | 目标映射、SWD 与串口选路、共享互斥、异常恢复及模拟适配器 |

**第一项端到端验收**是把 [ISA 第 7 节](docs/ISA.md) 的 FILL 帧送进单个虚拟节点，检查本地 32 B、应答字节与 346,830 ns 测试时长。接着跑 2×3 GEMV 得 [9,10]，再扩为四节点 4096×4096 W8A8。每一步都有独立的期望值，这三步均不需要模型下载或硬件接入。

## 系统分工

| 参与方 | 拥有的状态 | 责任 |
|---|---|---|
| Host 主控 | 模型、全局分配表、计算图、调度依赖、会话和采样状态 | 加载及转换模型，规划任务、发批、处理完成或故障，负责 tokenizer、采样和用户交互 |
| Fabric 交换服务 | 有限数据窗口、共享存储控制、端口、仲裁和节点隔离 | 在 Host 指挥下预取和回写。可在 FPGA 与主控驱动之间分配，基线无神经网络算力 |
| 共享 DDR | 权重、KV、跨节点中间结果和临时区 | 统一的字节地址空间，有容量和总带宽上限。由 Host 分配，经 Fabric 访问 |
| 虚拟 MCU | 私有存储池、指令上下文、事件槽、CPU、DMA、命令口和数据口 | 只能处理已发给自己的指令，读取已取得所有权的本地张量，通过窗口交换数据 |
| 仿真内核 | 虚拟时钟、事件队列、有限资源、可见性、日志与计数器 | 驱动目标系统时间，维持资源边界和可复现顺序，允许 PC 独立计算参考结果 |

一次跨节点传递依次经过**源节点本地 → 输出窗口 → DDR → 输入窗口 → 目的节点本地**。每段都要分配容量、取得所有权和支付传输成本。指令通道独立计时。未来若硬件支持直通或广播，可在交换服务中另加能力，并用相同输入和正确性门槛对照。

虚拟机按算子、批次和通信事务建模。PC 能使用高性能数值库，但目标 MCU 的本地数据、临时工作区和搬运路径必须真实可行。宿主指针不能进入协议，不能通过共享进程内存免费读取完整模型或另一节点的数据。ARM 指令用于指导内核和标定，不要求逐条模拟 Cortex-M7 寄存器或外设。

## WebUI 和调试侧接入

[WebUI](docs/WEBUI.md)提供模拟设备、共享路由、串口终端、任务与更新演练。真实运行时的状态与固件接入仍待外部协议及硬件。查看本轮 [Host 与 HAL 档案](docs/progress/linux-review.md) 或 [Qwen 单目录资料](docs/progress/webui-qwen.md) 使用只读入口，页面会区分归档声明和本次实际验证结果。

用户将提供独立调试板，通过硬件路由把 SWD 和串口接到指定 MCU。当前只保留[适配器接口](docs/DEBUG_ROUTER.md)，不指定控制协议。共用路径上的更新逐颗执行，每次选路都要核对实际目标。调试板未接入时，WebUI 使用模拟设备验收。

## STM32 一键生成与部署

固件工具从已验证的板型和节点配置生成独立工程及可复建的交叉编译产物。烧录、校验、复位和目标自检目前只能离线演练。已覆盖的异常与限制见[固件进度](docs/progress/firmware.md)。

[固件手册](docs/FIRMWARE.md)建议以 STM32CubeH7 和经过验证的 H723 模板作为 Linux 主路径，另接入 CubeMX 的 .ioc 导入及无界面重生成。可配置外设实例、引脚、时钟、DMA 流与请求、MDMA 通道、中断、内存和节点号。先交付独立的命令节点，再对接交换协议、数据通路和推理算子。

| 工作线 | 起点 | 完成标志 |
|---|---|---|
| PC 仿真 P1–P7 | 一个虚拟节点执行固定指令帧 | 硬件后端能重放同一计划，并报告与实测的差异 |
| 固件工具 FW1–FW5 | 板型配置、冲突检查和硬件能力导出 | 从配置生成可复建工程，完成指定节点的编译、烧录和实际功能验收 |
| 网页管理 UI1–UI4 | 模拟设备清单、状态总览和调试路由预留接口 | 共享调试板上可定位目标、通信、逐台更新并追踪每台的验收结果 |

三条工作线共享协议、硬件描述和验收向量。FW1 和 UI1 可与 P1 同期推进，固件工具无须等到 P7 才开始。普通 PC 构建不依赖 CubeMX、交叉工具链或真实硬件。

## 默认实验的资源边界

| 项目 | 起步配置 | 性质 |
|---|---|---|
| 节点 | 先 1 个，集成测试 4 个，扩展对比 8 个 | 可配置的规模 |
| STM32H723 | 520 MHz，Boost 关，ITCM 64 KiB，DTCM 128 KiB，AXI 320 KiB | 依据 [ST DS13313](https://www.st.com/resource/en/datasheet/dm00701028.pdf) 和 [RM0468](https://www.st.com/resource/en/reference_manual/dm00603761.pdf#page=139) 选择的实验档，另测 550 MHz 档 |
| 可规划张量池 | 每节点 256 KiB AXI 与 96 KiB DTCM，分别检查边界 | 已扣除建议预留量，待链接布局和实测修订 |
| 数据和命令 | 每节点一条 OctoSPI 类数据路径和独立 UART 命令路径 | 逻辑通路可换，板级参数未定 |
| Fabric 与 DDR | 8 个 64 KiB 窗口，1 GiB 共享 DDR | 合成实验预算，容量、端口和仲裁完全可换 |
| 数值 | 先 F32 参考，再 W8A8 整数点积配 F32 尺度、激活处理及 KV，后测 Q4 | 每种格式独立计入载荷、解包区和误差 |

[STM32H723 节点手册](docs/STM32H723.md)区分了芯片容量、可分配内存与实际 DMA 通路。[仿真手册](docs/SIMULATION.md)中的带宽和周期是为复算测试设的假设。没有板级测量前，报告只给对应配置下的模拟结果。

## 工程如何搭建

### 模块和依赖

PC 核心采用 C++20、CMake 和 CTest，Python 负责离线转换、独立参考与分析。**Linux 是首要开发、构建、测试和验收平台**，Windows 作为次要兼容目标。固件端只共享协议、算子契约及适合移植的数值逻辑。配置与实验清单用 UTF-8 JSON，大块张量用独立二进制映像。以下是计划目录，首次有真实内容时再建立。

| 建议位置 | 输入 → 输出 | 首次需要 |
|---|---|---|
| AGENTS.md、README.md、docs/ | 版本化设计和验收依据 | 当前已提供 |
| CMakeLists.txt、include/siant/ | 构建目标与对外稳定的类型、状态和接口 | P1 |
| src/core/、src/hardware/ | 时钟、事件、资源、池和节点状态 → 完成事件及统计 | P1，P2 再加 DMA、窗口、DDR、互联 |
| src/isa/、src/runtime/ | 帧和节点能力 → 校验后的批次、后端提交、应答和重试 | P1 |
| src/operators/、tests/ | 本地张量视图、立即数和显式工作区 → 输出与独立测试结果 | P1 先做搬运，P2 做 GEMV，P4 补全算子 |
| configs/hardware/、configs/experiments/、apps/simulator/ | 实验清单 → 一次可重复运行 | P1 |
| src/profiler/、apps/benchmark/ | 资源轨迹和样本 → 占用、带宽、延迟及拟合参数 | P1 记基本日志，P3 扩展时间线 |
| src/compiler/、src/scheduler/ | 图与张量表 → 分块、分配、依赖、批次 → 可提交顺序 | P3 从固定 GEMV 计划起步 |
| src/model/、configs/models/、tools/、apps/inference/ | 原始模型与输入 → DDR 映像、静态图、参考结果和 token 序列 | P4 从 Tiny 起步 |
| tools/firmware/、firmware/、configs/boards/、configs/firmware/、configs/targets/ | 板型与节点配置 → 工程与固件 → 下载和自检报告 | FW1 起，按任务建立 |
| apps/webui/、apps/manager/ | 设备清单、Host 事件与调试适配器 → 板卡状态、终端会话与部署任务 | UI1 起，先接模拟数据 |

数据流从模型适配器进入规划器。规划器先检查张量布局和每池峰值，再生成逻辑批次、窗口代次和前驱关系。调度器只选择已就绪的工作，运行时负责分配通信序号、提交、收回应答和标记可见性。每个后端都应提供能力查询、初始化、装载共享对象、提交批次、获取完成、读取已提交结果、排空与复位。真实硬件能力不足时重新规划或明确拒绝。

算子仅接受已校验的本地视图。事件内核无需认识模型层名称。剖析器订阅事件，不能改变排序。运行一次后保留解析后的配置、输入版本、计划、数值检查点、日志、资源统计和时间线。模型权重、实测原始数据与构建产物独立管理。

### 实施顺序与退出条件

| 阶段 | 按顺序交付 | 可独立判定的退出条件 |
|---|---|---|
| P1 单节点 | 本地池与越界检查 → 可重复事件队列 → 帧解析 → RESET、REPORT、FILL、COPY、NOP、HALT | 通过 FILL 收发向量、单帧时长、错误 CRC、重复序号、地址超界和非法状态测试 |
| P2 数据闭环 | DDR 对象 → 窗口与代次 → 同步/异步 DMA、WAIT、SIGNAL → DOT 与 GEMV | 微型 GEMV 正确写回 [9,10]，读 36 B 写 8 B，漏等、旧票据和过早回写均被拒绝 |
| P3 四节点 | 共享仲裁 → 静态分块和行分配 → 双缓冲 → 主控通信宏、I8 点积与 I32 累加及恢复尺度 | 完成 [4096² 联调用例](docs/SIMULATION.md)，逐项核验 4,096 个值、16,777,216 MAC、流量和帧数，并比较串行与流水方案 |
| P4 完整层 | 剩余 F32 原语 → 量化 → RoPE、GQA、在线注意力、残差与 SwiGLU | 两套 Tiny 用例均通过，逐层检查 prefill、单步 decode、分块及单/多节点一致性 |
| P5 真实模型 | 转换与装载 → 静态图和 KV 管理 → tokenizer、生成循环、采样 | SmolLM2-135M 固定版本及输入下先对齐强制前缀，再比较 greedy 序列。分别报告 Q8 内核误差和模型质量变化 |
| P6 设计对比 | 同一输入扫描节点数、带宽、窗口、切块、常驻策略及 INT4 | 报告 TTFT、稳态速度、内存、争用和重叠，能用轨迹解释瓶颈。单列 Qwen3.5 文本扩展验证 |
| P7 真机迁移 | 单节点内核与命令解释器 → 互联适配 → 多节点 → 标定 | 同一计划在兼容配置下可重放。报告逐层误差、实测与预测偏差，保存未参与拟合的验证集 |

P1 至 P3 可用人工编排的固定程序。P4 才开始自动图降低。为避免把调度问题和数值问题混在一起，首次联调先运行 Functional，分别用独立参考核对每一步，再运行 Full，对同一计划回放 Timing 并检查事务、资源和时长。每新增一条原语至少增加正常、边界和非法三类用例。

## 已确认的决策

D1–D7 已由项目负责人确认。D6 以 Linux 优先为准。其余决策按原建议执行。以下是工程基线，验收时仍需区分实验配置、芯片限制与真实测量值。修改实验参数时保留基准用例以便比较。

| 编号 | 决策范围 | 已确认的基线 | 执行说明 |
|---|---|---|---|
| D1 | 模型与范围 | 先 Tiny，再 SmolLM2-135M 基础版、batch=1、512 个位置、greedy。Qwen3.5-0.8B 先规划文本扩展 | 混合注意力、卷积与递推状态需要独立验证，v0.1 不宣称支持 Qwen |
| D2 | MCU 运行档 | 按 xE 的 Flash 预算、单数据口、520 MHz、分区 00 起步。550 MHz 单列 | 实机按实际料号和选项字节复核，Boost 档记录 TCM ECC 差异 |
| D3 | 互联和容量 | 四节点基准使用独立命令和数据口、8×64 KiB 窗口、1 GiB DDR | P1 先用单节点，P3 验证四节点。交换服务可替换，不绑定 FPGA 型号 |
| D4 | 第一版指令接口 | 32 B 定长记录，MCU 每批至多 16 条，每端点停等，跨节点宏由 Host 展开 | 以 ISA 的报文和行为为兼容基准。扩展指令需版本化 |
| D5 | 精度、存储与量化质量 | F32 对照，W8A8 对称逐行，I32 累加，F32 KV。Q4 放到 P6 | 区分整数内核正确性和模型量化质量，保存固定前缀对比 |
| D6 | 工程技术栈 | **Linux 优先**，C++20、CMake、CTest、Python 参考、JSON 配置 | Linux 运行构建与回归，Windows 保持可移植性，不作为首次交付前置条件 |
| D7 | 优化目标 | 正确性和资源边界先过关，再比较单流稳态 tokens/s，同时报告 TTFT、占用与成本 | 耗时假设与板测分开，无功耗测量时保留空值 |

## 文档维护

README 记录目标、阶段和项目决策。[开发手册](docs/DEVELOPMENT.md)定义工程接口和 Linux 验收流程，[交接单](docs/HANDOFF.md)记录实际完成度。协议字段由 [ISA](docs/ISA.md) 维护，张量与数值由[算子规范](docs/OPERATORS.md)维护，计时与实验由[仿真手册](docs/SIMULATION.md)维护，芯片约束由[硬件手册](docs/STM32H723.md)维护，实板配置和交叉构建由[固件手册](docs/FIRMWARE.md)维护。网页行为与调试接口分别查阅 [WebUI](docs/WEBUI.md) 和[调试路由](docs/DEBUG_ROUTER.md)。每次更改运行入口时同步更新本页和交接单。
