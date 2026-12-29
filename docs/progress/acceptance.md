# Linux 联合验收与实板交接

## 该怎样读这些结果

1. [八个 H723ZE 工程](boards.md)核对了工程配置、芯片封装、交叉编译、链接结果和模拟启动。四节点数值闭环既有独立的原生测试镜像，也从两路 CubeMX 工程生成的代码重链接过 HAL 测试镜像。所有镜像均未烧录。
2. [模型记录](models.md)区分同序 F32、原生 Transformers、量化模型和文本质量。短程 M7 复查七位置完整生成与九位置注意力子任务，后续增加两路 512 位置连续运行与 216 个独立区间。见[最新复核范围与原件索引](linux-review.md)。原生框架逐项超差仍保留。
3. 本页统计实际执行的测试。用例通过表示预期行为得到验证，包含主动拒绝错误输入的测试。合成吞吐、CPU 模型、循环计数器和资源上界不能替代硬件实测。

### 源码与调度

原始设计在 Git 标签 `design-v0.1`。共同开发规则在[并行分工](../PARALLEL.md)。三条工作线使用同一个 Linux 仓库的独立 Git 工作树。先在分支构建和提交，再在新的集成副本中审查并合并。协调者复验相同文件树后，只对干净且符合预期基线的主线和开发分支做快进同步。

| 工作线 | 本轮进入主线的行为 | 详细记录 |
|---|---|---|
| `dev/sim` | `c37c842` 取消同刻重试，`d5df46f` 争用网格，`4ece094` 带宽扫描，`9e171a7` 逐位置出计划 | [模拟器](sim.md) |
| `dev/firmware` | `a85ed06` 修复 TX 忙时覆盖和 USART DMA 握手，`40512b2` 串口资源，`7ff36f2` 窗口映射，`2cba32a` HAL 初始化，`ab300c8` 原生反馈，`de6f4b9` 四节点 HAL | [固件](firmware.md) |
| `dev/webui` | `743e44f` 按验收总表绑定时钟复核结果，`4fbc016` 从终端取得会话租约后捕获重连流量 | [管理台](webui.md) |
| 集成 | `61a1f92` 验收清单与引脚核查，`e7aba6f` 集成三线，`a695d19` 精确分解超差，`53155b3` 长贪心，`66fb89c` 逐类运算，`93ac969` 原生框架，`014c282` 数据口，`902ef1f` 归档，`5690a73` HAL19，`b5ea543` 实时选词，`abf2fd1` 三路复核，`ca7983f` 两路 HAL 互证，`dc076eb` 五路核对，`3c78dcc` 长程固件控制器 | [模型](models.md)和[板卡](boards.md) |

在实际维护时，用 `git worktree list` 核对路径。各工作树的 `build/`、`runs/`、`out/` 互相独立，验收工具可用 `--assets` 显式引用主工作树里的实验数据。主线不跟踪厂商软件、模型权重、编译文件或实验输出。原始图片目录未加入此次提交。

## 一次复核当前提交

从 Linux 仓库根目录执行。每次选择新目录。前五项无需大型模型、CubeMX 或探针。`offline` 与 `cross` 需要本地 npm 缓存和 Playwright Chromium。`cross` 还需要 Arm GNU 工具链。资源充足时可以调高 `--jobs`。长时间回放 M7 时建议串行调度多个大型任务，避免宿主超时。

后文部分命令会复用 `lab/build`，本页示例保留构建目录。若只需验收和打包，用[紧凑执行命令](linux-review.md)的 `--compact`，无论成功与否都回收此次临时构建树。

```sh
mkdir -p runs
out=$(mktemp -d "$PWD/runs/test.XXXXXXXX")
for preset in release debug sanitize offline cross
do
  python3 -B tools/acceptance.py --preset "$preset" --jobs 2 --output "$out/$preset" || exit 1
done
```

服务器已有完整实验布局。下方命令包含三项实际调用 **Linux CubeMX** 的串行测试，其余包使用本地缓存。需要重做生成与取消测试时保留 `--rebuild`，只做现存归档与代码的核对时可以去掉。管理服务和浏览器测试只使用回环地址。

```sh
python3 -B tools/acceptance.py --preset cross --assets "$PWD" --rebuild \
  --jobs 2 --output "$out/lab"
cat "$out/lab/acceptance.json"
```

[验收程序](../../tools/acceptance.py)读取当前提交，`git archive` 到新的 `source/`，不带未提交修改。新建构建目录，按需执行离线 `npm ci`。逐项比较 CTest 清单与 JUnit 实际名称，拒绝跳过、重复、缺失或报错的用例。管理台另解析 Node 的明细，核对通过数、失败、取消、跳过和待办。任一步失败保留日志，不写成功回执。`acceptance.json` 记录版本、源码快照摘要、用例数及日志和 XML 的 SHA-256。

[实验目录表](../../configs/acceptance/linux-lab.json)按 `cmake`、`web` 列出本次提交的完整输入，在验收时检查路径与成组资料的对应关系。换服务器时可另存并按实际布局修改各条相对路径，追加 `--inputs /path/to/local.json`。这些路径指向可执行的工具、模型和本地证据，只使用可信输入。需要保留的配对有三组。

- `CUBE_IOC` 是 `CUBES/hal-command-rx0/SiANT_H723ZE/SiANT_H723ZE.ioc`。旧命令套件使用旧目录层级的路径。早期一次复测中把另一路径下生成的文件传给了此测试，导致 154/155。两份文件相差 3 字节，重新配对并将校验前移后恢复通过。
- `CLOCKS` 的 `acceptance_sha256` 必须对应 `SUITE/acceptance.json`。
- `CLOCKS_ALT` 必须绑定 `SUITE_ALT`。不得把相同芯片或相同 BIN 当作可以互换整套记录的凭据。

### 历史独立构建（3c78dcc）

