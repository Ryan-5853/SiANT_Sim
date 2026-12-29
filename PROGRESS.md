# SiANT-Sim · Linux 联合验收交接

更新于 2026-12-29 04:37 UTC。此前的关机记录按原字节附在本节之后。早期资料中标成“待运行”的任务和旧计数仅代表当时的状态。下次先按本节定位当前版本。

## 项目目标和结论

让同一份主控计划在资源受限的虚拟 MCU 集群上完成数值、通信和时序验收，再迁移到兼容的真实后端。设计标签 `design-v0.1` 的 D1–D7 保持原样。Linux 的仿真、板卡工程与模拟管理台由三个独立工作树并行开发，另有数值专项复核。协调者在隔离副本整合、从冻结提交独立构建、解压验收，再快进本地分支。

- **软件回归**　同一提交的六组测试已通过，完整结果见下表。复验还原了另一会话交付的 `0aaad35` 的 501 份源码，带资产测试 174/174，其中 Node 194/194，Linux CubeMX 另做 3/3。原始复核见 [基线评估](runs/accept-0aaad35-20261227/SiANT-0aaad35-REVIEW.md)。
- **数值限制**　原生 Transformers F32 逐项容差仍失败。检查器要求正确重现这一失败，不允许把原生结果标为通过。选词一致和有序参考逐位一致分别报告。未修改原生实现、阈值或既定量化基线。
- **硬件限制**　尚未接板、选路、探测或烧录。实验工程受板级假设限制，交付物不可部署。真实带宽、功耗、误码、冷启动和故障恢复均未测量。单板和交换端的下一步见末节。
- **范围**　仅在本机 Linux Git 仓库合并，无外部推送。本地主线比已有 origin/main 领先 573 次提交，其中本轮相对基线新增 311 次。没有在 Windows 使用 CubeMX。正式资料和可还原源码只留在 Linux。Windows 的旧预览有 217 项，旧压缩包对应 `0aaad35`，不要用它们验收新版本。

## 四个入口

1. 打开 [11 页离线报告](runs/788751b/deliverables/SiANT-Review.html) 查看整程、分段、模型、数值、板卡和 144 个封装脚位。HTML 自带数据。绑定的 [校验记录](runs/788751b/deliverables/verification.json) 和 [SHA256SUMS](runs/788751b/deliverables/SHA256SUMS) 就在同目录。
2. 用 [Linux 离线包](runs/788751b/deliverables/SiANT-Linux-788751b.zip) 恢复主线、原始设计标签和小型证据。ZIP 中有 Git bundle、展开的源码、变更表、测试原始记录、HAL/Host 档案、脚位表和复核程序。模型权重、厂商安装包、固件二进制和原始检查点仍在实验机，不随包分发。
3. [本轮联合验收方法](docs/progress/linux-review.md) 含六种干净构建、独立复算、发布和原件检查命令。另见 [交接单](docs/HANDOFF.md)、[联合验收](docs/progress/acceptance.md)、[仿真进度](docs/progress/sim.md)、[板卡记录](docs/progress/boards.md)、[管理台](docs/progress/webui.md)。
4. [全部变更路径](runs/788751b/changes.tsv) 与 ZIP 内 `changes.tsv`、Git 差异逐字节相同。相对 `0aaad35345b5d523033cce8661cc6a2b52562db2` 多 311 次提交，809 个跟踪文件，402 个路径变更，其中新增 308、修改 94、删除 0。按目录分为 tests 266、apps 62、tools 41、docs 29、src 2、configs 1 及 README.md。表中 A 为新增，M 为修改。

| 标识或产物 | 固定值 |
|---|---|
| 主线提交 | `788751b37875ebfcfeb0de258a2ed3e2dafda8a2` |
| Git 文件树 | `181a0d91f8c4905793826868b246def3666f7643` |
| 原始设计 | `6e5eba744aac7623f91146b7c3c6e600829f64d1` |
| git archive 的 SHA-256 | `59997362995afd03809187e2afe659345659cbd1232fda8663cb079690a4fd1c` |
| changes.tsv 的 SHA-256 | `77a1ce336de332c4bc1248d21e83b684d233a8d5a75c62c25e295f7bd9a4807c` |
| ZIP 的 SHA-256（26,387,102 B） | `c45ac1a1d99d7b7c2f8674d3d9818cdf7e64f1820c2d6e28aec3e9359210998c` |
| HTML 的 SHA-256 | `4c0b85b1f42c899f1555ed4534aaf059a43cebdd114a1d1a054e385768fd6574` |
| 包内 SHA256SUMS 的 SHA-256 | `d93aceeee8e7422483324088566a0f95bc989dfc668e1f9fa7e45f6e870ac498` |

## 运行环境与下次启动

SSH 使用 `ryan@100.88.49.30`。Ubuntu 22.04.5 LTS，Linux 6.8.0-149-generic，x86_64。Git 2.34.1，CMake 3.22.1，Ninja 1.10.1，GCC/G++ 11.4.0，Arm GNU 10.3.1，Node.js 24.24.0，npm 11.21.3。系统 Python 3.10.12，另用 Python 3.12.13、3.13.12 交叉核对。Linux 的 STM32CubeMX 6.18.1 可执行文件为 `out/st/CubeMX-6.18.1/MX/STM32CubeMX`，STM32CubeH7 1.13.1 位于 `out/st/STM32Cube_FW_H7_V1.13.1`。模型解释器、资产和板卡工程按 [Linux 资产配置](configs/acceptance/linux-lab.json) 定位。

