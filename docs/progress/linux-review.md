# Linux 联合验收与实物验证边界

[主入口](../../README.md) · [验收方法](acceptance.md) · [板卡记录](boards.md) · [模型与误差](models.md) · [管理台](webui.md)

本轮以 `0aaad35` 为交接基线。Linux 复查了原归档的 501 份源码文件和 174 项带资产测试，其中包括 194 项 Node 测试，另有 3 项 Linux CubeMX 复建。当前源码的测试总数以本提交的回执为准，各配置的重复项目不要相加。所有硬件验证、部署和实测性能仍为空或假。

## 从结果开始

在有实验资产的 Linux 主仓库根目录执行。提交前七位只用来定位输出，打开后再核对完整提交号。尚未生成过该提交的交付包时，可直接复核下文的固定记录。

```sh
rev=$(git rev-parse HEAD)
result="$PWD/runs/$(printf '%.7s' "$rev")"
ls "$result/post-merge" "$result/deliverables"
python3 -IBS - "$result" "$rev" <<'PY'
import json, sys
from pathlib import Path
for profile in ('release', 'debug', 'sanitize', 'offline', 'cross', 'lab'):
    receipt = Path(sys.argv[1])/'post-merge'/profile/'acceptance.json'
    info = json.loads(receipt.read_bytes())
    if info['revision'] != sys.argv[2]:
        sys.exit(f'版本不一致 {receipt}')
    print(profile, info['ctest_passed'])
PY
(cd "$result/deliverables" && sha256sum --quiet -c SHA256SUMS)
```

先打开 `deliverables/SiANT-Review.html`。11 页报告支持离线查看。总览中的连续会话和分段覆盖分别计数。逐步解码可切换模型与调度，注意力和账本页可查原始字节摘要，Qwen 页单列单节点扩展，上板准备页可以按脚号、信号和复用功能查看 144 个引脚。完整归档为同目录的 `SiANT-Linux-<前七位>.zip`，内含源码、Git bundle、验收回执、小型证据和复核说明。解压后应先按内层 README 校验，再在包外建立工作副本。

## SmolLM2 连续执行与分段复核

所有计数均来自软件控制端和计算节点。四节点 HAL 实验使用 Linux CubeMX 生成代码重链接的 Cortex-M7 功能模型。每个位置先从模拟集群读回 DDR 分数再选词，使用五个提示 ID，从零基位置 4 开始选词。末次选词没有下一步输入。每 16 个位置留一个只读快照，快照本身不会重启节点。

| 连续运行 | 位置 | 选词 / 回填 | 恢复 | 工作负载批数 | 合成 MMIO 访问 |
|---|---:|---:|---:|---:|---:|
| 基础 W4A8，成对调度，RX2 | 512 | 508 / 507 | 0 | 5,115,392 | 2,186,440,740 |
| 基础 W8A8，成对调度，RX0 | 512 | 508 / 507 | 0 | 5,115,392 | 2,828,747,256 |

两条长期运行各有 32 页，独立核对每路 75,300,864 个 binary32 值。工作负载批数包括控制端，MMIO 是软件模型中的访问次数。二者均不能推导实板耗时或能耗。