源码提交 `3c78dcc`。服务器按配置保存 `runs/3c78dcc/acceptance/` 下的回执、JUnit 和分步日志。下面各行是不同构建的重复覆盖，不能相加作为唯一测试数。Node 项已包含在该行的 `webui.offline` 一项 CTest 中。另列的三次 CubeMX 测试发生在 CTest 之后。

| 配置 | CTest 通过 | Node 通过 | Linux CubeMX 额外通过 |
|---|---:|---:|---:|
| Release | 81/81 | — | — |
| Debug | 81/81 | — | — |
| ASan 与 UBSan | 81/81 | — | — |
| Offline | 105/105 | 194/194 | — |
| Cross | 110/110 | 194/194 | — |
| Cross，带完整实验输入 | 174/174 | 194/194 | 3/3 |

这里未执行真实探针、串口、擦写、路由和功耗实验。外部框架严格质量脚本有单独的失败状态，详见[数值边界](models.md)。运行完整实模型长序列需另用该页命令。普通 CTest 不会自动执行数小时的容量扫描。

2026-12-27 从独立克隆重新导出 `3c78dcc`，Release 与 ASan、UBSan 两组各通过 81/81。逐一核对上面六组回执、测试清单、JUnit 与日志摘要，并确认完整配置的 67 项本地输入均存在。复跑 README 的 P1、P2、P3 后，数值与虚拟耗时符合预期，三份事件记录、P2 和 P3 的计划及 P3 轨迹与候选档案逐字节相同。

额外的 Sanitizer 复测首次在受 `ptrace` 限制的环境运行，15 项通过，66 项失败。65 项直接报告 LeakSanitizer 无法运行，另 1 项 `p4.compute_bridge` 的测试程序捕获了子进程输出，单独复现时读取到相同诊断。保留该次失败记录，在 Linux 宿主机另建目录重新导出、构建并测试，保持 `detect_leaks=1` 与两类检测的失败即停设置。两次日志和 JUnit 分别在 `runs/resume-20261227/retests/clean-sanitize/` 与同级的 `clean-sanitize-host/`，可在 `runs/resume-20261227/` 执行 `sha256sum -c --quiet retests.sha256` 复核。

当前完整复测按提交和配置分目录，见 `runs/<提交前七位>/post-merge/<配置>/acceptance.json` 与同级 `ctest.xml`。Linux CubeMX 复建结果在 `lab/rebuild.log`。

### 归档与版本

- 正式测试时使用的版本为 `3c78dcc68a35a18dbedf676f52877bf26577ebd9`，其 `git archive --format=tar` 的 SHA-256 是 `c94c8cbbdecc61ceeca2db980cd5a0fccb431fb8704015f415149513611f4253`。之前的 `dc076eb` 也做过 Release、Debug、Offline 与 Cross 四次独立验收，对应 80、80、104 和 109 项通过。两组结果有重复覆盖。
- 联合验收包保留原始短程、长程和板卡摘要及复核脚本。长期归档不含厂商安装文件、权重和完整中间数组，复算原值需在保留实验文件的服务器上完成。静态 HTML 可直接检索引脚、工程、时钟、模型和生成过程。

## 模拟器与真实固件代码之间的检查

### 同刻重试和可见性

故障注入中，已收到成功应答的请求若在同一时刻获得共享控制口，必须撤销尚未发出的重试。旧执行会在 34,960 ns 误报 `WINDOW`。修复后，四节点反例在第 16 批、1,179,763 ns 根据注入的 1 ns 应答预算超时。没有提前执行依赖 STORE 的 FLUSH，未提交的 DDR 输出仍不可读。独立扫描 4,968 组，1,826 组成功，3,142 组按预算超时。对照还核对了 45,959 个请求、38,281 个应答、资源互斥与完成顺序。

对照修复前的 `89faa13`，下表三组无重试实验的时间和批次内容或摘要不变。这里每个数都是虚拟纳秒。

| 算例 | 批次 | ns |
|---|---:|---:|
| P3 四节点 W8A8 | 548 | 104,242,505 |
| Tiny Dense | 3,525 | 254,050,815 |
| SmolLM2 W8A8 合批，两位置 | 19,172 | 3,010,942,758 |

### 四节点控制与计算

一次实验有四个计算节点和八扇窗口。先导出请求和期望应答，独立 C 端点执行，再对相同记录运行 ARM 测试镜像。控制端由宿主 C 实现。计算端使用 Unicorn 2.1.4 的 Cortex-M7、合成 MMIO 和真实编译的驱动。三条路径分别是直连调用、原生 USART3 经 DMA1 Stream 0 和 Stream 2 收包，TX 均用 Stream 1。模拟硬件不会证明外部交换协议、引脚或板上 DMA 的实际行为。

单独的 `runs/aa890c9/cluster7.json` 含 18 组宿主 C 端点结果。12 组 Tiny 五位置，另 6 组基准 SmolLM2 七位置。流水和合批的工作负载为 393,803 与 275,636 批，各计入 9 个用例每例 16 个额外帧后为 393,947 与 275,780 帧。每种调度检查相同数值位置。统计中的“工作负载”包括控制端与 MCU 端，ARM 帧数单列计算节点的帧。

本次固定回放在 Linux 的 `runs/lab-h723-v3/combined.json` 汇总。该文件的 SHA-256 为 `c35fc321ef212a05ed647a86329cb29da762bcb7cc7d9119b7ccd874c5733827`。每个用例在三种 M7 路径上各运行一次。表中批次、帧、分段和检查点只按独立用例计一次。Tiny 两套各用 F32、W8A8 和 W4A8。真实模型包括三套基准、两套通道缩放和一套逐行拟合映像。