在 Linux 上用 Bash 执行。第一组只读，不生成模型或工程。

```bash
set -eo pipefail
root=/home/ryan/SiANT_Sim
cd "$root"
out="$root/runs/788751b"
r="$root/runs/accept-0aaad35-20261227"
git status -sb
git worktree list
git rev-parse HEAD 'design-v0.1^{commit}'
git archive --format=tar 788751b | sha256sum
(cd "$out/deliverables" && sha256sum --quiet -c SHA256SUMS)
(cd "$root" && sha256sum --quiet -c build/review/original-logos.sha256)
df -h "$root"
```

主树 `main`、`dev/sim` 和 `dev/webui` 已快进至同一提交。主树 `PROGRESS.md` 与 `docs/img/` 仍保留在跟踪范围之外。原有 12 张用户图片按摘要复核。开发工作树在 `/home/ryan/SiANT_Sim-worktrees/{sim,webui,firmware}`。固件分支仍为 `d9c5146`，已合入该提交的 40 个异常场景。后续异常记录器试验在平台安全检查处停止，8 份未提交试验件原位保留，未审入正式版本。不要覆盖或清理。数值专项用独立副本 `$r/review/numeric-worker`。

要在新目录复验交付包，先与上表核对 ZIP 摘要，再按以下命令操作。包内校验从包自身读取小档，不需要模型、不触发设备访问。继续开发请把 bundle 克隆到包外。不要在已展开的交付物内安装依赖。可参阅包内 README 的离线管理台示例。

```bash
cd "$out/deliverables"
echo 'c45ac1a1d99d7b7c2f8674d3d9818cdf7e64f1820c2d6e28aec3e9359210998c  SiANT-Linux-788751b.zip' | sha256sum -c -
check=$(mktemp -d)
unzip -q SiANT-Linux-788751b.zip -d "$check"
cd "$check/SiANT-Linux-788751b"
sha256sum --quiet -c SHA256SUMS
python3 -IBS source/tools/review/verify_release.py . --git --manager \
  --manifest-sha256 d93aceeee8e7422483324088566a0f95bc989dfc668e1f9fa7e45f6e870ac498
```

## 同一提交的最终测试

六组按 CTest 名称去重共有 303 项，Lab 覆盖 303 项。原始凭据在 [post-merge](runs/788751b/post-merge/) 各配置的 `acceptance.json`、`ctest.xml` 及清单所列日志。Node 数量已计入对应的 CTest 组，CubeMX 重建单列。配置之间存在重复测试，各行不累计。

| 配置 | CTest | Node | Linux CubeMX 重建 | acceptance.json 的 SHA-256 |
|---|---:|---:|---:|---|
| Release | 128/128 | — | — | `8acfdb43c2c9b5f7fd1e063352f9daa0fc6cf6cfca2662fd51b83d7d1658a557` |
| Debug | 128/128 | — | — | `8cfba95931d083993e1e810fbf64e1fb3d8664276bf8c9db959eb0db6b8d037d` |
| Sanitize | 128/128 | — | — | `31e84f140194daba1abd98162e85b52bb94996edde98b489480f7f48368b10e5` |
| Offline | 156/156 | 285/285 | — | `edeee0b83a1898fa67b46323ec5e0304d9b0cb1fb961853bba69c52c179e5624` |
| Cross | 161/161 | 285/285 | — | `48927ebfe47eee5feb17ac8a7280c93564413085316c369d9a6201b9e1f04463` |
| Lab | 303/303 | 298/298 | 3/3 | `dffb838eafcc6947fab9df106cb68e88e00916da0614a93a08d6b4abcb1c592c` |

共核对 52 个验收文件。六组分别核对清单、JUnit、退出码、归档摘要和完整提交号，受检用例无跳过。Lab 从同一提交运行真实资产数值复核、原件与精简档对照、重建管理台和独立网页，并在 Linux 实际重建 CubeMX 工程。交付包解压后核对 1977 项文件清单，恢复 Git 和原始设计，复核三种 Python 与 Node。离线页面以 1440、390、320、768 像素宽度运行，管理台还在仅使用缓存依赖的临时克隆上按文档启动，Host 和两路 Qwen 的末位导航通过。42 个错误样本均如期被拒，包括虚报硬件已验证或原生 F32 通过。全部复核结束后，临时解压副本已移除，所有临时服务均已退出。

中间遇到的失败保留现场。Python 新版本求和次序、文件监视额度耗尽、管理台续租应答丢失、Qwen 回执序列化顺序差异已分别修复，并用原失败用例回归。旧候选 `c15b86e` 的 Lab 在发现回执摘要差异后有序中止，未签发成功记录。旧版已完成回执不能进入最终矩阵。两份独立的 Qwen 全长预检分别逐个替换 28 个回执字段以验证拒绝路径，正式 Lab 又用最终版本单独复算。

主树快进后再次解包，从主树运行复验程序。809 个文件的原始字节和 Git 记录的所有者执行标记全部一致。初次附加检查比较了所有用户的执行位，发现一个可执行文件在原工作区为 0770，ZIP 中为 0755。普通文件也可能有不同读写权限。复查按 Git 标记核对并单列上述权限差别，保留服务器现有权限。交付包不用于恢复原主机的文件访问权限。主树 Host 与 HAL 联合命令再次通过，临时验收会话已全部退出。