- 另有 6 套映像 × 2 种调度 × 2 种接收路径，共 24 条路径和 216 个独立区间。按路径与位置计数，1,752 个位置中有 27 个重叠，去重后为 1,725。3 条路径的区间并集覆盖 0–511。
- F32 共有 52 个独立区间，合计 548 个位置，按路径去重后 539 个。即使拼出完整区间并集，也不能据此宣称 F32 连续运行过 512 个位置。
- 两条连续记录与上述区间合计 218 个审阅项。508 份底层 JSON 由分段及其宿主对照的 372 份、连续运行及其宿主对照的 136 份组成。这个 508 与每路选词次数含义不同。可重建 158 份不同的报文记录。
- 静态 Host 归档收录 6 条宿主 C 与 2 条连续 HAL，共 8 个会话。两条 HAL 与各自的 C 对照在两套归档共享 136 份原始记录。另有全量历史实验和两种调度的 [12 条宿主 C 生成](acceptance.md#宿主-c-固件连续生成到-512-位置)。
- [KV 核算](../../tests/simulator/kv_cross.py)对四条量化宿主 C 轨迹与两条连续 HAL 合计复核 192 页、3,072 个路径位置、1,807,220,736 B 检查点和 141,557,760 B KV。F32 在 [独立对照](ordered-f32-512.md) 中另查。带 `through-255` 的早期文件保留当时的范围。

## 数值结论

| 比较 | 核验范围 | 结论 |
|---|---|---|
| SmolLM2 有序 CPU 与仿真器 | 基础 F32、W8A8、W4A8，各 512 位置 | 同算术约定下重算，核对选词、检查点、分数和缓存。见 [F32](ordered-f32-512.md) 与 [整数内核](ordered-greedy-512.md) |
| 原生 Transformers F32 与有序参考 | 固定七位置、双线程整段 | **20 / 1,029,504 项超差**。单线程整段为 23，单线程逐词为 26 |
| 原生 Transformers F32 长程 | 无缓存、五词提示后缓存、从首词逐步缓存 | **255 / 75,300,864、250 / 75,104,256、318 / 75,300,864 项超差**。原判据保留。共同范围内三路同时超差 165 项 |
| Qwen3.5-0.8B 文本单节点扩展 | W8A8、W4A8 两套独立历史，各 512 位置 | 同精度有序 CPU 各核 127,139,840 个 logits，逐位差异 0。默认 EOS 248044，均因上限停止 |

原生 F32 的诊断保持失败结论。位置 37 有输出无法同时落入两个参考的容差区间。只更换局部算术或临时全部改为有序算法的实验用于定位误差，未更改原生实现和阈值。见[首差](f32-witness.md)、[逐词对照](native-sequential.md)、[按位置分组](native-phases.md)与[第 24 层干预](layer24-intervention.md)。选词相同不保证逐项容差通过。[量化质量](quality-audit.md)保留固定与留出两组统计，独立于内核逐位比较。

Qwen 两路的词元 ID 分别以 8 和 11 个词元为周期，512 行分数摘要却各不相同。每路 607 个 DDR 对象，W8A8 发出 40,919,045 个请求，W4A8 发出 35,125,253 个。参考从原始文本权重重算，未逐值比较执行器内部状态，也没有做原生框架的长程质量验收。v0.1 不具备直接执行这套扩展的能力。参见[独立生成与重跑](qwen-greedy-512.md)、[资源核算](../../tests/simulator/qwen_resources.py)和[管理台入口](webui-qwen.md)。

## 直接复核现有记录

在 Linux 资产根目录用 Bash 执行下列命令。它们不重新推理、生成或烧录。只读小档的 Python 命令使用标准库。管理台校验需要可用的 Node.js，命令行复核无需浏览器。

```bash
set -eo pipefail
python3 -IBS tests/integration/generation_evidence.py \
  --runs runs --suite out/st/h723ze-suite-v3 --verify runs/d9387a0 \
  --index-sha256 f7e1a6c15ef7078aa7d4d0287386dc327b4156d2673ed8b3214c85b668d89510
node apps/manager/host-archive.mjs verify runs/c4996aa/host
node apps/manager/verify-evidence.mjs --feedback runs --host-archive runs/c4996aa/host \
  --host-archive-sha256 e714d9c7aa1ddd0d5502e1c743a9cccb6bfdd5565a18fd8da20aae73f53665e4 \
  --hal-review-sha256 fd61761189e89640a785849ca34ba0b3b509ddfb211a31bd886c1a894103e0be
(cd runs && sha256sum --quiet -c ../tools/review/qwen.sha256)
for p in w8a8 w4a8
do
  dir="runs/7fe1345/qwen-greedy-512/$p"
  pin=$(awk -v name="7fe1345/qwen-greedy-512/$p/reference.json" '$2==name {print $1}' tools/review/qwen.sha256)
  python3 -IBS tests/integration/check_qwen_greedy_512.py --check "$dir" --precision "$p" --sha256 "$pin"
  python3 -IBS tests/simulator/qwen_resources.py --run "$dir"
done
```

[原始文件核对](../../tools/review/raw_inputs.py)会读取大文件，仅适用于保留原件的实验机。按 [资产表](../../configs/acceptance/linux-lab.json) 定位 1,734 个分段文件和 584 个连续运行文件。其中 1,304 个二进制文件合计 8,070,998,016 B。程序分块读取，按固定摘要校验。需要逐项核对时可用 `--list` 输出预期清单，该模式本身不会核算原件。连续运行使用带计时尾部的原始日志。请保留这些日志，离线包中的精简版不能恢复全部原始字节。

```bash
set -eo pipefail
python3 -IBS tools/review/raw_inputs.py --assets "$PWD"
python3 -IBS tools/review/raw_inputs.py --assets "$PWD" --list | sha256sum --quiet -c -
```

## 在干净目录重跑

Linux 服务器已备齐本地依赖。先提交要验收的改动，按 [联合验收](acceptance.md) 检查工具和资产配对。配置路径可用 `--inputs` 替换。下例只保留回执、清单、步骤日志和 JUnit，连失败时也会回收此次构建目录。需要调试二进制文件时才省去 `--compact`。用 Bash 执行。

```bash
set -e
mkdir -p runs
check=$(mktemp -d "$PWD/runs/verify.XXXXXXXX")
out="$check/post-merge"
mkdir "$out"
for profile in release debug sanitize offline cross
do
  python3 -B tools/acceptance.py --preset "$profile" --compact --jobs 2 --output "$out/$profile"
done
python3 -B tools/acceptance.py --preset cross --assets "$PWD" --rebuild \
  --compact --jobs 2 --output "$out/lab"
python3 -IBS tools/review/release.py --assets "$PWD" --acceptance "$out" \
  --host "$PWD/runs/c4996aa/host" --output "$check/deliverables"
```

最后一组包含正式 218 项复验、KV 和原件校验、数值与资源检查、浏览器验证以及 3 项 Linux CubeMX 实际重建。Qwen 全长重算按精度串行执行，每次临时产生约 509 MB 分数，检查完即回收。应另留模型、生成工程和构建所需空间。禁止把不同提交或中途失败的回执拼成通过的矩阵。

## 实物前的边界

- **板型与电源**　[8 个工程](boards.md)是 STM32H723ZET6 的 4 种用途各 2 条 DMA RX 路径。RX 用 Stream 0 或 2，TX 用 Stream 1。25 MHz HSE、VOS0、分区 00、关闭 Boost 均为实验条件。520 MHz 是名义 CPU 频率。仍需确认实物料号、供电、时钟、复位与实际布线。
- **启动**　基础和 OSPI 工程只做初始化与资源核查。模拟继承异常的 FLASH_ACR 初值时，部分原始镜像的时钟条件不成立。引导程序跳转需要独立验证。命令与 RAM 工程只为节点 0 链接六条命令。RAM 本地 GEMV 自检得到 `[9,10]`，不能据此对外调用 GEMV。四节点数值闭环使用另行重链接的测试对象。
- **外部接口**　OSPI1 为 65 MHz、SDR 八线的名义配置，外部访问关闭。真实交换端协议、窗口分配、提交可见性与故障处理仍待给定。Linux 的环回和合成 MMIO 均不证明实物端到端可用。
- **调试与部署**　待提供[调试路由](../DEBUG_ROUTER.md)、节点映射、目标存储与保留区。所有实验镜像禁止部署。实物身份核验、下载校验、启动与功能通过需要分别记录。见[固件流程](../FIRMWARE.md)和[实物验收项](acceptance.md#需要真实硬件或外部规格之后)。
- **测量**　名义链路、调度预测和测试机墙钟不能当作实测吞吐。标定要保留独立样本。可用[带宽歧义核对](../../tools/calibration/link_ambiguity.py)查看同一组整数时延可对应多少种带宽。无实测时实板性能、功耗、物理误码和真实中断响应均留空。