| 输入 | 用例 | M7 路径 | 流水批次 | 合批批次 | MCU 应答帧 | DMA 分段 | 检查点 | 检查字节 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Tiny，两套模型 × 5 位置 | 12 | 36 | 20,010 | 13,668 | 12,550 | 16,424 | 1,140 | 107,520 |
| SmolLM2，六个映像 × 1 位置 | 12 | 36 | 96,053 | 66,182 | 63,803 | 567,656 | 3,996 | 7,059,456 |
| SmolLM2，六个映像 × 7 位置 | 12 | 36 | 672,371 | 463,274 | 446,045 | 3,973,592 | 27,972 | 49,416,192 |

与历史固件逐项比较 36 个用例、108 条路径。核对输入、读取内容、应答摘要、传输账本与每条路径的统计。跨版本只排除宿主墙钟时间和重建串口 ELF 的摘要，旧版、新版摘要均保留。另对前述 18 个独立宿主用例执行比对。

**两次宿主超时与复验。** `runs/cdaa7e0/canonical.log` 在历史七位置组完成 16/18 后，子进程达到 4,200 s 的保护时限。`runs/lab-h723-v3/arm-canonical-1.log` 在新的一位置组完成 7/18 后遇到 600 s 时限。两次都还有 F32 流水串口任务未完成。保留原失败日志，分别在原来的版本上调整宿主任务排程并整组复测。`canonical-retry.log` 和 `arm-canonical-1-serial.log` 均有 18/18 条匹配记录。没有复用未完成的成功片段或放宽超时条件。宿主运行用时不计入目标芯片时序。

下面的命令在前述完整交叉构建完成后执行，使用仓库根目录中的测试源码和局部生成的回放库。只运行 `check_cluster_replay.py` 可先检查 C 端点。加上 `--strict` 会启用已知短前缀摘要的附加断言。M7 复验单例也会运行同一 C 对照。较长前缀需要给临时捕获留足空间，每个任务最多约 1.2 GiB，运行时依赖服务器 CPU 和内存负载。

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
v="$PWD/build/model-venv/bin/python"
b="$out/lab/build"
driver="$b/tests/firmware/libsiant-fw-replay.so"
exporter="$b/bin/siant-export-replay"
st="$PWD/out/st"
wheel="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
images="$PWD/out/models/93efa2f097d5"
"$v" -B tests/integration/check_cluster_replay.py --strict --positions 7 \
  --images "$images" --driver "$driver" --exporter "$exporter" \
  --output "$out/cluster7.json" --scratch "$out"
"$v" -B tests/integration/check_arm_replay.py --transport all --jobs 1 \
  --driver "$driver" --exporter "$exporter" --st-root "$st" --wheel "$wheel" \
  --output "$out/arm-tiny.json" --scratch "$out"
```

若要完整跑 6 个真实镜像，把下列命令作为单独的长任务。固定的 7 个词元 ID 见[模型输入](models.md#tiny-与-smollm2)。一位置用 `--ordered` 明确启用参考计算。每个位置的独立有序参考按投影、旋转、KV、注意力结果、残差和 logits 核对 333 个读取点共 588,288 B。程序检查控制与计算端点、帧顺序、DMA 分段、应答、传输摘要、模型中的 UART 收发字节和接收环回绕次数。任一路径失败时不输出成功 JSON。

```sh
for positions in 1 7
do
  for family in canonical balanced fitted
  do
    case "$family" in
      canonical) model="$images"; set -- --precisions f32 w8a8 w4a8 ;;
      balanced) model="$PWD/out/models/smollm2-channel-v1"; set -- --balanced --precisions w8a8 w4a8 ;;
      fitted) model="$PWD/out/models/smollm2-w4-row-v1"; set -- --row-fit --precisions w4a8 ;;
    esac
    "$v" -B tests/integration/check_arm_replay.py --ordered --real-only \
      --positions "$positions" --images "$model" "$@" --transport all --jobs 1 \
      --driver "$driver" --exporter "$exporter" --st-root "$st" --wheel "$wheel" \
      --output "$out/arm-$family-$positions.json" --scratch "$out" || exit 1
  done