## 三线结果与限制

### 仿真、数值与资源

- SmolLM2-135M 从五个提示词元开始。四个 Cortex-M7 软件实例的 W4A8 配对 RX2、W8A8 配对 RX0 各从空缓存连续运行 512 个位置，508 次选词、507 次回填、零恢复。各 5,115,392 批，合成 MMIO 访问分别为 2,186,440,740 和 2,828,747,256。每条路径独立核对 75,300,864 个 binary32 值。每 16 个位置留档一次，未以快照拼接冒充连续运行。
- [HAL 小档](runs/d9387a0/) 有 218 项，其中 216 个独立区间覆盖 24 条路径，去重 1,725 个路径位置，另有两路连续运行。共 508 份底层记录、158 项可重建报文。F32 仍为 52 个独立 HAL 区间，按路径去重 539 个位置。另有完整 F32 宿主 C 和有序 CPU 对照。不能把区间并集算作连续 512。总索引 SHA-256 为 `f7e1a6c15ef7078aa7d4d0287386dc327b4156d2673ed8b3214c85b668d89510`。
- [静态 Host](runs/c4996aa/host/) 收录六路宿主 C 和两路连续 HAL，8 个会话、313 个文件。与 HAL 复核 136 份共同记录。manifest SHA-256 为 `e714d9c7aa1ddd0d5502e1c743a9cccb6bfdd5565a18fd8da20aae73f53665e4`。[六路缓存核算](runs/9fb092e/kv-through-511.json) 涵盖 192 页、3,072 个路径位置、1,807,220,736 B 检查点、141,557,760 B KV。完整原件入口校验 2,318 个文件，其中 1,304 份二进制数据共 8,070,998,016 B。
- [原生浮点](docs/progress/native-phases.md) 七位置固定前缀的双线程整段、单线程整段、单线程逐词分别超差 20、23、26 项，分母各 1,029,504。长程整段、五词提示后缓存、逐词缓存分别超差 255/75,300,864、250/75,104,256、318/75,300,864。三路共同超差 165 项。位置 37 存在无法同时满足两种参考区间的输出值。[第 24 层干预](docs/progress/layer24-intervention.md) 与有序算术仅用于诊断。失败原因和留出集质量见 [首差](docs/progress/f32-witness.md)、[有序参考](docs/progress/ordered-f32-512.md)、[量化质量](docs/progress/quality-audit.md)。
- [Qwen3.5-0.8B 文本扩展](docs/progress/qwen-greedy-512.md) 是独立单节点实验。[两种精度的小档](runs/7fe1345/qwen-greedy-512/) 均由原权重重算 512 个位置，每路与同精度有序 CPU 的 127,139,840 个分数逐位相同。W8A8 与 W4A8 各访问 607 个 DDR 对象，共发出 40,919,045 与 35,125,253 个请求。末词 760、6511，词元周期 8、11。未做原生框架长程质量准入，未证明全部中间状态相同。v0.1 硬件指令集不直接执行此扩展。
- 配对调度、残差复用、双速链路、ACK、时间线溢出、STORE 和 FLUSH 可见性均有原始对照。新增 [带宽歧义核算](tools/calibration/link_ambiguity.py)，74 条合成样本中，控制、数据、DDR 三条链路分别仍有 39,063、9,766、244,140 个零训练误差带宽值。训练误差为零不意味着真实带宽已确定。留出样本禁止用于选参。

### 固件、板卡与管理台

- [实物前的工程记录](docs/progress/boards.md) 与 `out/st/h723ze-suite-v3` 对应。STM32H723ZET6 四类工程各有 DMA1 RX Stream 0/2 两种，TX 固定 Stream 1。基础 HAL、命令、RAM、OSPI 的 BIN 分别为 16,748、23,032、35,060、19,384 B。43,492 B 的绑定测试镜像单列。八份工程的 .ioc 均实际解析到同一份 H7 包，各自的 ELF、BIN、HEX、MAP 和三份模拟报告均已查验。套件总表 SHA-256 为 `00ab31885fea6369e82582bf6a0c2703a7d3f3e5a22af581fa02cb41a3a7f58d`。四种 CubeMX 引脚表连同报告重建 144 脚交互图和 CSV，未用硬件实测。
- HSE 25 MHz、VOS0、分区 00、关闭 Boost 是假设。CPU 名义 520 MHz，USART3 3 Mbaud，OSPI1 65 MHz 八线 SDR。复核 24 个寄存器与 9 项频率查询。异常继承 `FLASH_ACR=0x07` 时，基础和 OSPI 一共四份原始镜像不满足时序，不能假设引导跳转与冷复位等价。
- 命令和 RAM 四份工程仅链接节点 0 的 NOP、HALT、RESET、REPORT、COPY、FILL。RAM 本地回环 GEMV 原始位还原为 [9,10]，读 36 B 写 8 B。该自检不提供外部 GEMV。四节点实验使用另行重链接的测试对象，OSPI 资源工程没有外部访问。下载校验、启动、命令与独立内存读回需分开记录。
- 管理台新增冻结 Host 与 HAL 交叉查验、故障追溯和 Qwen 逐位置视图。模拟终端丢失续租应答后暂停发送并保留草稿，重验同一会话后才恢复。服务仅监听回环。Chromium 测试复现修前异常并在修复后重复通过。离线网页接入 151 份固定输入，157 个变动测试被拒绝，另验证各布局切换脚位、板型与报文。旧版独立引脚附件保留其历史范围。

