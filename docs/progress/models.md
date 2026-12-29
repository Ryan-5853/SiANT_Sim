# 模型、参考与误差记录

**先核对同一份模型，再评价量化质量。** 对每个镜像，模拟器独立执行按下标顺序的 F32 乘加或量化内核。离线 CPU 参考另行读取模型，核对逐层、逐位置的输出和生成序列。外部框架用原始权重评估误差和文本质量。三者均在 Linux 上运行。本文所有速度都是人工资源配置下的虚拟结果。

## Tiny 与 SmolLM2

Tiny 的全零、非零两套输入各执行 F32、W8A8 和 W4A8。可直接执行 `ctest --preset offline -R '^integration.tiny_replay$'`。完整记录见 `runs/d4273f8/tiny/`。六组共 14,157 个逻辑批次，386 次重试，12 次 RESET，逐次检查 C++ 和 C 固件返回及有效区。另见[四节点回放](acceptance.md)。

[SmolLM2-135M 基础版](https://huggingface.co/HuggingFaceTB/SmolLM2-135M/tree/93efa2f097d58c2a74874c7e644dbc9b0cee75a2)锁定提交 `93efa2f097d58c2a74874c7e644dbc9b0cee75a2`，原始 BF16 文件 269,060,552 B。输入为 `The capital of France is`，不自动添加 BOS，分词为 `[504,3575,282,4649,314]`。强制前缀追加 `[7042,30]`，greedy 另从五个提示词元生成四个词元。最后一个只采样，不再反馈，故前向计算分别覆盖 7 和 8 个位置。每个位置检查 147,072 个 binary32 值。

`runs/d4273f8/` 保存这一轮冻结程序的 `HEAD`、`TREE`、`sources.sha256`、`bin.sha256`。`canonical/`、`balanced/` 和 `fitted/` 分别存放基准、通道缩放和按行拟合的 `suite.json` 与 `metrics.csv`。每个子实验保留输出目录，`reference-check.json` 绑定本次运行的摘要。六个镜像共比较 **13,236,480 项**，没有 binary32 差异。Timing 只回放已采样的 ID 和批次，不能充当数值参考。

| 镜像与方法 | 权重 B | 已分配 DDR B | 贪心生成 ID | 批次 | 首词秒 | 稳态 token/s |
|---|---:|---:|---|---:|---:|---:|
| F32 基准 | 538,060,032 | 562,402,304 | 260, 3575, 282, 260 | 468,216 | 28.811 | 0.17350 |
| W8A8 基准 | 135,439,104 | 159,781,376 | 260, 3575, 282, 260 | 217,008 | 12.202 | 0.40950 |
| W8A8 通道缩放 | 135,439,104 | 159,781,376 | 260, 3575, 282, 260 | 217,008 | 12.202 | 0.40950 |
| W4A8 基准 | 82,354,944 | 106,697,216 | 3807, 281, 260, 1798 | 217,008 | 11.744 | 0.42544 |
| W4A8 通道缩放 | 82,354,944 | 106,697,216 | 253, 2240, 282, 216 | 217,008 | 11.744 | 0.42544 |
| W4A8 按行拟合 | 82,354,944 | 106,697,216 | 260, 3575, 282, 4649 | 217,008 | 11.744 | 0.42544 |

这些输出用于检查执行与采样。即使最前面的选择一致，也不能据此判断模型回答问题的能力。表中的速度取默认四节点短序列。流水、常驻、合批和不同互联另见[调度对照](acceptance.md)。

用 `3c78dcc` 的全新 Release 构建复跑了首页的 W8A8 基准。固定前缀、贪心和 Timing 三次运行的计划、批次账本、验证文件及验证摘要均与 `runs/d4273f8/canonical/` 的对应文件逐字节相同。两次数值运行共比对 2,206,080 项，差异为零。贪心与 Timing 各执行 217,008 批，均为 19,527,942,946 虚拟 ns。新旧 `summary.json` 除宿主墙钟与新增的四项零值 Host 派发统计外相同。复验目录为 `runs/resume-20261227/quick/decoder/`。

### 外部框架对照未全部通过

`out/models/quality-01.json` 在同一组七个输入位置比较 Transformers 4.52.4 的 CPU eager F32 与规定次序的 F32。`out/models/rounding-01.json` 再以 FP64 和只替换线性层归约的版本定位差异。逐项门槛保持 `0.0001 + 0.001 × |参考值|`。

- 外部框架对有序 F32 共 1,029,504 项，**20 项超差**。首差在位置 0、第 12 层残差 `x[116]`，框架值 −0.04499465972，有序值 −0.04514696449。绝对差 0.00015230，允许 0.00014515。该坐标是残差，无独立注意力头或量化尺度。该位置的参考 top-1 为 ID 808，与第二名相差约 0.35261。
- 同一坐标的 FP64 为 −0.04495447062，替换线性归约后的 F32 为 −0.04496208578。以 FP64 为参考，有序 F32 有 35 项、框架有 0 项、替换线性归约的 F32 有 9 项超差。有序 F32 的最大 logits 绝对误差为 0.00041924，七个位置 top-1 一致。结果支持归约及舍入次序会影响误差，未证明每一项都只有这一项原因。
- 严格脚本会先写报告再返回状态 4。这个差异必须保留。v0.1 按[算子约定](../OPERATORS.md)分别舍入乘法和加法，不为追随另一实现的归约次序更换基准或放宽阈值。

2026-12-27 在 Linux 复验 `3c78dcc` 时，严格对照再次返回 4。新生成的 `quality.json`、`rounding.json` 与上述两份报告逐字节相同。按下方命令从原始账本重新生成的 `trace.json`、`residual.json`、`operations.json` 也都与对应存档一致。复验输出单独保存在 `runs/resume-20261227/numeric/`。这些诊断可复现，原生框架对照仍未通过。

### 从超差坐标定位到批次

`runs/89faa13/trace.json` 与原始数值对照逐项复算一致。诊断器重新核对 7 次前向计算的有序 binary32 参考、清单、数值记录与完整账本，在 409,689 个批次中定位 20 个值、18 组生产者。每个坐标含层、下标、框架值、有序值、FP64、阈值、top-1 与间距、物理池内地址、窗口和代次。下列下标从 0 开始，批次号从 1 开始。

| 位置 | 坐标 | 计算批 | 写回批 | DDR 字节地址 |
|---:|---|---:|---:|---|
| 0 | 第 12 层 x[116] | 20,789 | 20,792 | 562,176,976 |
| 0 | 第 26 层 h[216] | 42,095 | 42,098 | 562,357,856 |
| 0 | 第 29 层 x[190,220,240] | 47,972 | 47,975 | 562,399,224、562,399,344、562,399,424 |
| 0 | logits，14 个词元，分布在 4 个节点 | 48,738 至 58,500 中的 14 批 | 48,741 至 58,503 中的 14 批 | 见各分块的 `ddr_address` |
| 6 | 第 26 层 h[275] | 393,257 | 393,260 | 562,358,092 |

`h` 是注意力残差，`x` 是前馈残差。第一次超差的生产者链为节点 0 上的 ADD、Fabric 分配窗口、节点 STORE、Fabric FLUSH，依次对应第 20,789 至 20,792 批。脚本逐批重构请求、应答和 CRC，检查本地 Y、窗口和 DDR 区间，核对代次 1,965 的写回。层级 `producer_batch` 只标记最终 `x` 的提交，不能直接用它推断 `h` 的来源。审计通过用 `audit_complete=true` 表示，外部对照结果仍为 `numeric_valid=false`。这些地址与时间来自仿真。

### 末次投影与输入传播

[逐项分解工具](../../tools/reference/smollm2_residual.py)先重新运行上述完整账本审计，要求复算的报告逐字节等于指定的 `trace.json`。它再分别从框架和有序实现取得实际输入、权重行以及投影和残差结果。对 `h` 检查注意力输出投影和输入残差，对 `x` 检查 FFN 下投影和 `h`，对 logits 检查共享输出头。全部 134,515,008 个 F32 权重都要与原始框架一致。

设框架与有序实现的当前投影输入分别为 `u` 和 `v`，残差输入为 `a` 和 `b`，权重行为 `w`。用精确二进制有理数计算 `(a − b) + w·(u − v)`，得到输入传播项。再分别计算两种实现完成点积及残差相加后，相对各自精确结果的误差。将框架误差减去有序实现的误差，得到本地舍入项。两项相加严格等于原始有符号差。原始 JSON 同时记录各分量的整数分子和公共分母所用的 2 的指数，支持不依赖显示精度的复核。

- 20 个位置与坐标的组合中，输入传播项的绝对值全部大于本地舍入项，也都超过原坐标门槛。本地舍入项的最大绝对值约为 0.00003451。给末次投影传入完全相同的框架输入，再按有序 F32 重新归约，20 处对照均未超过原门槛，最大绝对差约 0.00003695。
- 首差 `x[116]` 的框架值减有序值约为 0.00015230477，其中输入传播约 0.00015227920，末步舍入约 0.00000002557。这定位了末步收到的偏差，不能由此断言上游所有误差来自同一个算子。
- `runs/a695d19/residual.json` 由两次独立计算得到相同的 SHA-256 `76ded1266fbf3f7413a9886ad36e4efbc0b46d507890acd99dac588683b16f41`。报告中 `numeric_valid=false` 表示端到端严格比较仍有 20 项超差。

### 在 Transformers 中逐类对齐运算

另一次受控实验在原始 Transformers 解码器上临时挂接计算函数，用每次前向传播的实际输入和原始权重独立计算。诊断函数不读取仿真激活或期望输出。输入仍是这 7 个词元。先从完整账本重算原始对照，然后每次换一组函数，最后移除全部挂接，再跑原生前向。原生输出在实验前后完全相等。诊断程序不会改变模拟器、模型文件、原生质量脚本或阈值。

下表每行都和项目有序 F32 比较 1,029,504 项。逐位差异统计任意不同的 binary32 编码，包括门槛以内的差异。各行 7 个位置的 top-1 均一致。表中“有序”线性层按列号递增，用分开的乘法与加法计算。归一化使用有序平方和、标量 `sqrtf` 和除法。SiLU 使用稳定的分支式和 `expf`。旋转表先算双精度角度，最后保存单精度。在线注意力逐个读入可见的键值对并更新状态。

| 计算方式 | 逐位差异 | 超差数 | logits 最大绝对差 |
|---|---:|---:|---:|
| 原生 eager | 1,016,022 | 20 | 0.000373125 |
| 仅有序线性层 | 1,009,439 | 0 | 0.000161171 |
| 再对齐 RMSNorm | 994,467 | 0 | 0.000068098 |
| 再对齐 SiLU | 850,493 | 0 | 0.000050545 |
| 再对齐旋转表 | 848,039 | 0 | 0.000041485 |
| 五类全部对齐，含在线注意力 | 0 | 0 | 0 |
| 五类中仅线性层用原生实现 | 1,012,267 | 6 | 0.000269651 |
| 仅 RMSNorm 用原生实现 | 1,010,396 | 0 | 0.000144958 |
| 仅 SiLU 用原生实现 | 983,707 | 0 | 0.000068098 |
| 仅旋转表用原生实现 | 846,687 | 0 | 0.000042200 |
| 全部对齐后仅把 `sqrtf` 换成 `torch.sqrt` | 983,691 | 0 | 0.000122786 |

只保留原生注意力的条件和第五行相同。各组改变的操作会影响下游算子的激活，外部输入 ID 保持不变，因此差异数不能相加。只替换线性层已消除这份前缀的所有超差，但其余操作也能影响最终结果。五类全部对齐时，按位置、层和字段拼接的两路输出字节 SHA-256 均为 `f40262732a0984880b3c3e33d39673014515b45551097a944d8ed55772d5d2d1`。

在五类全部对齐的前向中，分别把 61 处归一化的 7 个非负输入交给 `sqrtf` 和 `torch.sqrt`。427 对中 77 对相差一个相邻单精度值。用精确二进制分数，将输入与相邻浮点数中点的平方比较，427 个 `sqrtf` 结果都落在应当舍入的区间。首例在第一次归一化、位置 1。输入为 0.010674914345145226，结果依次为 0.10331947356462479 和 0.10331948101520538。该现象只描述本机固定版本、类型和形状。

完整证据为 `runs/66fb89c/operations.json`，摘要 `0ef33ef6b50c071af86454ef9c1a2523cb14f903796c7f5a19e5ca5bdaea4c85`。`aligned_bitwise=true` 只说明对齐后的计算得到相同结果，`numeric_valid=false` 仍报告原生对照未通过。

## 量化选择

固定量化格式不改。W4A8 只压缩可打包的矩阵，词表与共享输出头仍用 I8。候选镜像不覆盖标准转换结果，均从原始权重独立检查 134,515,008 个值与 204,672 个尺度。选择阶段使用 [24 个校准句与 12 个选择句](../../configs/models/channel-balance.json)，以 129 个预测位置对教师的平均 KL 散度作为 CPU 代理排序依据。报告使用[固定 8 句](../../configs/models/smollm2-corpus.json)和另留 24 句。下表 PPL 越低越好，一致数比较教师的 top-1，分母是次词预测数。样本都是短英语片段，仅供回归和选型。

| 方法 | 固定 PPL | 一致数 / 74 | 留出 PPL | 一致数 / 284 |
|---|---:|---:|---:|---:|
| 教师 F32 | 24.58 | 74 | 20.89 | 284 |
| W8A8 基准 | 108.38 | 57 | 106.16 | 233 |
| W8A8 通道缩放 | **24.87** | **68** | **22.18** | **253** |
| W4A8 基准 | 240.72 | 26 | 97.33 | 132 |
| W4A8 通道缩放 | 208.10 | 23 | 97.44 | 133 |
| W4A8 按行拟合 | **74.30** | **43** | **55.37** | **173** |

就这两组样本，优先试用通道缩放的 W8A8。权重容量更紧时，按行拟合比原始 W4A8 更值得试验。两种方案均使用现有指令、行尺度和相同精度的原有存储预算。通道缩放在 W4A8 上没有稳定收益。

1. `siant-channel-pow2-v1` 借鉴 [SmoothQuant](https://proceedings.mlr.press/v202/xiao23c.html) 的通道补偿思想。选用二的整数次幂，归一化或前一投影除以尺度，下一矩阵的对应列乘以尺度。GQA 共用 V 通道时同时调整相关 O 列。检查未量化结果逐位保持。W8 的 QKV、FFN、O、down 系数分别为 0.7、0.8、0.8、0.8，W4 为 0.8、0.6、关闭、关闭，分别试算 49 和 48 组。
2. `siant-row-fit-v1` 对 155,520 行用输入二阶矩加权选择裁剪和步长，17 组试验中选定幂 1、下界 16/32 和三轮最小二乘更新。产物 `steps.f32` 的 SHA-256 为 `a313e5d52af0e1daf8426f47c8eacdfd12cf93be218a38b1dbabd6c4db4c1d31`。只在离线转换时需要此表。

## 512 个位置与上界

每个版本从固定语料的分词循环构造 512 个输入，执行四节点 pipeline、每节点两个窗口、归一化参数常驻，KV 以 128 位置分块。第 513 个输入必须在批次发出前被拒绝。这组测试覆盖位置推进、注意力历史、容量和记账，语料重复，不用于报告困惑度。KV 每个位置写 46,080 B，512 个位置共 23,592,960 B。每个镜像核对 75,300,864 个 binary32 值，六份合计 451,805,184 个，差异为零。Full 共执行 50,878,684 批，Timing 的批数和每个位置的序列化摘要相同。

| 精度 | 批次 | 逻辑账本 B | 分配 DDR B | 仿真时间 ns |
|---|---:|---:|---:|---:|
| F32 | 13,064,314 | 19,472,170,202 | 562,409,216 | 2,337,985,683,518 |
| W8A8 | 7,562,874 | 11,044,082,969 | 159,788,288 | 1,019,844,441,162 |
| W4A8 | 7,562,874 | 11,254,792,268 | 106,704,128 | 946,241,594,442 |

长测使用 `ledger=digest`，保留每位置及全程的批次范围、字节数、SHA-256 和结果，验证 Full 与 Timing 的轨迹摘要及计数。表中“逻辑账本”表示序列化后参与摘要的字节总数，不含权重搬运。没有保存每条命令原文，`frame_replayable=false`。逐帧复查使用单独的固件回放。原始目录为 `runs/d4273f8/contexts/<系列>-<精度>/`。同一精度的变体改变权值与校验值，未改变命令轨迹。W8 两套的批次 SHA-256 均以 `f2ddcd85edfe` 开头，W4 三套均以 `c5dfc2ae1b4f` 开头。

### 五个提示词元开始的闭环生成

`runs/53155b3/greedy/` 的六组实验保留上述四节点资源和调度。初始输入只有 `The capital of France is` 的 5 个词元，EOS 为 0。首个输出由输入位置 4 得到。此后把上次的首选作为下次实际输入，遇到 EOS 或采样满 508 次时停止，不再把最后一个选择送回模型。实际均未遇到 EOS，执行了 5 + 507 = 512 个位置。这样可以分别核对强制输入与生成反馈，不需要把最大上下文改成 513。

每组由独立的有序 CPU 实现重算，比较全部 75,300,864 个 binary32 值和 508 个采样 ID，另在 Timing 中重新送入同一串词元并复核轨迹。六组合计 451,805,184 项，逐位差异为零。批数、仿真耗时、KV 和 DDR 占用与上方对应精度相同。首词耗时为 F32 的 22.051 s、W8A8 的 9.178 s、W4A8 的 8.459 s。连续生成的仿真速率依次为 0.218918、0.501649、0.540637 token/s。本组六条采用默认 EOS 0 的长轨迹都没有提前停止。另在[独立生成复验](generation-replay.md)中把 EOS 设为 260，W8A8 在位置 4 首次选中 260 后停止，强制输入同值的对照不会触发选词终止。

### 和五种固件测试路径对比

从每份长序列的原始 `full/validation.json` 流式读取并核对原 SHA-256，前七个位置按[固件检查点顺序](../../tests/integration/replay_reference.py)重新排列，每个 F32 先按九位有效数字验证能否恢复。每层的 Q 和旋转 Q 之后，按三个 KV 头依次放置 K 与 V，再加注意力输出、两份残差，最后收录全词表分数。每个位置得到 588,288 B。六个映像的这段前缀共 6,177,024 个值，原始长序列重算两次，摘要一致。

[四节点实时固件反馈](acceptance.md#实时选词和四节点-hal-初始化)以相同提示出发，每个位置重新执行，逐步核对这些实际输入、前两名、原始分数码字和逐层检查点的摘要。M7 的完整解码器对照覆盖这七个位置。另在[宿主 C 四节点](acceptance.md#宿主-c-固件连续生成到-512-位置)验证两种调度的 512 个位置及完整词元反馈，用另外的读取器恢复全长每步的检查点，保留七个负零的符号。Timing 没有单独的分数可供比较。

[M7 注意力分块复核](acceptance.md#m7-注意力分块复核)只取 0、6、127、128、255、256、383、384、511 共九个位置的查询，使用每层的实际历史 K、V。六个映像分别用有序 F32 与双精度稠密 softmax 重算。M7 读回结果按有序 F32 逐字节检查，双精度结果只作数值分析。

### 为什么输出重复

用[原生贪心对照](../../tools/reference/smollm2_greedy.py)独立加载原始模型到 Transformers CPU F32。先不读取任何仿真输出，调用 `generate`，使用缓存、单束、无随机采样、重复惩罚系数 1，不禁止重复的词组。逐个核对所选 ID 确实是未处理 logits 的最大项。然后从头一次送入 512 个实际输入，不使用缓存，核对与生成步骤对应的 508 个预测。两次首选全部相同，最小前两名分差分别约 0.051748 与 0.051743。

原生路径生成的 508 个 ID 与仿真 F32 完全相同。它们只有 9 种词元，从开头即呈 13 个词元的周期。这个现象可在原始模型和这个提示上独立复现。采样一致不能消除前述逐层数值超差，也不能据此判断其他提示的生成质量。

| 路径 | 不同 ID 数 | 末段周期 | 末段覆盖 | 共同前缀 | 同前缀首选一致 / 508 |
|---|---:|---:|---:|---:|---:|
| F32 基准 | 9 | 13 | 508 | 508 | 508 |
| W8A8 基准 | 10 | 12 | 501 | 6 | 503 |
| W8A8 通道缩放 | 11 | 9 | 494 | 6 | 506 |
| W4A8 基准 | 5 | 3 | 506 | 0 | 504 |
| W4A8 通道缩放 | 16 | 20 | 508 | 0 | 500 |
| W4A8 按行拟合 | 22 | 26 | 475 | 3 | 496 |

“共同前缀”只从第一个生成 ID 起计，到两边首次不同为止。另一项“同前缀首选”在仿真这条路径的 512 个输入上用原生模型重新运行无缓存前向。每次都给双方同一段历史，共比较 508 次，分叉后也能核对。不同路径使用不同条件，不能把该列当成统一语料上的质量排名。周期取输出末尾至少有三次完整重复的最短长度，再向前扩展到最长匹配，允许前端有不满一个周期的片段。

例如，W4A8 基准第一个词元就选择 3807，原生 F32 选择 260。之后它进入了一个 3 词元的重复段。即使原生模型在这条路径上有 504 次会做出相同选择，两者自由生成时仍然没有相同的开头。比较质量还要看上方固定语料、留出语料和教师分布的结果。

生成脚本来自 `53155b3`，沿用 `a695d19` 的 Release 模拟器。两次提交仅更改了实验驱动和相关测试。框架对照使用 `93ac969`，`runs/93ac969/teacher.json` 保存原生和六个输入路径下的逐位置首选、最小分差及对应报告的 SHA-256。独立重复执行后整份报告相同。

## 在 Linux 复现

在仓库根目录按需执行下列步骤。使用新的输出路径以保留已有记录。仅执行仿真与校验时，直接把 `base`、`bal`、`fit` 指向服务器 `out/models/93efa2f097d5`、`out/models/smollm2-channel-v1`、`out/models/smollm2-w4-row-v1` 即可。

### 环境与模型

服务器已准备好三个相互独立的 Python 环境。重建时参考 [转换依赖](../../tools/models/requirements.txt)、[外部对照依赖](../../tools/reference/framework-requirements.txt) 和 [Qwen 依赖](../../tools/reference/qwen-requirements.txt)。两个框架环境先从 [PyTorch CPU 索引](https://download.pytorch.org/whl/cpu)安装 `torch==2.8.0+cpu`。SmolLM2 使用 Transformers 4.52.4，Qwen 使用 5.4.0，不要混装。测试和运行时不会自动获取大文件。只在没有本地源文件时显式执行 fetch，目标须为新目录。

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 PYTHONDONTWRITEBYTECODE=1
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
v="$PWD/build/model-venv/bin/python"
o="$PWD/build/model-oracle/bin/python"
q="$PWD/build/qwen-oracle/bin/python"
sim="$PWD/build/release/bin/siant-sim"
src="$PWD/out/models/sources/smollm2-135m-93efa2f097d5"
mkdir -p runs
d=$(mktemp -d "$PWD/runs/models.XXXXXXXX")
base="$d/canonical"
bal="$d/balanced"
fit="$d/fitted"
# 仅在需要下载到全新路径时运行
# "$v" -B tools/models/smollm2.py fetch --output "$src"
for fmt in f32 w8a8 w4a8
do
  "$v" -B tools/models/smollm2.py convert --source "$src" --precision "$fmt" --output "$base/$fmt"
  "$v" -B tools/models/smollm2.py verify "$base/$fmt/manifest.json"
done
```

### 框架和候选对照

严格对照脚本和定位脚本分开运行。首条命令在此环境按上文所述返回 4，先审阅 `quality.json`。如在脚本中使用 `set -e`，请在独立步骤执行并记录该状态。

```sh
"$o" -B tools/reference/smollm2_quality.py --source "$src" --images "$base" --output "$d/quality.json"
"$o" -B tools/reference/smollm2_rounding.py --source "$src" --model "$base/f32/manifest.json" --output "$d/rounding.json"
```

以下搜索在 CPU 上运行。版本、语料或归约环境变动都可能导致所选尺度不同。转换器锁定已验证的尺度或幂表，不接受名称相同但内容有变的输入。

```sh
"$o" -B tools/reference/channel_search.py --source "$src" --output "$bal/search"
for fmt in w8a8 w4a8
do
  "$v" -B tools/models/channel_convert.py --base "$base/f32/manifest.json" --precision "$fmt" \
    --powers "$bal/search/$fmt.json" --output "$bal/$fmt"
  "$o" -B tools/reference/channel_quality.py --source "$src" --canonical "$base" \
    --balanced "$bal" --powers "$bal/search" --precision "$fmt" --output "$bal/$fmt-quality.json"
done
"$o" -B tools/reference/row_search.py --source "$src" --output "$fit/search"
"$v" -B tools/models/row_convert.py --base "$base/f32/manifest.json" \
  --steps "$fit/search/steps.f32" --output "$fit/w4a8"
"$o" -B tools/reference/row_quality.py --source "$src" --canonical "$base" \
  --fitted "$fit" --output "$fit/w4a8-quality.json"
```

### 验证短序列与容量

```sh
"$v" -B tools/experiments/decoder_suite.py --simulator "$sim" --images "$base" \
  --precisions f32 w8a8 w4a8 --output "$d/short-canonical"
"$v" -B tools/experiments/decoder_suite.py --simulator "$sim" --images "$bal" \
  --precisions w8a8 w4a8 --output "$d/short-balanced"
"$v" -B tools/experiments/decoder_suite.py --simulator "$sim" --images "$fit" \
  --precisions w4a8 --output "$d/short-fitted"
for spec in canonical/f32 canonical/w8a8 canonical/w4a8 balanced/w8a8 balanced/w4a8 fitted/w4a8
do
  family=${spec%/*}
  fmt=${spec#*/}
  case "$family" in
    canonical) images=$base ;;
    balanced) images=$bal ;;
    fitted) images=$fit ;;
  esac
  "$v" -B tools/experiments/context_limit.py --simulator "$sim" --positions 512 \
    --images "$images" --precision "$fmt" --output "$d/contexts/$family-$fmt"
  "$v" -B tools/experiments/context_limit.py --simulator "$sim" --positions 512 --greedy \
    --images "$images" --precision "$fmt" --output "$d/greedy/$family-$fmt"
done
"$o" -B tools/reference/smollm2_greedy.py --source "$src" \
  --greedy "$d/greedy" --output "$d/teacher.json"
python3 -B tests/integration/check_context_archive.py --forced "$d/contexts" \
  --greedy "$d/greedy" --teacher "$d/teacher.json"
```

仅复核服务器已有结果可用下列命令。脚本需要 12 份 Full 原始 `validation.json`，逐个流式计算 SHA-256。还会核对 Full 与 Timing 的完整摘要、位置连续性、每个预测的独立首选、反馈偏移、513 位置拒绝、归档中的框架预测和原始报告之间的绑定。复核已有结果无需加载模型。重算预测仍需运行上方的推理命令。

```sh
python3 -B tests/integration/check_context_archive.py \
  --forced runs/d4273f8/contexts --greedy runs/53155b3/greedy \
  --teacher runs/93ac969/teacher.json
```

完成基本镜像的短序列复跑后，可按原始 F32 完整账本重新定位差值。只复核已有归档时，将 `--run` 值替换为 `runs/d4273f8/canonical/f32-forced/run`。

```sh
"$o" -B tools/reference/smollm2_provenance.py --source "$src" \
  --model "$base/f32/manifest.json" --run "$d/short-canonical/f32-forced/run" \
  --output "$d/trace.json"
"$o" -B tools/reference/smollm2_residual.py --source "$src" \
  --model "$base/f32/manifest.json" --run "$d/short-canonical/f32-forced/run" \
  --trace "$d/trace.json" --output "$d/residual.json"
"$o" -B tools/reference/smollm2_interventions.py --source "$src" \
  --model "$base/f32/manifest.json" --run "$d/short-canonical/f32-forced/run" \
  --trace "$d/trace.json" --output "$d/operations.json"
```

## Qwen3.5 文本扩展

另有[完整 512 位置的独立贪心生成](qwen-greedy-512.md)和[单目录结果查看](webui-qwen.md)。两套量化历史从同一提示自行选词。下列 8 位置实验和重复前缀对照保留原有口径。

锁定 [Qwen3.5-0.8B](https://huggingface.co/Qwen/Qwen3.5-0.8B/tree/2fc06364715b967f1860aea9cf38778875588b17) 和 [Transformers 5.4.0 参考实现](https://github.com/huggingface/transformers/blob/v5.4.0/src/transformers/models/qwen3_5/modeling_qwen3_5.py)。源文件 488 个张量，文本分支取 320 个，共 752,393,024 个参数。验证范围含 24 层文本解码、线性注意力与全注意力、因果卷积、递推状态、共享输出头。图像编码器未接入，专用计算与回滚逻辑仍属扩展。记录保留 `v01_loadable=false`、`measured_hardware=false` 和空的仿真时间。

1. 输入 `A small gear turns the larger wheel.` 的 8 个词元做强制前缀。F32 对框架检查 4,255,744 项，最大绝对差约 0.000104，当前门槛下无超差。W8 和 W4 分别另对本精度的有序参考检查 4,255,744 项与 1,496 个激活尺度，逐位一致。与 F32 比较，W8 的平均 logits 余弦为 0.99425、top-1 一致 8/8，W4 为 0.87069、4/8。
2. 另给出与前述 SmolLM2 相同提示文本，使用 Qwen 分词 ID `[760,6511,314,9338,369]`。两种调度各运行 8 个位置，W8 输出 `[11751,13,198,760]`，W4 输出 `[279,6511,314,9338]`。每组 1,986,560 个 logits 与量化 CPU 参考逐位一致。结果在 `runs/d4273f8/qwen/`。`*.ref.log` 是独立检查器的 JSON 输出，原始 `result.json` 本身不宣称已通过对照。
3. 在相同缓存和分块约束下，把多个投影块的行尺度和输出留在一组中使用。W8 命令请求从 987,757 降为 535,877，W4 从 745,549 降为 445,349。两种调度在同一精度的 DDR 读写量一致。请求减少不能直接换算成加速比。

| 精度 | 权重 B | 512 位置 DDR 预算 B | 8 位置实际布局 B | 8 位置 AXI / DTCM 预留 B |
|---|---:|---:|---:|---:|
| F32 | 3,009,572,096 | 3,063,823,744 | 超出 1 GiB，作 CPU 对照 | 不适用 |
| W8A8 | 756,481,536 | 810,733,184 | 798,217,856 | 184,832 / 11,456 |
| W4A8 | 507,674,112 | 561,925,760 | 549,410,432 | 250,368 / 11,456 |

512 列来自 `out/models/qwen-budget-v1.json`。F32 仅计算容量预算。W8 与 W4 分别用预算的精确字节数运行了 512 位置强制前缀。两者都在少 1 B 时拒绝分配 `scratch.logits`，并在给出 513 个位置时拒绝执行。两次反例均退出 2。

### 512 个位置的量化文本对照

固定输入 `[32,2526,14034,10263,279,7875,12899,13]` 重复 64 次，选择 `group` 投影，不进行自由生成。每个位置的 248,320 项 logits 由独立 NumPy CPU 实现重算，读取提交后的二进制文件比较摘要、每个 binary32 值及 top-1。词元重复用于覆盖递推、缓存和分配边界，不代表长文质量。该路径没有 ARM 部署和硬件吞吐证据。

| 精度 | 实际分配 DDR B | AXI / DTCM B | 请求数 | 对比 logits | binary32 差异 |
|---|---:|---:|---:|---:|---:|
| W8A8 | 810,733,184 | 184,832 / 13,472 | 40,919,045 | 127,139,840 | 0 |
| W4A8 | 561,925,760 | 250,368 / 13,472 | 35,125,253 | 127,139,840 | 0 |

Linux 的 `runs/89802a2/{w8a8,w4a8}/` 各保留 `context-report.json`、`reference.json` 和 `run/logits.bin`。每份原始输出 508,559,360 B。后者的 SHA-256 分别为 `e3c67b2597eb4bb982bec596561b2b7735dfec96d24c76a8b34cf832cd8fb5d6`、`88e92d2a904ee7ac1ef3daae3bffeb1082ed4f89cd2646b981e65270888a2351`。两组均用冻结的 `89802a2` 生成程序核对，本次验收也检查了独立参考源码摘要。

恢复后逐行重读了这两份原始二进制文件。两者均恰有 512 行，每行 248,320 个有限的 F32 值，SHA-256 与执行结果和参考报告一致。每行按最小下标取最大值，两套各有 512/512 个首选 ID 与参考相同。核对摘要在 `runs/resume-20261227/qwen-raw.json`。这次只复查了已保存的分数和参考记录。

### 重建与重放

服务器已有 `out/models/qwen-decoder-v1` 及 `out/models/qwen-decoder-{w8a8,w4a8}-v1`。只复核生成时，用已有目录替换下述 `stack`、`image`，跳过下载、导出和量化即可。

```sh
qsrc="$PWD/out/models/sources/qwen35-2fc06364715b"
stack="$d/qwen-decoder"
# "$q" -B tools/reference/qwen_attention.py fetch --output "$qsrc"
"$q" -B tools/models/qwen_budget.py --source "$qsrc" --context 512 --output "$d/qwen-budget.json"
"$q" -B tools/reference/qwen_attention.py export --decoder --source "$qsrc" --output "$stack"
mkdir "$d/qwen"
for fmt in w8a8 w4a8
do
  image="$d/qwen-decoder-$fmt"
  "$q" -B tools/reference/qwen_quant.py --decoder "$stack" --precision "$fmt" --output "$image"
  for projection in tile group
  do
    out="$d/qwen/$fmt-$projection"
    build/release/bin/siant-qwen-generate --stack "$image" --prompt-ids 760,6511,314,9338,369 \
      --max-new-tokens 4 --context 8 --save-logits --projection "$projection" --output "$out"
    "$q" -B tests/simulator/qwen_greedy_reference.py --decoder "$stack" --run "$out" > "$out.ref.log"
  done
  "$q" -B tools/experiments/qwen_context.py --generator build/release/bin/siant-qwen-generate \
    --stack "$image" --decoder "$stack" --precision "$fmt" --positions 512 \
    --output "$d/qwen/$fmt-512"
done
```