done
```

### 实时选词和四节点 HAL 初始化

固定回放先知道所有输入。另一组测试从提示开始，让下一步依赖当前固件写回的字节。[控制器](../../tests/integration/firmware_feedback.py)按下列顺序工作。

1. [C++ 引擎](../../tests/simulator/feedback_engine.cpp)在一个会话中驻留 KV，只逐条接受 `prefill ID`、`decode ID` 或 `stop` 请求。引擎提供当前这一步的指令、期望应答和检查点，不负责采样。
2. C 或四个 Cortex-M7 执行指令，控制端完成交换、STORE 和 FLUSH。控制器检查每帧的 CRC、状态和次序，逐字节比较 DDR 实际读回，并另外记录同一份实际数据。最后一个对象必须是完整、连续、无重复的 logits。实际模型需要三次连续读取，每次 65,536 B。
3. 集群空闲后，主控按小端 F32 解读这些字节。遇到 NaN、无穷大、截断或布局不符时停止。取最大分数，同分取最小 ID。读入最后一个提示词元后才输出首个预测。只回送仍然需要的词元，EOS 和达到上限的末词元不再反馈。
4. 会话结束后，用真实输入历史重新导出静态指令并再次执行 C 固件，核对布局、命令、应答、各位置检查点、传输计数和完整轨迹摘要。Tiny 独立解码器每步从头计算前缀，按原约定核对数值容差和首选。SmolLM2 的有序 CPU 解码器独立生成，核对每步 147,072 个 F32 的摘要、首位和次位分数的原始码字。`integration.feedback_arm` 还用真实输出验证 21 类损坏的记录会被拒绝。

**宿主 C 故障注入。** 另行保留了 `runs/dc076eb/faults/boundary_probe.py`、`all.json` 和 `tiny.json`。在真实 C 解释器返回后更改读取副本，记录每次提交的输入和采样。六种 Tiny Dense 调度和精度组合、基准 W4A8 合批各运行一次正常对照，再分别模拟应答缺失、应答 CRC 破坏、层数据改动、把未选中的分数改成巨大有限值、截断 logits、集群忙和首次回送后破坏读回。49 次故障都在下一次提交前被拒绝，子进程回收且释放会话。测试脚本使用同一工程内的 `--source "$PWD" --build "$b" --manifest "$images/w4a8/manifest.json" --output "$out/live-faults.json"`，不更改原始权重。

**三种原生测试路径和两种 HAL 路径。** 每种模型与调度组合用相同提示独立启动五次四节点验证。前三次沿用前述直连及原生串口的 M7 端口。另两次从同一份已验证的 Linux 归档分别取出 RX0 和 RX2 工程，重新编译，核对嵌套 `SiANT_H723ZE/SiANT_H723ZE.ioc`、原工程源码、资源报告和四种构建产物。在每路独立的四颗模拟 CPU 上调用 `ExitRun0Mode`、`SystemInit`、`main`，执行 ST 的 MSP、HAL UART 和 HAL OSPI 初始化。四颗均采用 OCTOSPI1、MDMA 通道 0 和 19 位线性窗口。每颗的 24 个时钟寄存器、USART3 环绕次数、中断号、MDMA 分段和最终诊断字分别核对。两路 HAL 每路另有 16 项篡改检查。

这些测试用无复位向量的独立 ELF，测试包装函数在绑定时分配 0–3 号逻辑节点。节点身份分配、外部设备、交换服务、寄存器触发、中断和 DMA 传输仍是测试环境。真实指令在 CPU 模型中执行，结果不能证明外部总线协议、电气特性、复位启动或板上速度。两种 OSPI 配置的区别见[板卡核对](boards.md#19-位地址能否完整覆盖-8-扇窗口)。

| 已验证组合 | 调度用例 | 原生与 HAL 路径 | 执行位置 | 工作批次 | MCU 应答帧 | MDMA 分段 | 数值对照项 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Tiny Zero 与 Dense | 12 | 60 | 48 | 26,808 | 9,992 | 13,072 | 21,504 |
| SmolLM2，六个映像 | 12 | 60 | 84 | 1,135,645 | 446,045 | 3,973,592 | 12,354,048 |

上表的原生与 HAL 路径是实际运行次数，其余覆盖量按每个调度用例计一次，避免五路重复累加。Tiny Zero 的提示为 `[2,5,0]`，首个输出 `0` 后结束。Tiny Dense 的提示为 `[2,5,7]`，F32 与 W8A8 输出 `[7,21,21]`，W4A8 输出 `[7,18,18]`。同一模型切换调度方式时，选词和数据未变。

六个真实映像共用提示 `The capital of France is`，给出 3 个新词元，实际执行 7 个位置。下列文本由已校验的分词器还原。按相同 ID 做数值复核不代表文本回答正确。

| 映像 | 三个输出 ID | 续写文本 |
|---|---|---|
| 基准 F32、基准 W8A8、通道缩放 W8A8、拟合 W4A8 | `260,3575,282` | `the capital of` |
| 基准 W4A8 | `3807,281,260` | `located in the` |
| 通道缩放 W4A8 | `253,2240,282` | `a city of` |

**HAL 流水任务的超时、暂停与复验。** SmolLM2 基准 F32 的 HAL RX0 首次在多组模拟同时运行时触发 4,200 秒的宿主保护时限。原日志为 `runs/ca7983f/hal-feedback/retry-history/canonical-f32-pipeline-rx0.1.log`。随后应用户要求暂停了正在运行的 RX0 和 RX2，暂停前后日志保留在 `runs/pause-20261227/paused-logs/`。三次尝试都没有成功 JSON，不计入表内，也不据此判断数值差异。

2026-12-27 恢复后，沿用 `ca7983f` 的源码、构建产物、原始输入和相同保护时限，先 RX0 再 RX2，各自从头执行。每路各出现一条 `matched HAL19`，各有 81,054 次 MCU 应答，均输出 `[260,3575,282]`。逐步读回和传输账本与对应原生路径匹配。启动、结束和结果摘要在 `runs/resume-20261227/hal.log`。这些宿主时刻不参与虚拟时序计算。

按原始报告重建了 24 份原生和 48 份 HAL 成功日志，逐字节核对其中 120 条路径的匹配行。原生报告的 21 个反例均被拒绝。另对 48 份 HAL 报告各做 16 项篡改检查，768 项均被拒绝。在临时目录验证了 14 个截断、重复或误配的日志，核验器全部拒绝。`routes.json` 的 SHA-256 为 `ef02a03db0277724f8e5ab55e2572285cc0ab228ba13815036a51ebccfa7b3a0`。

服务器目录 `runs/b5ea543/feedback/` 保存原生路径、原始记录和 512 位置档案的前七步复核。`prefix/extract.py` 从六份完整原始数据流中按固件读序重排 6,177,024 个 F32，九位有效数字与零符号往返验证通过，逐位置摘要与新生成结果一致。原 512 位置使用流水调度和常驻归一化参数，短闭环使用流式参数。Timing 只有复用词元和时序，不能给出独立数值摘要。`runs/ca7983f/hal-feedback/` 保存 HAL 记录与两套汇总。

具备完整实验输入时，可在原服务器直接复算汇总。该步骤只需 Python 标准库，不启动仿真。另加 `--tiny-only` 只读 Tiny 子集。

```sh
python3 -B tests/integration/feedback_routes.py \
  --native runs/b5ea543/feedback --hal runs/ca7983f/hal-feedback \
  --suite out/st/h723ze-suite-v3
```

下方命令在前面完整实验构建之后执行，复做一组 W4A8。可只保留第一条 `"$v"` 命令，去掉 `--transport all --st-root "$st" --wheel "$wheel"`，仅运行 C 固件、独立 CPU 参考与事后重放。

```sh
work=$(mktemp -d "$out/feedback.XXXXXXXX")
set -- --engine "$b/bin/siant-feedback-engine" --driver "$driver" \
  --exporter "$exporter" --model smollm2 --precision w4a8 --schedule paired \
  --manifest "$images/w4a8/manifest.json" --scratch "$work"