## 存储、转移与复现边界

- 本轮验收用 `tools/acceptance.py --compact`，成功保留摘要、执行日志、JUnit 和清单，回收生成的构建目录。每种 Qwen 全长重算会临时使用约 509 MB 分数文件，完成即回收。进程正常取消的回收试验已过，断电、强杀仍可能留下临时文件。下一次任务前先看 `df -h` 和实际活动任务。
- `$r/review/storage` 保存按路径核对的清理和压缩凭据。前 15 组按磁盘块累计回收约 11.30 GiB，包含已验证可恢复的临时源码压缩。此数不代表磁盘净变化。本次交接时约有 39.9 GiB 可用，最终六组回执和精简日志合计 2.1 MiB。第 16 组按单独的 JUnit 和占用情况再回收 20 份重复的内层日志和 167 份可再生对象文件，共 9,097,216 B。 不要清除正式回执、输入清单、失败复现、`$r/steady-runtime`、`$r/resume-runtime`、`$r/review/streams` 或带计时尾部的原始记录。保留 `$r/review/generation27-qa/src/configs/hardware/lab-4.json` 等被绑定的构建来源。
- Windows 向指定 Linux 验收区上传的本轮引脚补丁，经用户单向授权后成功，归档 `board139.tgz` 为 85,212 B，SHA-256 为 `0cd878ef991a1bae21d2c4881a7bb364d3b5c3783d6628ca38bc57492371f834`。Linux 验出窄屏偏移并修正，随后合入。自动审批拒绝的反向私有源码传输和模块源码显示均未重试。程序及证据在 Linux 核验。Windows 本地的 `outputs/SiANT-788751b-Review.html` 为独立编写的验收摘要和可打印首板清单，不包含正式交付包。
- `$r/review/checkout` 指向本次整合库，`$r/review/tasks-review` 有各作业的退出码、起止时间和精简日志。主树已验证与交付提交一致。新工作请从主树和已同步分支开始，不要把临时整合树当作另一条主线。

## 下一步需要实物和接口规格

1. 先取得实际板号、完整料号与修订、原理图和 BOM、供电、HSE、启动与复位、引脚和对端、已验证的 .ioc。逐项与 [固件手册](docs/FIRMWARE.md) 和 [芯片边界](docs/STM32H723.md) 对照。
2. 取得 [调试路由](docs/DEBUG_ROUTER.md) 与节点映射，确认实际存储容量和保留区。首次访问前确认具体目标和授权，先只读核对身份。允许写入的镜像、区域和操作另行确认。未满足时保持禁用部署。
3. 真实单板依次核对下载后读回、冷启动、版本与命令、RAM 独立读回、串口和 DMA 错误。记录引导入口、时钟、选项字节和异常恢复。REPORT 成功不能代替读回，丢失应答也不能证明本地未执行。
4. 取得真实交换端协议、窗口地址、读写周转、提交可见性和复位隔离后，再做单板外部数据通路及多节点。保留实际波形、请求与响应、STORE/FLUSH 顺序。以独立验证集比较实测吞吐、TTFT、温度、功耗和预测偏差。
5. 若项目后续要求原生 F32 逐项通过，须先明确单一参考算术及运行条件，并保留现有失败基线。不要通过放宽容差或用贪心一致掩盖差异。该数值边界与硬件到位是两件事。

---

# 此前的交接记录（原文保留）

# SiANT-Sim 当前交接 · 2026-12-27 08:22 UTC

**上次暂停的离线任务已完成。无需再补跑 RX0、RX2、12 份长测或 24 条注意力路径。** 此处以下的原暂停单仅供追溯。下次开发先看[当前交接单](docs/HANDOFF.md)与[本轮结果和复现记录](runs/resume-20261227/RESULTS.md)。

- 本地 `main`、`dev/sim`、`dev/firmware`、`dev/webui` 已快进到 `0aaad35345b5d523033cce8661cc6a2b52562db2`。未推送。设计标签与 D1–D7 未改，12 张原图及本文件保持未跟踪。保留各工作树的 `build/`、`runs/`、`out/`。
- F32 流水 HAL 两路均在原 4,200 秒时限内串行通过。[短程五路总表](runs/ca7983f/hal-feedback/routes.json)中 Tiny 与 SmolLM2 分别为 60/60。SmolLM2 在 M7 上核对前 7 个位置，另有[九位置注意力抽查](runs/3c78dcc/attention/summary.json)。[完整 512 位置](runs/dc076eb/long/summary.json)由四个宿主 C 节点完成。
- [合入后完整验收](runs/0aaad35/post-merge/acceptance.json)通过 174/174 项 CTest，含 194/194 项 Node，另有 Linux CubeMX 3/3。主树新建 Debug、Release、Offline、Cross 各通过 81、81、105、110 项。正式包恢复后 Release 81/81，P1–P3 数值、事件与时序一致。
- **原生 Transformers F32 严格对照仍未通过**，20 / 1,029,504 项超差。保留输入和阈值。实板仍缺供电与布线、硅版本、探针与选路协议、保留扇区及 OSPI 对端约定。未接板、未选路、未烧录，无实测性能。
- [正式 ZIP](runs/0aaad35/deliverables/SiANT-Linux-0aaad35.zip) · [离线 HTML](runs/0aaad35/deliverables/SiANT-Linux-0aaad35/SiANT-H723ZE.html) · [校验和](runs/0aaad35/deliverables/SHA256SUMS)。在本机项目根目录可只读复核现存记录，无需启动推理或 CubeMX。