"$v" -B tests/integration/check_feedback.py "$@" \
  --transport all --st-root "$st" --wheel "$wheel" \
  --output "$work/canonical-w4a8-paired.json"
for rx in 0 2
do
  "$v" -B tests/integration/check_hal_feedback.py "$@" \
    --st-root "$st" --wheel "$wheel" --suite "$st/h723ze-suite-v3" \
    --rx "$rx" --output "$work/canonical-w4a8-paired-rx$rx.json" || exit 1
done
```

所有汇总使用同一命名规则，原生三路合并为 `<模型组>-<精度>-<调度>.json`，两路 HAL 分别追加 `-rx0`、`-rx2`。模型组为 `tiny-zero`、`tiny-dense`、`canonical`、`balanced` 或 `fitted`，可用的镜像组合见[模型验证](models.md)。Tiny 不传 `--manifest`。各 ELF 和动态库只能使用本机可信编译产物。

### 宿主 C 固件连续生成到 512 位置

六套 SmolLM2 映像各执行流水和合批两种调度。12 次都完成了 512 个位置，每次产生 508 个新词元。**这里的四个计算节点运行编译成 Linux 动态库的 C 固件**，每个节点独立持有本地状态，交换控制端也在宿主执行。与这批实验同期的 M7 短测覆盖前 7 个位置。后续[两个独立 M7 长程实验](linux-review.md)分别完整执行了 512 个位置。

[长程控制器](../../tests/integration/firmware_512.py)从已锁定的模型清单重算对象布局、初始数据和每层 K、V 的读取地址，按实际帧执行并核对状态、序号及检查点。每位置最多 65,536 个工作批次，核对 333 个检查点，控制台数据上限 96 MiB。控制器只接收当前输入，没有后续词元轨迹参数。前 5 个输入来自提示，此后每次等集群空闲，读回全部分数，把选出的 ID 作为下次输入。508 个输出中，前 507 个回送，最后一个直接返回。该批固定测试预期不会提前遇到 EOS，提前结束时不发布完整报告。

实验脚本先在 `dc076eb` 上固定，`3c78dcc` 将相同的控制器与[边界测试](../../tests/integration/test_firmware_512.py)纳入仓库。两次构建的反馈引擎、导出器、导出引擎和固件库摘要均相同。`integration.feedback_512_guards` 不依赖模型，覆盖 12 个正常、边界和失败用例。完整配置下的 `integration.feedback_512_prefix` 另用两个控制器生成七位置结果，核对整个宿主报告。

#### 与完整参考交叉核对

Linux 的 `runs/dc076eb/long/` 保存实验脚本、原始日志、逐步输出和总表。`check512.py` 逐行读取 `runs/53155b3/greedy/` 的六份 Full 档案，按固件读回顺序恢复小端 F32，复核九位有效数字与零的符号。独立提取共 451,805,184 个值，包含 7 个负零。另一读取器专门复核了这些坐标和每组的最后两步。两个读取器共拒绝 54 个错误输入。

每套映像的两种调度均与对应的 Full 档案核对。逐步的输入和输出 ID、首位与次位的 F32 字节、全部检查点与 logits 的摘要、整次读回摘要均匹配。前 7 个位置还与短程闭环逐项核对。Timing 只提供控制、时序和回放 ID，不计入数值对照。

#### 注意力分块对批次和传输量的影响

在长测完成前按单位置计数和分块规则保存 `expected.json`。每层有 3 个 KV 头，每个 K 或 V 行占 64 × 4 B。每多一个历史位置，每步多读取 30 × 3 × 2 × 256 = 46,080 B。一次长测读取 KV 共 6,051,594,240 B，写入 23,592,960 B。所有对象每步写入 1,468,416 B，512 步合计 751,828,992 B。

[注意力调度](../../src/scheduler/transformer.cpp)每 128 行增加一块。每层每个 KV 头多发两条 PREFETCH、两条 LOAD 和三条 ATT_STEP。各查询头只在最后一块执行一次 ATT_END。流水调度增加 2 个控制批次和 3 个计算批次，合批调度将计算指令放在同一批。全模型每跨一道边界分别多出 450 和 270 批。节点 0、1、2 各负责一组 KV，节点 3 没有分配额外的 KV 头。

| 精度与调度 | 0–127 每步 | 128–255 每步 | 256–383 每步 | 384–511 每步 | 整次工作批次 | 读入 B | DMA 分段 |
|---|---:|---:|---:|---:|---:|---:|---:|
| F32 流水 | 24,963 | 25,413 | 25,863 | 26,313 | 13,126,656 | 283,279,491,072 | 71,500,288 |
| F32 合批 | 18,252 | 18,522 | 18,792 | 19,062 | 9,552,384 | 282,808,025,088 | 70,979,584 |
| W8A8 流水 | 14,218 | 14,668 | 15,118 | 15,568 | 7,625,216 | 77,136,693,248 | 20,784,128 |
| W8A8 合批 | 9,586 | 9,856 | 10,126 | 10,396 | 5,115,392 | 76,665,227,264 | 20,201,984 |
| W4A8 流水 | 14,218 | 14,668 | 15,118 | 15,568 | 7,625,216 | 49,957,603,328 | 14,210,048 |
| W4A8 合批 | 9,586 | 9,856 | 10,126 | 10,396 | 5,115,392 | 49,486,137,344 | 13,566,464 |

同一精度的流量不随本次转换方案改变。12 次执行共 6,144 个位置、86,382,080 个工作批次、34,276,960 次 MCU 应答、307,781,632 段 DMA。2,045,952 个检查点实际读回 3,614,441,472 B，比较 903,610,368 个 F32，已包含两种调度。统一复算的 `summary.json` 的 SHA-256 为 `cd1e65be5197acda6064539d8b8b9e6f22de3ac10e727573b08f64a1960f5d7f`。

**合批的实际变化。** 每套映像下的两种调度都输出相同的 508 个 ID。相较流水调度，F32 合批少 3,574,272 批（27.23%），W8A8 和 W4A8 各少 2,509,824 批（32.91%）。每次都少读 471,465,984 B，占三种精度流水读取量的 0.17%、0.61% 和 0.94%。合批主要减少发令次数，还需单独核对搬运时间。不能将批次数降幅当作推理提速比例。

原 Full 和 Timing 档案采用流水调度并常驻归一化参数。61 个 576 维 F32 向量首次共读 140,544 B。之后每步复用 61 次，每次各省一批 PREFETCH 和一批 LOAD，累计省下 62,342 批和 71,817,984 B。扣除该差异后，六套档案逐位置的首末批号及整次命令、应答、DDR、数据链路、归一化与 KV 字节数均吻合。换算只解释字节和批次。

**错误输入。** 对 F32 流水和基准 W4A8 合批各构造 39 个改动副本，覆盖保留总数但错移分块位置、调换节点控制批次、修改末位置分数和摘要、额外回送末词元及日志失配。两份原记录均通过，78 个反例全部被拒绝。

#### 复现长程核验

在保留实验文件的 Linux 仓库根目录运行。前两条核验命令只读取归档与源码。后两条还会重新读取六份原始浮点数组，不会重新执行推理。

```sh
lab="$PWD/runs/dc076eb/long"
source512="$PWD/runs/53155b3/greedy"
prefix="$PWD/runs/b5ea543/feedback/prefix/prefix.json"
python3 -B -S "$lab/long_review.py" --root "$PWD" --source "$PWD"
python3 -B -S "$lab/check_long_review.py" --root "$PWD" --source "$PWD" --name canonical-f32 --plan pipeline
python3 -B -S "$lab/check512.py" "$source512" "$prefix" "$lab/full512.json" --check
python3 -B -S "$lab/verify_tail.py" "$source512" "$prefix" "$lab/full512.json" \
  f210894145bbb3a6a5982886ea17a7b5a86b699f6481fd24512e2539ff8ff590
```

需要重新执行一个长程用例时，先完成本页的完整交叉构建和变量赋值。请为输出选择新文件。长程控制器只保留逐步摘要和计数，无需保存几百万批命令的完整中间流。

```sh
python3 -B tests/integration/test_firmware_512.py --source "$PWD"
python3 -I -B tests/integration/firmware_512.py --source "$PWD" --build "$b" \
  --manifest "$images/w4a8/manifest.json" --schedule paired \
  --output "$out/canonical-w4a8-paired.json"
```

### M7 注意力分块复核

七个位置的完整解码器只需一个注意力块。为检查后续块的状态衔接，另用相同的两套 HAL 测试 ELF 跑注意力子任务。固定零基位置 0、6、127、128、255、256、383、384、511。位置 128 包含第 129 个键，首块 128 行加第二块 1 行。位置 511 有四个完整块。每组先以实际轮次装载查询和相应历史，按 64 通道做在线注意力，最后读回结果。其他层内算子不在本试验中重复执行。

**输入和独立对照。** 六套 Full 的 K、V 按层、KV 头、历史位置、通道排列，查询取施加旋转编码后的 `q_rope`。提取器逐位置复原全程摘要，第二个程序用独立的 C 偏移算法检查所选位置的 38,880 个向量。交换头顺序及破坏末字节的 24 个反例均被定位。七个负零出现在未选中的查询向量中，导出的四个数组均未遇到负零。独立 CPU 有序 F32 与档案的 933,120 个结果逐位一致，双精度稠密 softmax 与 F32 的最大绝对差为 0.000014592734。双精度值用于分析舍入，不改变通过标准。

四颗 M7 各自执行初始化、REPORT 和 RESET。节点 0 至 2 各负责一组 KV 和三个查询头，节点 3 不接收工作指令。每次只取当前行及以前的行，K 与 V 分用两个窗口，结果先 STORE 再 FLUSH。执行沙箱只拿到 K、V 和查询，预期答案由沙箱外的检查器保管。每条路径覆盖九个位置的全部 30 层，读回 810 组，每组 768 B。每次另用全新的实例，在位置 128 的第 0 层拒绝缺少开始标志、重复开始、改变缩放和重复结束，拒绝保留输出前和 FLUSH 前读取，并验证恢复后的 768 B。

下表每行是一个映像在一个 RX 配置下的一次运行。工作帧不含初始化。两种调度实际执行相同的 13,500 条计算节点工作指令，包括 5,670 条 `ATT_STEP` 和 2,430 条 `ATT_END`。读取字节包括查询和历史数据。

| 调度 | M7 工作帧 | USART 接收字节，含启动 | DMA 提交 | DMA 分段 | 读入字节 | 写回字节 |
|---|---:|---:|---:|---:|---:|---:|
| 流水 | 8,100 | 594,416 | 5,400 | 25,560 | 95,500,800 | 622,080 |
| 合批 | 3,510 | 502,616 | 5,400 | 25,560 | 95,500,800 | 622,080 |

六套映像、两种调度和两个 RX 流共 24 份报告。合计 3,732,480 个 F32 读回与对应档案逐字节一致。独立脚本根据 ISA 重建请求和应答，另从 Full 数据、租约序号、AXI 地址、分段偏移和净荷重算传输摘要。对 F32 流水 RX0 和 W4 合批 RX2 的真实结果各构造 40 个改动副本，80 项均被拒绝。每份报告中的早读、拒绝和恢复试验都独立于计数表。时钟、串口和外设为功能模拟，不能据此推断板上带宽或速度。

服务器的 `runs/3c78dcc/attention/` 保留输入、提取和验证脚本、独立对照、固件执行记录及总表。可在 Linux 主线根目录重算传输摘要，并独立复跑一条路径。和全套实验一样，不访问设备。

```sh
set -eu
a="$PWD/runs/3c78dcc/attention"
st="$PWD/out/st"
whl="$PWD/out/unicorn/unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
tmp=$(mktemp -d "$PWD/build/attention-check-XXXXXX")
tag=canonical-w4a8
pin=a8944b58c47a8cc328ec38ab1e6a850583f16d85bcb57c19e028e9c111587739
(cd "$a" && sha256sum -c runner.sha256)
python3 -B -S "$a/attention_review.py" --root "$PWD" --source "$PWD"
python3 -B -S "$a/check_attention_review.py" --root "$PWD" --source "$PWD"
python3 -B -S "$a/attention_transport.py" --vectors "$a/vectors" --output "$tmp/transport.json"
cmp "$tmp/transport.json" "$a/transport.json"
python3 -I -B -S "$a/attention_hal19.py" --source "$PWD" --st-root "$st" \
  --suite "$st/h723ze-suite-v3" --wheel "$whl" --input "$a/vectors/$tag" \
  --metadata-sha256 "$pin" --rx 2 --schedule paired --output "$tmp/paired.json"