```sh
git status -sb
git worktree list
sha256sum --check --quiet runs/resume-20261227/delivery.sha256
python3 -B -I -S runs/resume-20261227/verification/verify_closeout.py
```

---

**历史记录从此处开始。** 下文保留 05:35 UTC 暂停时的原文，旧基线和待办均已由上面的记录更新。原始副本及其清单在 `runs/pause-20261227/`。

# SiANT-Sim 开发暂停与恢复手册

**已按用户关机要求暂停。** 记录日期为 2026-12-27，时间按 UTC 记录。最后一个计算任务于 05:35:30 正常退出。当前没有本次开发留下的计算任务、等待中的子代理或需要保持连接的会话。关机后不会自动启动。以下命令只供收到继续指示后使用。

## 开机先看这里

- 项目根目录是 Linux 的 `/home/ryan/SiANT_Sim`，SSH 为 `ryan@100.88.49.30`。本地项目目录映射到服务器。**CubeMX 只允许在 Linux 上安装、运行和生成**。用户明确要求后已停止此前的 Windows CLI 试启动。本轮所有正式工程和验收均使用 Linux。
- **不要只看主分支。** 主工作树仍为 `main@89faa135131e6ff676c506c0dc04eda0d4f1c5ef`，领先本地记录的 origin/main 228 个提交，尚未推送。完整集成候选在 `build/review/stream512-QfWUwA`，是独立克隆的 main，提交 `3c78dcc68a35a18dbedf676f52877bf26577ebd9`，树 `f72562fbb80fa7e31b0d0e1ec6300865f88130da`。只完成了前六组构建，未合入主线。
- **接着做的第一项**是核对暂停包并重跑两条 F32 流水 HAL 实验。不要重跑已完成的 12 条 512 位置长测或 24 条注意力实验。两条中断任务无进程级断点，必须分别从头执行。勿把中断算作通过或数值失败。
- 暂停包 `runs/pause-20261227/` 有完整历史的 `candidate.bundle`、五份待审文档、归档与页面源码、重跑脚本、两个被中断任务的原始日志及清单。详见下文。`build/`、`out/`、`runs/` 和各工作树的实验目录均含未纳入 Git 的重要数据，**切勿 git clean、清理缓存或删除这些目录**。
- 本文单独放在项目根目录，未提交，以免更改当前分支基线。此前唯一未跟踪项是 `docs/img/` 中用户的 12 张图片，已校验且未修改。保留两者，勿使用 `git add .`。无远程推送、无外部发布、无连接探针、无选路或烧录。

```bash
ssh ryan@100.88.49.30
cd /home/ryan/SiANT_Sim
root=$PWD
d="$root/runs/pause-20261227"
c="$root/build/review/stream512-QfWUwA"
s="$d/staged"
q="$s/checkpoint"
git status -sb
git worktree list
(cd "$d" && sha256sum --quiet -c SHA256SUMS)
sha256sum --quiet -c "$d/original-logos.sha256"
git bundle verify "$d/candidate.bundle"
git -C "$c" status -sb
git -C "$c" rev-parse HEAD HEAD^{tree}
bash "$q/status.sh"
df -h .
```

如候选克隆丢失，可以用 `git clone --branch main "$d/candidate.bundle" "$root/build/review/stream512-QfWUwA"` 在原位置的**不存在目录**恢复 498 份源文件和设计标签。保留的包不含编译目录、完整权重、HAL 临时克隆或 ST 软件。原目录还在时直接复用，不要重新克隆。若只丢失 staged，按 `staged.tgz` 恢复到新目录后核对清单。任何基线、目录或输入不符时先查差异，勿强制覆盖。

## 目标与调度

把已有 SiANT 规划变成可复验的多 MCU 推理平台。主控用同一份计划和批次驱动数值、离散事件时序及固件端点，管理台用于离线验证、选路和任务演练。硬件接入前先排除资源、数值、协议及时序问题。保留原设计标签 `design-v0.1`（`6e5eba744aac7623f91146b7c3c6e600829f64d1`）及 README 的 D1–D7。先读 `AGENTS.md`、`docs/PARALLEL.md`、`docs/HANDOFF.md`、`docs/DEVELOPMENT.md`，本轮更完整的交接内容在暂停包草稿里。

三个高推理子代理已停止工作，独立 Git 工作树均干净。协调者负责交叉复查及集成。若需要再次并行，只把各自工作树交给对应代理，不同时改同一处。

| 分支和目录，均相对 /home/ryan/SiANT_Sim-worktrees/ | 暂停时提交 | 已完成 |
|---|---|---|
| dev/sim，sim/ | 9e171a7 | 仿真、同刻重试仲裁、带宽敏感性、逐步反馈引擎、长上下文注意力向量 |
| dev/firmware，firmware/ | de6f4b9 | M7 与 C 端点、DMA 握手和 TX 忙保护、19 位窗口、真实 HAL 初始化与四节点反馈 |
| dev/webui，webui/ | 4fbc016 | 时钟与板卡验收总表绑定、终端租约和重连、模型与固件视图、长测可视化草稿 |
| 协调集成克隆 | 3c78dcc | 合并上述提交、独立核验、Linux 板卡套件、多精度长测、离线验收报告 |

## 运行环境和工程位置