python3 -I -B -S "$a/test_attention_hal19.py" \
  --input "$a/vectors/$tag" --report "$tmp/paired.json"
```

从完整 Full 归档复建所有输入和 CPU 对照时，可以在新的空目录执行以下步骤。NumPy 取自已安装的 CPU 参考环境。提取器逐位置复核六套共 3,072 个位置，运行时间长于单纯读取总表。

```sh
set -eu
a="$PWD/runs/3c78dcc/attention"
full="$PWD/runs/dc076eb/long/full512.json"
raw="$PWD/runs/53155b3/greedy"
tmp=$(mktemp -d "$PWD/build/attention-input-XXXXXX")
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
python3 -I -B -S "$a/extract_attention.py" "$raw" "$full" "$tmp/vectors"
python3 -I -B -S "$a/verify_attention.py" "$raw" "$full" "$tmp/vectors"
for dir in "$tmp"/vectors/*; do
  tag=$(basename "$dir")
  cmp "$dir/metadata.json" "$a/$tag/metadata.json"
  "$PWD/build/model-venv/bin/python" -I -B "$a/attention_reference.py" \
    --source "$PWD" --input "$dir" --output "$tmp/$tag.json"
  cmp "$tmp/$tag.json" "$a/$tag/oracle.json"
done
```

### 原生镜像与命令工程

Linux 的 `runs/lab-h723-v3/` 保存原生镜像与路径复核。`native/` 中的 `bundle` 与 `loop` 重建结果分别为 4,736 B、18,216 B。另有 9 组原生时钟检查，以及启动异常、栈边界和 DMA 保护。上电启动、操作路径和故障注入均依赖软件构造的寄存器状态。

| 观测路径 | 最深写入 B | 最低 SP 对应深度 B |
|---|---:|---:|
| 命令运行时 | 556 | 544 |
| RAM 自检及后续命令 | 2,196 | 2,200 |
| 计数器测试 | 1,764 | 1,768 |

最深写入和最低 SP 分别由内存和指令跟踪取得。模型不能覆盖板上全部中断嵌套和异常入栈。不要依此削减已预留的栈。路径检查、历史缺陷与修复证据见[固件线](firmware.md)和[板卡核对](boards.md)。

## 调度、成本与标定

### 受控对照

使用同一份 W8A8 镜像、相同的五个提示词元与四个输出，最后一个输出不再反馈，合计执行 8 个位置。每项对照核对 1,176,576 个 binary32 值。原始扫描 43 点核对 50,592,768 项，扩展复核 53 点核对 62,358,528 项。两表有 20 个重叠配置。扩展复核有 24 对仅改变调度方式的比较，合批后稳态吞吐提升约 12.19% 到 30.99%。比较的是离散事件结果，未输入实际瓦数。

| 四节点，8 扇 64 KiB 窗口 | 批次 | 首词 s | 稳态 token/s |
|---|---:|---:|---:|
| 按行切分 | 217,008 | 12.202 | 0.409495 |
| 流水 | 113,744 | 9.275 | 0.538620 |
| 流水，常驻归一化参数 | 112,890 | 9.178 | 0.545706 |
| 合批 | 76,688 | 7.530 | 0.663233 |
| 合批，常驻归一化参数 | 75,834 | 7.433 | 0.674009 |

上表的每节点命令口为 3 Mbaud，数据口为 64 MB/s，共用 DDR 峰值 320 MB/s。合批且常驻归一化参数时，最忙的是命令串口。若将三项预算同时提高至 6 Mbaud、128 MB/s、640 MB/s，四节点合批的相应实验为 1.299241 token/s、首词 3.856 s。8 节点流水再增加到 16 扇窗口时为 1.363538 token/s、首词 3.675 s。多项参数同时改变，不能据此给出单独扩容某一条链路的收益。首词延迟与持续生成速率应分开观察。

下列命令可在执行过[快速验证](../../README.md#四节点与串行对照)后运行。只需检查已有归档时，可单独看末两条命令。

```sh
sim="$PWD/build/release/bin/siant-sim"
"$v" -B tools/experiments/design_sweep.py --simulator "$sim" --images "$images" \
  --scope extended --jobs 2 --output "$out/extended"
"$v" -B tools/experiments/paired_sweep.py --simulator "$sim" --images "$images" \
  --scope extended --jobs 2 --baseline "$out/extended" --output "$out/paired"
python3 -B tests/integration/check_design.py --archive runs/122044e/extended
python3 -B tools/experiments/paired_sweep.py --audit \
  --baseline runs/122044e/extended --output runs/bdca9d5/paired-sweep
```

### 65 MHz 控制器与 64 MB/s 基准

[仿真手册](../SIMULATION.md)把 80 MHz、8 线 SDR 和 64 MB/s 有效载荷作为假设。第三套 Linux 工程实际选择 260 MHz 内核、4 分频。若对端按 8 线 SDR 工作，65 MHz 仅给出数据相位的上界 65,000,000 B/s。保留原来的 64 MB/s，另取该上界的 100%、80%、50% 和 25%，只变更 `data.bandwidth_Bps`。模型对每笔仍收取 2,000 ns 固定开销，换向另加 500 ns。两种调度都使用常驻归一化参数、四节点、8 扇 64 KiB 窗口和 3 Mbaud 命令口。

| 每节点 MB/s | 流水首词 s | 合批首词 s | 流水 token/s | 合批 token/s | 合批稳态提升 |
|---:|---:|---:|---:|---:|---:|
| 64 | 9.178 | 7.433 | 0.545706 | 0.674009 | 23.51% |
| 65 | 9.135 | 7.426 | 0.548314 | 0.674653 | 23.04% |
| 52 | 9.831 | 8.075 | 0.509360 | 0.620329 | 21.79% |
| 32.5 | 11.922 | 10.141 | 0.419868 | 0.493673 | 17.58% |
| 16.25 | 17.433 | 15.656 | 0.286944 | 0.319518 | 11.35% |

按同为 80% 的假设将带宽从 64 改为 52 MB/s，合批速度下降 7.96%，流水下降 6.66%。合批的最高单节点 DMA 占用由 37.73% 升至 42.69%，同期 UART 峰值由 42.56% 降到 39.18%。峰值取各自节点中的最大值，不能直接解释为单一硬件瓶颈。在五档假设下合批保持领先，领先幅度随带宽收紧而缩小。

集成提交 `014c282` 在 Linux 重新编译、独立重跑。`runs/014c282/ospi/` 内 10 组共 943,620 批，对照 11,765,760 个 binary32 值，差异为零。与仿真分支初次运行相比，性能数值、账本摘要和原始验证文件摘要相同。构建版本及含有构建信息的清单、摘要、参考记录的 SHA-256 有变化。复验包括两路 OSPI 的工程总表、资源与启动报告和时钟文件的绑定，未使用实板计数。

```sh
mx="$PWD/out/st/h723ze-suite-v3/acceptance.json"
clk="$PWD/runs/lab-h723-v3/verify-clocks.json"
python3 -B tools/experiments/ospi_sensitivity.py --check runs/014c282/ospi \
  --acceptance "$mx" --clocks "$clk"
"$v" -B tools/experiments/ospi_sensitivity.py --acceptance "$mx" --clocks "$clk" \
  --images "$images" --simulator "$sim" --jobs 1 --output "$out/ospi"
```

### 计数器和标定怎样衔接

- `runs/5963039/dwt.json` 在 M7 模型上测试 407 项内核、访存等样例与 5 项 NOP 扫描，另有 17 项检查与 412 次回绕验证。`bench/raw.csv` 共 41,200 条样本。`bench/design.csv` 中适合试验设计的 197 行分为训练 131 和留出 66。记录为 `source=synthetic_counter`、`fit_eligible=false`，不能当作被测时钟周期。
- 另一个独立的合成输入 `configs/calibration/synthetic.json` 用于检验拟合、输出校验、配置装配和仿真消费。9 组、47 条训练和 27 条留出数据，留出 MAPE 为 0.0693% 至 1.0729%。重跑时 `samples.csv`、配置、拟合统计和装配文件逐字节相同。套用配置的四节点 Tiny W8A8 用时为 271,881,685 虚拟 ns。没有将两套样本混用。

```sh
obs=configs/calibration/synthetic.json
python3 -B tools/calibration/fit.py --observations "$obs" --output "$out/calibration"
python3 -B tools/calibration/attach.py --base configs/hardware/lab-4.json \
  --observations "$obs" --evidence "$out/calibration" --output "$out/scenario"
cp runs/9d2cb89/lab-fit-tiny.json "$out/"
"$sim" --experiment "$out/lab-fit-tiny.json" --output "$out/fitted-tiny"
```

### 管理台复核

按[管理台入口](../../README.md#模拟管理台)启动。实测过同时传入第三套板卡归档、绑定时钟文件和基准 W8A8 贪心结果，在 Linux Chromium 内从仿真结果切至 OSPI RX2、读出板卡信息并切回。另一轮使用基准 F32 的 512 个位置，读取第 31 页的末位置 511 和第 29 层，核对预测与参考均为 260。管理服务只绑定回环地址。六套 Full 和六套 Timing 摘要均通过逐页复查，Timing 数值为空。Timing 页面使用实际组件直接载入结果。八张截图、脚本和摘要在 `runs/lab-h723-v3/browser/`。模拟终端、路由切换、断线恢复、任务排队和取消均使用测试设备。模拟设备的序号、固件状态和更新结果不能用于识别实物。

## 需要真实硬件或外部规格之后

| 下一项 | 依赖 | 要保留的原始证据 |
|---|---|---|
| 确认目标板 | 实际芯片及硅版本、供电、HSE、复位和启动、调试与串口引脚、DTCM 及 SRAM 配置 | 原理图版本、目标对应的引脚和时钟配置、选项字节与保留区 |
| 单板冷启动与命令 | 经核实的调试路径、探针、UID、可写扇区、允许写入的镜像及部署授权 | 只读身份检查、写后验证、冷启动、运行版本、串口与 DMA 错误、RAM 自检分别入档 |
| 数据交换与调试路由 | 实际 FPGA 或等价对端协议、OSPI 读写与周转约定、DDR 可见性、用户调试板选路接口 | 波形、请求和返回、提交与 FLUSH 顺序、复位隔离、选路和互斥回执 |
| 标定与集群验收 | 可运行板卡、时钟基准、功率计、真实负载和独立留出集 | DWT 原始样本、中断和缓存条件、链路实测、误差、TTFT、吞吐、温度和功耗 |

在获得这些材料和授权前，镜像保持禁止部署。没有从标称串口、OSPI 时钟或 PC 墙钟推导板上带宽、功耗或模型速度。