Ubuntu 22.04.5 x86-64，GCC 11.4、CMake 3.22.1、Ninja 1.10.1、Python 3.10.12、GNU Arm Embedded GCC 10.3.1、Node 24.24、npm 缓存、Playwright Chromium。CPU 参考使用 `build/model-venv/bin/python`，限制 OMP、OpenBLAS、MKL 各一线程。bwrap、Xvfb、Xauth 用于隔离生成与 ARM 仿真。可用空间上次约 47 GiB，系统盘使用约 95%，开始大实验前先查磁盘。

| 相对项目根目录的路径 | 用途 |
|---|---|
| `out/st/CubeMX-6.18.1/MX/STM32CubeMX` | 已确认是 Linux x86-64 ELF，配套 JRE 和 DB.6.0.181 |
| `out/st/STM32Cube_FW_H7_V1.13.1` | 固定版本完整 H7 源码，51 个子模块，共 32,198 个文件。清单位于 `out/st/packages/STM32CubeH7-1.13.1/files.sha256` |
| `out/st/h723ze-suite-v3`、`out/st/h723ze-suite-v3-full` | 已验套件及补齐 H7 包后的独立空目录重建。保留两套原始总表，不要混用时钟档案 |
| `out/st/h723ze-suite-v3/ospi/ospi-rx0/SiANT_H723ZE/SiANT_H723ZE.ioc` | 八线资源工程入口，RX2 为并列变体。其余子目录为 boards、commands、ram，各自有 RX0 和 RX2 |
| `runs/lab-h723-v3/` | pins/pin-review.csv、verify-clocks.json、complete、routes、linear19、hal19、combined.json、browser 等原始检查 |
| `out/unicorn/unicorn-2.1.4-*.whl` | 本地 M7 模型依赖 |
| `out/models/93efa2f097d5`、`out/models/smollm2-channel-v1`、`out/models/smollm2-w4-row-v1` | 基准 F32/W8/W4、通道缩放 W8/W4、逐行拟合 W4 |
| `runs/53155b3/greedy`、`runs/d4273f8/contexts` | 完整 512 位置贪心与固定输入的 Full、Timing、参考档案，不能删除 |

## 本轮验证结果与已知问题

1. 选用 STM32H723ZET6、LQFP144 为实验假设。3.3 V、LDO、VOS0、25 MHz HSE，目标 CPU 520 MHz、AHB 260 MHz、APB 130 MHz。USART3 用 PD8/PD9，120 MHz 内核、3 Mbaud，DMA1 RX Stream 0 或 2、TX Stream 1。OCTOSPI1 目标 65 MHz，MDMA0 请求 22，8 × 64 KiB 对应 19 位有效偏移，命令地址字段 24 位。均为配置或模型值。
2. 四份 Linux CubeMX 原始工程加四份派生命令与 RAM 自检工程。两套工程各 8 份 IOC 和 32 份 ELF/BIN/HEX/MAP 对应完全一致。144 个脚位逐个核对。两次生成的 16 份 IOC 均能解析到上述 H7 包。10 个镜像逐一比较 24 个时钟寄存器和 9 项 ST 时钟函数。已修复 TX 忙覆盖，40 个保护用例通过。旧套件和无 SysTick 的旧版工程只作历史资料。
3. 候选代码的 release、debug、sanitize、offline、cross、带完整资产的 cross 分别通过 81、81、81、105、110、174 项 CTest。后三组各含 194 项 Node 子测试。完整环境额外通过 3 项 Linux CubeMX 生成及中止测试。不要重复加总。回执在 `runs/3c78dcc/acceptance/` 及候选 `build/{release-plain,debug-plain,sanitize,offline-plain,cross-plain,qualify}/`。P1/P2/P3 基准输出在 `build/review/stream512-QfWUwA/build/readme-E4geW4`。
4. 固定回放为 108/108 条 M7 路径，另比对 18 个宿主 C 用例。两个历史超时已在原时限下重跑通过，原始失败日志保留。Tiny 的实时选词为 60/60。SmolLM2 完整解码器实时选词只跑前 7 个位置，原生直连和两路串口合计 36/36，HAL 为 22/24，尚缺下述两条。只用 DDR 实际读回决定下一步。实时汇总 `routes.json` **尚未生成**。
5. 四个宿主 C 计算节点的长测在 `runs/dc076eb/long/`。六个映像、两种调度，12 个进程均正常写出 512 位置、508 个输出词元的 JSON。最后完成 `balanced-w8a8-pipeline.json`，文件 SHA-256 为 `49fe017087582494b10f295467e1b56d4c869548f457f1ebc81ea2733981c45d`。六份参考已逐项独立重读 451,805,184 个 F32，保持负零，78 条报告反例已拒绝。**尚未做最终十二份统一复算**，不能把宿主长测表述为 M7 全长测试。
6. `runs/3c78dcc/attention/summary.json` 的 SHA-256 为 `5893210bed0bc94fb3e25a680c1afca3bf99fcc5a2ba4f1d382345d2a86eaba4`。M7 仅注意力子计划核查了位置 0、6、127、128、255、256、383、384、511 的全部 30 层。六个映像 × 两调度 × 两 RX 共 24 条通过，3,732,480 个 F32 逐字节一致，613,440 段 DMA、129,600 次提交，另有 144 项报告复查、80 项改坏的报告均按预期处理。无需再跑。
7. 原生 Transformers 固定前缀 F32 有 **20 / 1,029,504** 个值超过既定容差，仍记为未通过。11 组诊断对照将运算顺序对齐后能逐位相同，不能替代原生结果。六组贪心与时序重放已核对，输出存在重复，词元一致不代表文本质量。Qwen3.5-0.8B 仅为两种量化的独立文本路径，v0.1 设备不直接加载。
8. 仍缺实板型号、供电、时钟、布线、硅修订、选项字节与保留扇区、调试选路协议与探针身份、FPGA/OSPI 对端约定。用户自行实现调试路由板。所有测试为软件或模拟 MMIO，`hardware_verified=false`、`deployable=false`。不得依据这里的标称频率推断实测吞吐或直接烧录。

## 下次继续的顺序

### 1. 核实并补跑两条中断项

`runs/b5ea543/feedback` 是原生短程。`runs/ca7983f/hal-feedback` 是 HAL 短程。暂停时仅中断 `canonical-f32-pipeline-rx0` 与 `canonical-f32-pipeline-rx2`。两者均未产生成功 JSON，父进程和子进程都已退出，暂停前后日志在 `runs/pause-20261227/paused-logs/`。原目录已让出这两份日志名，以便重新开始。停止前 RX0 还有一次因并发压力达到 4200 秒保护上限的历史失败，在 `runs/ca7983f/hal-feedback/retry-history/canonical-f32-pipeline-rx0.1.log`，SHA-256 为 `014c144c1101c9603def9595a1c100a315aa72124185a0b9cb7c722924938c3c`。这和此次手动中断是两件事。

以下命令沿用首段变量。仅在明确继续开发后、确认目标文件不存在且没有在跑的同名进程时执行。建议在 Linux 持久终端（例如已安装的 tmux）中串行运行，保留每条 4200 秒的原保护条件。脚本绑定的临时克隆是 `build/review/halfinal-bDzdZq`，提交 ca7983f。脚本自检源码和库哈希，不会覆盖已有输出。每条预计约一小时，具体依宿主负载。重启后先查可用 CPU，必要时更换第二参数。

```bash
cd /home/ryan/SiANT_Sim
h="$PWD/runs/ca7983f/hal-feedback"
ls -l "$h"/canonical-f32-* || true
bash "$q/resume-hal.sh" 0 1 && bash "$q/resume-hal.sh" 2 7
bash "$q/status.sh"
```

只有各自日志出现一条 matched HAL19 且成功 JSON 落盘才计通过。若再次超时，先查完整错误，保留失败日志及摘要，换空闲核重跑缺项。不要放宽校验，不要删历史记录。

### 2. 生成两份尚缺的汇总

宿主 C 汇总可以独立先做。`status.sh` 已确认 12 份长测共 6,144 个位置的计数与反馈关系，仍需将结果与完整参考和原生短前缀交叉验证。`close-host.sh` 调用 `build/review/long-audit-qa/_release` 的核验器，比较 `build/review/attn19-d/_release` 并保留脚本。第二条汇总要等原生 36 与 HAL 24 都通过，使用 `build/review/fullflow-DR64Wg`（dc076eb）。脚本已保存并检查语法，尚未执行最终汇总。若已存在输出，要先验证来源，不要覆盖。

```bash
test -e "$root/runs/dc076eb/long/summary.json" || bash "$q/close-host.sh"
# 以下只在两路 HAL 成功后执行
test -e "$h/routes.json" || bash "$q/close-routes.sh"
python3 -B -S "$s/_release/attention_review.py" --root "$root" --source "$c"
python3 -B -S "$s/_release/long_review.py" --root "$root" --source "$c"
```

### 3. 完成交接文档和归档

- `$s/README.md`、`$s/docs/HANDOFF.md` 及 `$s/docs/progress/{boards,models,acceptance}.md` 是最新草稿，尚未提交。先复制到新审核目录。验收文档含 `@@rows@@`、`@@long@@` 两个待填标记。前者取 routes.json 的 tiny、smollm2 汇总，后者取 12 份长测实际总表和 `$q/attention-section.md`。`$q/draft-context.json` 保留表格字段、预期值、格式模板及历史超时信息，只作资料，不要直接执行其中字符串。不得提前填通过。
- 在文档如实记录此前 RX0 超时、本次用户暂停和实际重跑结果。`$s/_release/package.py` 应纳入原超时日志并核对上文摘要，`_release/readme.md` 也需补充。网页、生成器、核验器、浏览器脚本在 `$s/_release`，补充验证在 `$s/_qa`。已有 `build/review/att-test-full/` 是草稿预览，已过五种屏宽和注意力报告恢复测试，缺真实模型最后两路及完整长测展示，不能作为最终包。
- 在候选的独立克隆中只纳入上述五份文档，确认原始 D1–D7 未变，检查 `git diff --check` 和 `python3 -B -S "$s/_qa/notes_check.py" "$PWD" $(git ls-files -- '*.md')`。再提交文档。`$q/review.example.sh` 是参数示例，先把 REVIEW_DIR、DOC_CLONE 换成新目录名，输入按其期望放到根目录下 build/review/。网页参考代码版本固定为 3c78dcc，打包的 checkout 应为文档提交。合入前用 --preview，核对新页面、手机布局、所有位置及归档还原。
- 合并前核实四个工作树、原图和基线，根目录预期有未跟踪的 PROGRESS.md 和 docs/img/，老的仅允许图片的状态检查需适配。只从本地审核克隆取回已验提交，确认祖先关系后用 `git merge --ff-only`，依 docs/PARALLEL.md 快进三个开发分支。保留本文和图片，不推送。若其他人有新修改，先审查再决定。
- 合入后从主线全新导出并复跑下方命令。确认完整 CTest 名单、194 项 Node 和额外 3 项 Linux CubeMX 通过。主工作树早期 build/debug、release、offline、cross 缓存还没重建，先备份再按预设更新。最后复跑 README 的 P1、P2、P3，比较数值和模拟时间，复核 doctor、引脚及 10 个时钟快照。

```bash
cd /home/ryan/SiANT_Sim
dest="runs/$(git rev-parse --short=7 HEAD)/post-merge"
python3 -B tools/acceptance.py --preset cross --assets "$PWD" --rebuild --jobs 3 --output "$dest"
```

- 仅在主线复验成功后，用新的输出目录去掉打包命令的 --preview，重新生成独立 HTML 和 ZIP。检查包内 README 链接，解压后执行 `sha256sum -c --quiet SHA256SUMS` 和 `python3 -B verify.py --git`。从 bundle 另行恢复，复测 Release 与 P3，保留最后 SHA-256。真正板级工作需先取得硬件与协议，再确认身份和操作授权。
- README、boards.md 包含独立复建和管理台命令。下次可直接要求“读取 Linux 项目 PROGRESS.md，从暂停处继续，CubeMX 只用 Linux”。无须依赖上次聊天、Windows 盘符或工具内存。

## 修改文件索引

本轮候选相对主线 89faa13 修改 73 个文件，新增 9,084 行、删除 234 行。完整累计变动相对最初规划为 494 个文件。详细清单位于 [本轮变动](runs/pause-20261227/candidate-files.tsv)、[增删行数](runs/pause-20261227/candidate-lines.tsv)、[累计文件](runs/pause-20261227/design-to-candidate.tsv)、[提交历史](runs/pause-20261227/candidate-commits.txt)。除这 73 个文件外，还需保留前述五份文档草稿、离线报告源码和各实验目录。下列清单由 Git 直接导出，A 表示新增，M 表示修改。

```text
A	apps/manager/cube-clocks.mjs
M	apps/manager/cube-suite.mjs
M	apps/manager/cubemx-report.mjs
M	apps/manager/ospi-report.mjs
M	apps/manager/server.mjs
M	apps/webui/cubemx.css
M	apps/webui/cubemx.mjs
A	configs/acceptance/linux-lab.json
M	docs/progress/firmware.md
M	docs/progress/sim.md
M	docs/progress/webui.md
M	firmware/h723/board.c
M	include/siant/clock.hpp
M	src/core/clock.cpp
M	src/runtime/exchange.hpp
M	tests/firmware/CMakeLists.txt
A	tests/firmware/m7/route_layout.c
A	tests/firmware/m7/route_model.py
A	tests/firmware/port/feedback_entry.py
A	tests/firmware/port/feedback_hal19.py
A	tests/firmware/port/feedback_hal19_entry.py
A	tests/firmware/port/feedback_hal19_node.c
A	tests/firmware/port/feedback_hal19_probe.py
A	tests/firmware/port/feedback_hal19_test.py
A	tests/firmware/port/feedback_port.py
A	tests/firmware/port/feedback_probe.py
A	tests/firmware/port/feedback_test.py
A	tests/firmware/port/hal19.c
A	tests/firmware/port/hal19.ld
A	tests/firmware/port/hal19_model.py
A	tests/firmware/port/linear19.c
A	tests/firmware/port/linear19_model.py
A	tests/firmware/port/test_hal19.py
A	tests/firmware/port/test_linear19.py
A	tests/firmware/route_check.py
A	tests/firmware/test_routes.py
M	tests/integration/CMakeLists.txt
A	tests/integration/check_acceptance.py
A	tests/integration/check_context_archive.py
M	tests/integration/check_design.py
A	tests/integration/check_feedback.py
A	tests/integration/check_feedback_512.py
A	tests/integration/check_feedback_matrix.py
A	tests/integration/check_feedback_test.py
A	tests/integration/check_greedy_teacher.py
A	tests/integration/check_hal_feedback.py
A	tests/integration/check_pins.py
M	tests/integration/check_rounding_trace.py
A	tests/integration/feedback_matrix.py
A	tests/integration/feedback_routes.py
A	tests/integration/firmware_512.py
A	tests/integration/firmware_feedback.py
A	tests/integration/test_firmware_512.py
M	tests/simulator/CMakeLists.txt
A	tests/simulator/arbitration_grid.cpp
M	tests/simulator/cluster.cpp
M	tests/simulator/export_replay.cpp
A	tests/simulator/feedback_check.py
A	tests/simulator/feedback_engine.cpp
A	tests/simulator/ospi_scan.py
A	tests/simulator/replay_stream.hpp
M	tests/webui/browser.test.mjs
A	tests/webui/cube-clocks.test.mjs
M	tests/webui/cube-suite-fixture.mjs
A	tests/webui/h723-clock-snapshot.json
A	tools/acceptance.py
M	tools/boards/hal/board_hal.c
A	tools/boards/pin_review.py
M	tools/experiments/context_limit.py
A	tools/experiments/ospi_sensitivity.py
A	tools/reference/smollm2_greedy.py
A	tools/reference/smollm2_interventions.py
A	tools/reference/smollm2_residual.py
```
