# 仿真线进度

## P1 单节点

2026-12-26 的 Linux 离线验收覆盖 P1.1–P1.6。对应提交为 `018b904`（池和协议）、`2166eb0`（端点与预检）、`02370a3`（事件与重试）、`9f3da88`（重传排空）及 `fd0b242`（实验入口和回放）。宿主为 Ubuntu 22.04.5 x86_64，GCC 11.4.0、CMake 3.22.1、Ninja 1.10.1、Python 3.10.12。

### 从仓库根复现

```sh
cmake -S . -B "build/clean debug" -G Ninja -DCMAKE_BUILD_TYPE=Debug -DBUILD_TESTING=ON
cmake --build "build/clean debug" --parallel 4
ctest --test-dir "build/clean debug" -L p1 --output-on-failure --no-tests=error
"build/clean debug/bin/siant-sim" --experiment configs/experiments/p1-fill.json --output runs/p1-debug

cmake -S . -B build/release -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build build/release --parallel 4
ctest --test-dir build/release -L p1 --output-on-failure --no-tests=error
(cd build/release && bin/siant-sim --experiment ../../configs/experiments/p1-fill.json --output ../../runs/p1-release)
cmp runs/p1-debug/events.jsonl runs/p1-release/events.jsonl
```

输出目录必须为空或尚未创建。Python 标准库处理 JSON、参数和归档，入口与同目录 C++20 引擎 `siant-sim-engine` 一起使用。实验内的硬件路径相对实验文件解析。输出包括 `manifest.json`、`result.json` 和开启跟踪时的 `events.jsonl`。多次运行从独立初态开始，结果的 `repetitions` 数组和事件的 `repetition` 标识各次执行。Timing 仅传播有效性，数值输出与校验结果为空。Functional 采用和 Full 相同的调度。

### 已验证结果

- 在 `fd0b242` 上以 CTest 枚举并全量运行，独立 Debug、Release 各 10/10 通过，均无失败或跳过。另行构建 Debug 并设置 `-fsanitize=address,undefined -fno-omit-frame-pointer -fno-pie -funsigned-char -D_GLIBCXX_ASSERTIONS`，链接时使用 `-fsanitize=address,undefined -no-pie`，10/10 通过。Makefiles 的 `BUILD_TESTING=OFF` 构建也成功执行正式实验，未生成测试驱动。
- [ISA §7.1](../ISA.md#71-单条-fill-的完整报文) 的两帧各 52 B 均逐字节匹配。请求从 0 ns 开始，在 173,334 ns 到达。84 个 CPU 周期后于 173,496 ns 发布 32 个 `A5`。346,830 ns 收回应答，下个序号为 2。工作区间仅收发各一帧，命令口合计 104 B，数据口和 DDR 均无载荷。
- 两套构建从不同工作目录运行，事件文件逐字节相同，结果仅 `wall_time_ns` 不同。10 组覆盖 memory、isolation、wire、sequence、batch、control、clock、retry、fill、replay。用例核对错误应答、重复请求、同刻完成优先、重放、含空格路径、重复键及配置边界。
- 超时预算 400,000 ns 时，丢首应答后 746,668 ns 成功，只执行一次。持续丢失时发满三次，在 1,200,000 ns 以 TIMEOUT 结束。预算缩至 346,829 ns 时原应答在 346,830 ns 到达，已发重传排空于 693,497 ns。首次有效应答时刻见 `reply_ns`，含排空的总时长见 `sim_time_ns`。

P1 仅运行合成单节点实验，未测量板级性能。当时的下一项是 [ISA §7.2](../ISA.md#72-从-ddr-到-ddr-的最小-gemv) 的六批微型 GEMV，独立验证票据、行锁、WAIT、DDR 提交和各批时间。

## P2 数据闭环

在主线 `5562f64` 基础上，`35ff8c9` 实现 DDR 对象、窗口代次、缓存行和 F32 内核，`c2365b7` 接通 Fabric、DMA、SIGNAL、WAIT 与重试，`d795cc5` 加入六批实验，`639032c` 完善传输完成校验、计划和时钟溢出诊断。

```sh
cmake -S . -B build/p2-release -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build build/p2-release --parallel 4
ctest --test-dir build/p2-release -L p2 --output-on-failure --no-tests=error
build/p2-release/bin/siant-sim --experiment configs/experiments/p2-gemv.json --output runs/p2-release
```

- `639032c` 在同一 Linux 环境和 P1 的消毒器选项下，独立 Debug、Release、ASan/UBSan 各 18/18 通过，均无失败或跳过。包含 P1 十组、集成两组及 P2 的 storage、windows、dot、dma、commit、gemv 六组。两套常规构建从不同工作目录输出的 `plan.json`、`events.jsonl` 逐字节一致，`result.json` 仅宿主墙钟时间不同。
- 严格按 [六批计划](../ISA.md#72-从-ddr-到-ddr-的最小-gemv) 运行。累计完成时间依次为 3,315、6,593、678,209、681,249、1,137,308、1,140,673 ns。6 个请求、6 个应答、10 条指令、6 MAC。MCU 命令口发 232 B 收 104 B，控制口双向各 208 B。数据口和 DDR 各读 36 B、写 8 B。FLUSH 后从 DDR 的 0x1200 读到 `00 00 10 41 00 00 20 41`，对应 F32 的 [9, 10]。
- 计划单列 DDR 和 AXI 的有效长度、占用、输入来源及前驱。结果逐批保留收发字节、序号及起止时间。Full 和 Functional 校验真实 DDR 字节，Timing 只保留地址、标签、有效性与时间。复核过改变主频、派发费、各通路带宽、换向开销及 DMA 比派发更快的情况。
- 反例覆盖错代、错节点、重复完成、错地址、整行冲突、漏 WAIT、空槽、重复生产、过早 FLUSH、丢应答、通路故障与超时停止。同步和异步搬运均绑定原请求，只有匹配的完成才能发布结果。F32 DOT/GEMV 使用标量寄存器，输入可只读重叠，输出与输入分离，ACC 需已初始化，禁用融合，对非有限数报 NUMERIC。

P2 使用单节点合成资源，不包含板测或真实模型。当时的下一项为 [四节点 W8A8](../SIMULATION.md#32-四节点-4096--4096-w8a8-gemv) 的共享仲裁、尾块与对照实验。

## P3 四节点量化 GEMV

在主线 `1324478` 基础上，`ca7b314` 增加 I8 乘加及 I32 反量化，`1ce74c8` 接入公共时钟、依赖图及共享仲裁，`08219ec` 生成行分片和串行或流水计划，`9c93165` 提供实验与时间线，`ab373b1` 修正共享口重试与并发批次中止，`a38eae0` 分离各次运行的轨道，`5b40e8a` 补齐访问区间和窗口所有权。

### 复现与归档

```sh
cmake -S . -B build/p3-release -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build build/p3-release --parallel 4
ctest --test-dir build/p3-release -N
ctest --test-dir build/p3-release -L p3 --output-on-failure --no-tests=error
build/p3-release/bin/siant-sim --experiment configs/experiments/p3-w8a8.json --output runs/p3
```

同一 `bin/` 目录保留 `siant-sim`、`siant-sim-engine` 和 `siant_profile.py`。默认档见 [p3-w8a8](../../configs/experiments/p3-w8a8.json) 和 [lab-4](../../configs/hardware/lab-4.json)。固定数据按[仿真手册 §3.2](../SIMULATION.md#32-四节点-4096--4096-w8a8-gemv) 生成。允许 `rows` 取 4096 或 4099，K 固定为 4096。硬件支持 1、2、4 或 8 节点，每个节点有独立 UART 和单个半双工数据口，整个集群共享一条控制链路和一个 DDR 服务。默认硬件档的 Host 调度成本为 0。

- `manifest.json` 记录实际配置、单位、来源与构建。打开 `plan.json` 可从对象的 `key` 定位各批次的 `reads`、`writes` 和精确 `ranges`。批次记录端点内顺序、前驱、指令、行区间。窗口表给出代次及交接前后状态，异步操作另列要由 WAIT 回收的本地事件。
- `result.json` 的 `batches` 按全局批次 ID 列出请求与应答原帧、时钟、序号、指令和载荷。重试增加物理帧数，逻辑批次不变。超时根因保留 TIMEOUT，其他已启动且被中止的批次标为 CANCELLED，结束时刻取全局停止点。失败时传输字节表示已开始的事务尺寸，不保证数据可读。
- `trace=true` 时导出按事件顺序排列的 `events.jsonl` 和 Chrome Trace Event 格式的 `trace.json`。持续区间以微秒写入，参数保留整数 ns。每次重复从虚拟零时刻开始，使用互相独立的整数进程和线程号，轨道名由元数据标识。失败时未完成区间截至停止点，原定服务终点保留在 `scheduled_end_ns`。
- Full 和 Functional 计算所有 I32 部分和与 F32 结果。只有全部 FLUSH 成功且窗口和事件槽释放后才校验 DDR 输出。Timing 不建立张量数值，不输出校验结论。切换跟踪不改变调度。

### 基准与对照

`5b40e8a` 在上述 Linux 环境从三个新目录构建。Debug、Release 和 ASan/UBSan（选项同 P1）均为 28/28 通过，无失败或跳过，含 3 组跨线集成和 P3 的 quantized、arbitration、plan、w8a8、timeline、variants、scaling、stress、interruption 九组。Debug 和 Release 从不同工作目录运行，`result.json` 仅 `wall_time_ns` 不同。两套常规构建及 Release 的三个模式之间，`plan.json`、`events.jsonl`、`trace.json` 均逐字节一致。逐轨检查了 30 条轨道上的 2,948 个区间。

- 四节点流水计划从第一批开始到最后一个 FLUSH 应答共 **104,242,505 ns**。排除初始化、探测、RESET 与 Host 后处理。比较全部 4,096 行的 I32 和 F32，F32 前五项为 [−512, −256, 768, 2560, 5120]，末项为 −512。共 256 次 GEMV、16,777,216 MAC，DDR 和数据口各自读取 16,810,000 B 并写入 16,384 B。
- 每节点保留 AXI 143,392 B，保留区结束偏移 167,936 B（不含），空隙 24,544 B，另用 DTCM 4,096 B。共享 DDR 忙 52,636,952 ns、累计排队 3,905,488 ns。控制口忙 839,040 ns、累计排队 9,120 ns。全局时间由同一个事件队列推进。下表的重叠及 WAIT 等待均按节点累加，不能计作全局时间。串行计划的同步 LOAD 在 DMA 完成后继续执行，没有显式 WAIT。

| 四节点策略 | 窗口/节点 | MCU 请求/应答 | 控制请求/应答 | UART / 控制双向 B | 计算与 DMA 重叠 ns | WAIT 等待 ns | 总时间 ns |
|---|---:|---:|---:|---:|---:|---:|---:|
| pipeline | 2 | 272 / 272 | 276 / 276 | 44,672 / 28,704 | 63,544,824 | 194,981,976 | 104,242,505 |
| serial | 1 | 272 / 272 | 276 / 276 | 36,608 / 28,704 | 0 | 0 | 126,518,249 |

固定全局 8 个窗口和共享带宽，将实验 `schedule` 设为 `serial`，逐次修改硬件 `node_count`。每个节点只分 1 个窗口，节点数增加时同步增加本地 UART 和数据通道。输入与结果字节不变，X 和 U 按节点各读一份。加速比以第一行为基准。

| 节点 | 总时间 ns | DDR 忙 ns | DDR 利用率 | DDR 累计排队 ns | 加速比 | 并行效率 |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 498,827,430 | 52,596,113 | 10.54% | 0 | 1.000 | 100.00% |
| 2 | 250,416,276 | 52,609,726 | 21.01% | 203,480 | 1.992 | 99.60% |
| 4 | 126,518,249 | 52,636,952 | 41.60% | 1,220,880 | 3.943 | 98.57% |
| 8 | 65,184,236 | 52,691,404 | 80.83% | 5,697,440 | 7.653 | 95.66% |

- 改为 4,099 行后按 1024、1025、1025、1025 分片，259 次 GEMV，DDR 输出 16,396 B。窗口缩至 32 KiB 或分区改为 11 且 AXI 池缩至 64 KiB 时，原布局被拒。单独改变这两项并分别开启 `replan=true`，每块改为 8 行或 6 行，所有对象重新排布。8 节点流水需要 16 个窗口，固定 8 窗口时显式拒绝。
- 单改 DDR 为 1 MB/s，Full 与 Timing 均为 16,829,270,946 ns，DDR 忙 16,826,438,700 ns。各批次耗时均在 1 s 预算内。共享控制链路上已有应答排队时，尚未发出的重试能在收回应答后取消。双请求回归中原来的误报超时已消失，两批在 6,080 ns 内结束。
- 使用合成成本，未进行板测或真实模型推理。时间线检查覆盖进程与线程标识、重复隔离、元数据及时间单位。该环境没有 Perfetto 解析器，未做可视化导入。当时的下一项是 P4 的 tiny-zero 与 tiny-dense 合成模型验证。

## P4 Tiny 因果解码器

基于 `a15c2ca`，`58c2fa2` 支持 GEMM 和 I8 逐行解码，`a401acd` 增加逐项运算、归一化、RoPE 与量化，`7592227` 增加跨批次在线注意力，`fb8e2b5` 提供只供互测的 `siant-compute-test`。模型布局和计划在 `c140f02`，会话执行在 `574a5e9`，原生分层记录在 `88682d4`，实验入口及独立数值检查在 `a7f081e`。

```sh
cmake -S . -B build/p4-release -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build build/p4-release --parallel 4
ctest --test-dir build/p4-release -L p4 --output-on-failure --no-tests=error
build/p4-release/bin/siant-sim --experiment configs/experiments/tiny-zero.json --output runs/tiny-zero
build/p4-release/bin/siant-sim --experiment configs/experiments/tiny-dense.json --output runs/tiny-dense
```

P4 除沿用 P3 的三个程序文件外，同目录还需 `siant_language.py` 和 `siant_reference.py`。参数采用 [Tiny 固定规则](../OPERATORS.md#63-可复现模型阶梯)。切换 `hardware` 为 lab-1 可复查单节点。可设置 `precision` 为 f32、w8a8 或 w4a8，`tile_rows` 约束投影行块，`kv_block` 控制历史块长。预填与解码均逐位置提交，默认历史块长为 2。Timing 在 `max_new_tokens` 非零时必须提供完整 `replay_ids`，只重放输入，不自行选择 ID。

- 同步 MCU 原语经批次预检与派发，在完成点发布本地写入。动态量化按完整激活取尺度，权重按行取尺度，整数点积逐项检查 I32 范围。W4A8 保留共享 embedding 的 I8 版本，其余矩阵由显式 UNPACK4 展开至受预算限制的 DTCM。F32 和量化路径都将 KV 作为 F32 保存。
- 归一化、残差与 SwiGLU 由设备执行。每节点独占一个窗口，投影按输出行切分，各分片汇合后推进。每组查询头复用同一段 K/V，当前层所有 K、V 分片的 FLUSH 成功后才读取历史。设备状态占用实际本地存储。跨批次检查查询地址、维度、缩放、FIRST 和状态区，禁止中途改写活动查询。
- 每位置都保存独立的层检查点并读取一次完整 logits。Host 读取计入共享 DDR 载荷与换向，采样成本合成设为 0。计时从首个工作批次就绪开始，不含模型准备、探测、RESET 或 tokenizer。名字为 `ttft_ns` 的指标仅覆盖该已加载设备路径。无采样时不计算首个输出时间，不足两次输出时不计算稳态速率。
- `validation.json` 按位置和层保存展开的 Q、旋转后 Q 和 K、V、各头结果、两次残差及最终 logits。用独立的整段因果参考比较，浮点门槛取 atol=0.0001、rtol=0.001，首差记录层、头、元素和提交批次。`summary.json` 与 `validation-summary.json` 省去大向量和报文。Timing 的向量和数值判定留空。

### 验证记录

`a7f081e` 在上述 Linux 环境中独立配置 Debug、Release 和 ASan/UBSan（选项同 P1）。三套各 44/44 通过，无失败或跳过，含 P4 的 15 项测试。Debug 和 Release 从不同工作目录运行 tiny-dense，`plan.json`、`events.jsonl`、`trace.json`、`validation.json` 和 `validation-summary.json` 逐字节一致，`result.json` 仅宿主墙钟不同。两种模型各三种精度分别比较 Full 与 Timing，每组的发送和应答、各批起止、资源与虚拟总时长一致。

| 四节点实验 | 精度 | 虚拟总时长 ns | 请求数 | 逐项最大绝对误差 |
|---|---|---:|---:|---:|
| tiny-zero | F32 | 200,449,880 | 2,796 | 2.21×10⁻⁷ 以内 |
| tiny-zero | W8A8 | 250,232,080 | 3,528 | 2.60×10⁻⁹ 以内 |
| tiny-zero | W4A8 | 256,136,904 | 3,528 | 2.60×10⁻⁹ 以内 |
| tiny-dense | F32 | 254,050,815 | 3,525 | 4.67×10⁻⁷ 以内 |
| tiny-dense | W8A8 | 316,278,565 | 4,440 | 1.55×10⁻⁷ 以内 |
| tiny-dense | W4A8 | 323,659,595 | 4,440 | 1.44×10⁻⁷ 以内 |

- Tiny Zero 输入 [2,5,7]，输出 [7,7]，最终 past=4。最后一个采样值尚未回灌，不能计入 KV。Tiny Dense 额外强制输入 [1,9]，最终 past=5，KV 读 3,840 B、写 1,280 B。三个精度的五个位置取最大值所得 ID 均为 [27,5,7,1,9]。
- 切成单节点 5 行块、历史长 1，与四节点 16 行块、历史长 2 相比，Dense 各层检查点及 logits 均逐位相同。强制丢失第二位置末阶段的首个输出 FLUSH 应答，重发后总共三帧、只执行一次写入，past 保持 1。各层新 KV 作废，历史行保留，失败会话禁止继续，另建会话可重建前缀。
- 上表使用人工合成成本，未测量实板或能耗。P4 只使用合成矩阵。P5 须绑定真实映像并独立比较逐层输出和量化质量。

## P5 SmolLM2-135M 实模

原生流式输出在 `e0cab82`，EOS 重放在 `ced1c9a`，实模入口和批次归档在 `4942384`，配置及实模回归在 `b71130f`。执行入口和 P4 相同，另需随 bin 目录保留 `siant_image.py` 与 `siant_decoder.py`。下列示例要求本地已经备好三种精度的锁定映像。测试框架只在明确给出 `SIANT_MODEL_DIR` 时登记实模组。没有映像时仅能验证配置和部分布局。

```sh
cmake -S . -B build/p5-release -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DSIANT_MODEL_DIR="$PWD/out/models/93efa2f097d5"
cmake --build build/p5-release --parallel 4
ctest --test-dir build/p5-release --output-on-failure --no-tests=error
build/p5-release/bin/siant-sim --experiment configs/experiments/p5-smollm2-w8a8.json --output runs/p5-forced
build/p5-release/bin/siant-sim --experiment configs/experiments/p5-smollm2-greedy.json --output runs/p5-greedy
```

- 当前模型采用 revision `93efa2f097d58c2a74874c7e644dbc9b0cee75a2` 的基础模型，`workload=decoder`，`model` 指向按实验文件定位的 manifest.json。载入前检查全部清单项、映像及分词器摘要，再逐张量比对原生分配。禁止用本机文件流代替容量不足的 DDR。F32、W8A8、W4A8 含全部工作区分别占 562,402,304、159,781,376、106,697,216 B。512 个位置的 K/V 共占 23,592,960 B。
- 输入固定采用已分词 ID，未自动添加 BOS。强制输入的提示序列为 [504,3575,282,4649,314]，追加 [7042,30]。独立生成使用同一提示、空追加序列、四次 greedy，EOS 为 0。各位置跑完 30 层，读取全量 49,152 个 logits。计时包括共享 DDR 上每位置的 196,608 B Host 读取，采样开销暂设为 0。模型准备、分词、探测、复位不计。计时重放需要原始生成序列，若命中 EOS 则在该位置结束。
- `plan.json` 索引分配和各步批次范围，`batches.jsonl` 逐行存计划、真实请求应答及服务区间。每次重复独立建会话和批次文件。详细轨迹默认关闭，开启时流式归并各节点事件，以真实时刻和原队列步号定序。`summary.json` 与 `validation-summary.json` 可独立读取。`validation.json` 保留完整实模检查点，原始运行不声称已做数值参考验证，独立比对结果另行归档。
- 在 Linux Release 下按上述方式配置三套映像，CTest 50/50 通过，含 P5 5 项，无失败、跳过。单位置 W8A8 的 Full 与带轨迹 Timing 的 27,126 批完全相同。共检查 185,958 条原始事件和 101,530 条 Chrome 记录，各类服务区间之和与摘要吻合。探测 1 ns 超时无提交，DDR 比实际需求小 1 B 时在启动前拒绝。

| 四节点精度 | 七位置强制输入 ns | 四次生成总时长 ns | 首个输出 ns | 持续输出 token/s | 四个输出 ID |
|---|---:|---:|---:|---:|---|
| F32 | 40,337,961,918 | 46,102,199,882 | 28,810,759,940 | 0.173496 | [260,3575,282,260] |
| W8A8 | 17,085,487,099 | 19,527,942,946 | 12,201,849,355 | 0.409495 | [260,3575,282,260] |
| W4A8 | 16,444,915,489 | 18,795,861,106 | 11,744,298,205 | 0.425438 | [3807,281,260,1798] |

上述数字来自 lab-4 合成成本，只表示所列已加载设备路径。三份生成结果与实际 ID 重放的 902,232 批逐字节一致。协调线用独立顺序 binary32 参考逐一比较七位置全部检查点和 logits，每精度 1,029,504 个元素，三套均无偏差。该结果验证各自实现，只能用同前缀跨精度比较评估量化质量。

## P6 解码调度与资源对照

`cf67b65`、`3f6b097`、`122044e`、`66aed38` 和 `620e435` 在相同 v0.1 协议上提供以下可选实验。默认仍为 `schedule="row-sharded"`、`norm_policy="stream"`。

- `serial` 沿用相同行切块和路由，每次只放行一组任务。`row-sharded` 允许多节点并发，两个策略各节点各用一扇窗口。
- `batched` 合并合法的同步 LOAD 与计算，聚合尺度和输出。`pipeline` 用两块 AXI 权重区交替，并在同一批内执行 LOAD_ASYNC、当前块 GEMV 与 WAIT。可指定 `windows_per_node=1` 或 2，八节点受八扇窗口总数限制需用 1。
- `paired` 仅接受二或四节点、每节点双窗口。不同节点分担同一输入的 Q→K 或 Q→V 及 gate/up，分别使用合法的 DMA 票据、WAIT 与窗口释放顺序。Tiny F32、Smol F32、W8A8、W4A8 的实验至少需要 6、8、8、10 条记录容量。这个策略减少停等和重复输入读取，权重流量及计算量不变。
- `norm_policy="distributed"` 分派增益向量所有者。`resident` 用相同所有者另行预留 AXI，首位置仍需 PREFETCH 和 LOAD，成功后才复用。每次会话单独建表，失败会话不能恢复。八位置 W8A8 的 pipeline 从 distributed 改为 resident 后，每节点多占 36,864 B，AXI 峰值 258,944 B，增益读取从 1,124,352 B 降至 140,544 B。

从仓库根运行下列已加载设备路径。SmolLM2 需先按主线工具生成并校验 `out/models/93efa2f097d5/w8a8/manifest.json`。表中只列 `lab-4`、合成成本、W8A8、3 Mbaud 的单输入 `[504]`，不包含分词、权重初装或实板时间。

```sh
build/release/bin/siant-sim --experiment configs/experiments/p6-smollm2-pipeline.json --output runs/p6-pipeline
build/release/bin/siant-sim --experiment configs/experiments/p6-smollm2-paired.json --output runs/p6-paired
build/release/bin/siant-sim --experiment configs/experiments/p6-smollm2-resident.json --output runs/p6-resident
```

| 调度 | 窗口/节点 | 单位置 ns | 批数 |
|---|---:|---:|---:|
| serial | 1 | 8,401,417,829 | 27,126 |
| row-sharded | 1 | 2,439,603,787 | 27,126 |
| batched | 2 | 1,897,799,403 | 14,218 |
| pipeline | 1 | 1,901,759,788 | 15,090 |
| pipeline | 2 | 1,854,167,515 | 14,218 |
| paired | 2 | 1,505,306,554 | 9,586 |

单窗口 pipeline 在 1/2/4/8 个节点上耗时依次为 5,068,701,554、2,934,672,558、1,901,759,788、1,478,452,086 ns。四节点双窗口 pipeline 改为 paired 后，单位置 MCU 请求从 6,192 降至 3,057，权重读取保持 135,439,684 B，投影保持 134,514,432 MAC。真实五 ID 提示词生成四个 ID 时，八位置总时长由 14,844,456,270 降至 12,053,209,182 ns，持续吞吐由 0.538620 提升至 0.663233 token/s，首个输出在 7,529,910,390 ns，输出均为 `[260,3575,282,260]`。仅 paired 启用 resident 后为 0.674009 token/s，仅将 paired 提到 6 Mbaud 时为 0.856113 token/s。七位置强制前缀 paired 的 F32 和 W4A8 分别为 29,205,853,358、9,508,767,898 ns。数值与各自 pipeline 逐层一致，Full 与 Timing 按相同实际 ID 重放帧摘要相同。

### 多节点 C 回放输入

`b02444c` 和 `8da0719` 增加仅 BUILD_TESTING 构建的四节点导出入口。以下两种输出都不包含硬件访问。

```sh
build/release/bin/siant-export-replay --model tiny-dense --precision w8a8 --schedule pipeline --ids 2,5,7,1,9 --output runs/replay-tiny
build/release/bin/siant-export-replay --model smollm2 --precision w8a8 --manifest out/models/93efa2f097d5/w8a8/manifest.json --ids 504 --output runs/replay-smol
```

`layout.json` 给出外部 DDR 对象和权限，`metadata.json` 给出本地对象、计数和哈希。每条 `replay.jsonl` 包含 command、expected、label。依赖有序的记录包括真实 RESET/REPORT、每条至多 65,536 B 的 W 初装、MCU 0–3 与 Fabric 128–131 完整双向帧、每位置完成后的 R 回读。只检查逻辑顺序和数值，不复现报文时间。Tiny W8A8 pipeline 有 3,540 批与 8,960 B 检查点，SmolLM2 W8A8 单位置有 14,218 批与 588,288 B 检查点。固件线 C 解释器独立通过 paired 五组的 26,086 帧、951 个 DDR 检查点。

## P7 试验系数与长上下文记录

`1d5af9c`、`7b37ff6`、`04dda45` 增加本地成本表，使用 `configs/hardware/lab-4-external.json` 和相对硬件档路径 `cost/synthetic-example.json`。执行 `build/release/bin/siant-sim --experiment configs/experiments/p7-cost-example.json --output runs/p7-cost` 检查示例，合成结果 270,825,848 ns。使用 `source="fitted"` 需要独立证据，示例为 `synthetic`。

- `events.jsonl` 中 instruction_start.cost 记录基准算术项、流量和实际派发。实际周期为派发加额外开销，再加算术与访存两项中的较大者。算术按基准周期乘 ppm 后除以一百万向上取整，AXI 和 DTCM 项分别按字节和系数向上取整后求和。尺度系数范围 1–100,000,000 ppm，派发范围 1–4,294,967,295，额外开销允许 0。
- 可配置的 op/fmt 数值组合是 18–19/0，32–34/1 或 2，35/1 或 3，36–41/1，42/2，43/2 或 3，44–45/1，46/4。manifest.cost_profile 和 cost_defaults 区分外部表和默认来源。ATT_END 使用 2d 作为合成算术基准，若仅 op=45、fmt=1 配置 6,000,000 ppm 且额外开销为 0，则算术为 12d。d=64、派发 52 时含流量上限共 374 或 820 周期，见 SIMULATION §2.4。
- `bedfed2`、`3d0bf0d` 支持显式 `ledger="full"` 与 `ledger="digest"`。省略该键保持原始逐批输出。digest 对实际 JSONL 的 UTF-8 原始字节含换行计算整体及分位置 `batches_bytes`、`batches_sha256`，标记 `frame_replayable=false`、`batches_file=null`。逐位置 `validation.json` 内容不变，只有摘要无法恢复逐帧记录。实测两位置 W8A8 的 28,314 批共 39,853,750 B，两模式摘要相同，结果目录由 43,777,911 B 降至 3,924,139 B。
- `319ce0f` 按 64 B 合并 UNPACK4 临时写入，覆盖后段非法半字节。W4A8 七位置的 99,526 批仍为 11,981,147,275 ns。宿主执行加速不影响模拟时钟。

`04dda45` 的独立 Release、Debug 和 ASan/UBSan 构建在当时的配置下各通过 66/66。可选真实模型测试依赖 `-DSIANT_MODEL_DIR=/绝对路径/93efa2f097d5`。

## Qwen3.5 文本数值实验

`33dcd22`、`8485144`、`4446a24`、`3c2c1ab` 实现两种注意力和 C11 内核。`0184ccd`、`109e073`、`1ea597d` 增加完整层、24 层串接、绑定词表和整位置事务。`053bf00`、`3056e6c` 增加 I8 激活与两种权重量化。该实验使用独立入口。默认只做数值和逻辑张量流量检查，不占用 v0.1 操作码，不能据此推断实板能部署或达到的速度。

下例的 `Q` 目录需已有主线工具生成并校验过的快照，省略相关 CMake 参数时只运行不依赖权重的测试。模型锁定 Qwen/Qwen3.5-0.8B 的 `2fc06364715b967f1860aea9cf38778875588b17`。输入为 8 个实际文本 ID，按层验算直接读取上一层输出，按位置验算则等同一位置的所有层连同输出投影完成才发布状态。两条路径均从实际共享词表取行，期望张量仅供评分。

```sh
Q="$PWD/out/models"
cmake -S . -B build/qwen -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DSIANT_QWEN_DIR="$Q/qwen-attention-v1" \
  -DSIANT_QWEN_DECODER_DIR="$Q/qwen-decoder-v1" \
  -DSIANT_QWEN_W8A8_DIR="$Q/qwen-decoder-w8a8-v1" \
  -DSIANT_QWEN_W4A8_DIR="$Q/qwen-decoder-w4a8-v1"
cmake --build build/qwen --parallel 4 --target siant-qwen-test siant-qwen-device-test siant-qwen-kernels-test siant-qwen-layer siant-qwen-attention
ctest --test-dir build/qwen -L qwen-experiment --output-on-failure --no-tests=error
build/qwen/bin/siant-qwen-attention --manifest "$Q/qwen-attention-v1/layer-0/manifest.json" --tile-cols 17 --inject 1:tile-9 --output runs/q-att
build/qwen/bin/siant-qwen-layer --manifest "$Q/qwen-decoder-v1/layer-3/manifest.json" --inject 2:commit --output runs/q-full
build/qwen/bin/siant-qwen-layer --stack "$Q/qwen-decoder-v1" --output runs/q-chain
build/qwen/bin/siant-qwen-layer --stack "$Q/qwen-decoder-w8a8-v1" --execution position --interrupt 3:head:commit --tile-cols 17 --output runs/q-abort
```

- 单位置执行在开始下一次尝试前逐字节检查已发布状态，丢弃待提交的双版本状态与卷积历史，清除未提交的 KV 行。新尝试使用更大的票据，旧确认、重复完成、错误票据及重入均被拒绝。注入点 `0:0:history`、`4:17:tile-9`、`7:23:commit`、`3:head:commit` 的 F32 结果均与正常执行的 25 份 actual.bin 字节一致。每层 result.json 的 comparisons 给出字节偏移、形状、首差和最大误差位置。
- 每精度比较 4,255,744 个值，含全部 1,986,560 个 logits。F32 对 Transformers 5.4.0 CPU eager 的容差为 `1e-4 + 1e-3 * abs(reference)`，无超限，最大绝对误差 0.0001039505，误差与容差比最大 0.467677。量化路径按完整激活向量计算动态 I8 尺度，整型点积后依次乘权重和激活尺度，I4 偶数列在低半字节，共享词表始终用 I8。W8A8 和 W4A8 对各自有序 CPU 量化参考的 17,022,976 B 及 1,496 个尺度各自完全相同。F32 与 W8A8 的逐位置 top1 都是 `[220,11,440,506,1788,14034,13,561]`，W4A8 为 `[69153,3202,440,220,2526,14034,13,561]`。量化实现一致性与相对 F32 的质量变化需分别评价。
- 正常 8 位置 `--execution position` 的 `external_tensor_bytes` 按权重实际读取、嵌入取行、双版本状态和历史、KV 读写及回滚清零计算，排除宿主检查点、加载验证和邻接激活临时向量。F32、W8A8、W4A8 分别为 24,402,782,208、6,378,033,184、4,387,573,792 B。每步循环投影的权重片上限 65,536 B，含行尺度和输入输出的单核操作数峰值分别为 73,760、68,244、68,388 B。宿主仍能持有整个当前层，不能把该指标当作全局片上峰值。
- Release 配置中含全部可选 Qwen 快照的 12 项测试通过。C11 内核独立原生测试和 ASan/UBSan 通过。Cortex-M7 硬浮点交叉编译仅检查目标文件，O2 下代码段 3,416 B，数据和 BSS 为 0，最大单函数静态栈 112 B，未包含调用链及 libm。

## P6 成对调度的 53 点复测

`df1e29a` 新增 `tools/experiments/paired_sweep.py`，复用原始 43 点扫描器的实验构造、逐帧记录与独立数值验算，原有设计和结果不变。复现时用已有的 `tools/reference/requirements.txt` 环境，`PY` 代表该解释器，`OLD` 代表原始 `design_sweep.py --scope extended` 的完整目录。复核已有结果仅需系统 Python。两个目录均保留每个设计的摘要和参考检查，新建目录时使用另一个名称。

```sh
"$PY" -B tools/experiments/paired_sweep.py --simulator build/release/bin/siant-sim \
  --images out/models/93efa2f097d5 --baseline "$OLD" --scope extended --jobs 2 \
  --output runs/p6-paired-sweep-01
python3 -B tools/experiments/paired_sweep.py --audit --baseline "$OLD" --output runs/p6-paired-sweep-01
cmake -S . -B build/release -DBUILD_TESTING=ON \
  -DSIANT_REFERENCE_PYTHON="$PY" -DSIANT_MODEL_DIR="$PWD/out/models/93efa2f097d5" \
  -DSIANT_PAIRED_SWEEP_DIR="$PWD/runs/p6-paired-sweep-01" -DSIANT_PAIRED_BASELINE_DIR="$OLD"
cmake --build build/release --parallel 4 --target siant-sim
ctest --test-dir build/release -R p6.paired_scan --output-on-failure --no-tests=error
```

实际模拟器为 `08df00c58e3c` 的 Linux Release 构建，按完整的 5 个提示词 ID 加 3 个生成 ID 计算 8 个位置，4 个输出 ID 为 `[260,3575,282,260]`。24 对仅改变调度和实验 ID，另有 5 个八节点 pipeline 横向对照。全部 53 点的 62,358,528 个有序 binary32 参考值零差异。20 个旧实验同名点重跑的时序、流量、帧摘要全部相同。默认只保留验算摘要，若需逐帧重放须在运行时加 `--keep-ledgers`。

| 节点和调度 | 窗口数 | 传输配置 | 增益 | 首个输出 ns | 持续 token/s |
|---|---:|---|---|---:|---:|
| 四节点 pipeline | 8 | 默认 | stream | 9,274,669,995 | 0.538620 |
| 四节点 paired | 8 | 默认 | stream | 7,529,910,390 | 0.663233 |
| 四节点 paired | 8 | 默认 | resident | 7,433,479,882 | 0.674009 |
| 八节点 pipeline | 8 | 默认 | stream | 7,396,090,850 | 0.675274 |
| 八节点 pipeline | 16 | 默认 | stream | 7,195,597,525 | 0.694068 |
| 四节点 paired | 8 | 仅命令 6 Mbaud | stream | 5,831,430,290 | 0.856113 |
| 四节点 pipeline | 8 | 宽带 | resident | 4,748,250,329 | 1.054741 |
| 四节点 paired | 8 | 宽带 | resident | 3,856,165,328 | 1.299241 |
| 八节点 pipeline | 16 | 宽带 | resident | 3,674,682,579 | 1.363538 |

默认传输为 3 Mbaud 命令口、64 MB/s 数据和 320 MB/s 共享 DDR。表中宽带只在 6 Mbaud、128 MB/s 数据和 640 MB/s DDR 联合成立时有意义，所列每扇窗口均为 64 KiB。四节点 paired 最快配置每节点预留 258,944 B AXI，只有 3,200 B 余量。八节点的更高速率占用了双倍节点和窗口，须单列为容量对照。所有速率基于合成成本，未验证电气、时钟、能耗和实板可行性。

- 对应 24 个同参数 pipeline，paired 持续吞吐提升 12.19%–30.99%。默认四节点八位置少发 25,080 个 MCU 请求，少用 37,056 批。数据通道单独提升至 256 MB/s 时相对收益最大。仅增闲置窗口并未提速。
- paired 仅接受二或四节点且每节点两扇窗口。二节点若用默认 64 KiB 窗口再让每节点常驻 31 个归一化增益，AXI 超过 256 KiB，已用真实入口检查拒绝路径。二节点的三种增益对照都用 32 KiB 窗口，resident 的峰值为 227,840 B。
- 测试用的 [53 点参考表](../../tests/simulator/paired_w8_reference.csv) 保留参数、帧摘要和关键计数。`p6.paired_scan` 核设计矩阵，`p6.paired_scan_assets` 用真实权重执行两组并检查拒绝与篡改，`p6.paired_scan_evidence` 复核原 43 点和新 53 点的完整证据目录。新报告含 `metrics.csv`、`comparisons.csv`、`paired.json`，本次 paired.json 的 SHA-256 为 `c1bef6172c2533b4334406d3c9e588df9de6c959b15eb3d9a9462236830b53cc`。不同生成目录或构建版本会改变元数据哈希，表内数值及帧摘要可直接复测。

### P6 成对扫描的离线迁移复核

`tools/experiments/paired_sweep.py --audit` 同时复核原 43 点基准和 53 点成对扫描。每个设计的 `experiment.json`、`hardware.json` 必须与已绑定的 `run/manifest.json` 内容一致。实验的 `model` 字段保存生成时相对该实验目录的原始路径。搬迁归档时保留这个字符串，审计不会按新工作目录或旧相对地址查找权重。模型身份继续由固定模型名、修订、精度、映像文件名、字节数、SHA-256 和当次独立 CPU 对照绑定。重新执行实验仍需单独提供相符的真实映像。

审计还核对 `run/plan.json` 中的模型、硬件 ID、ISA、调度、窗口、归一化策略、账本文件名、输入词元次序、前驱位置和连续批次区间。每个设计目录及其 `run` 目录必须保留在指定档案内，不允许通过内部软链借用旧树。紧凑归档可省略整份 `batches.jsonl`。若保留，则必须是本地普通文件并通过原帧数和摘要检查。没有逐批文件时，只能检验已存分段的一致性、数量和既有帧摘要，无法由摘要还原逐帧内容。

**复现的迁移错误。** 在 Linux 将已有两点 smoke 样本的 19 份文件移至不同深度、带空格的新目录。旧版 `7dcd8eb` 的审计程序 SHA-256 为 `44051da5dc32f639d2b636edfab7bb3b56ca2c461898864223cea188dab4f838`。两版均接受正常移动的档案。下列每种改动独立进行，恢复原件后再运行下一项。

| 副本中单独改动的内容 | 旧版退出码 | 修复后退出码 |
|---|---:|---:|
| 模型相对路径、pipeline 改 paired、4 节点改 8 节点，各一项 | 0 | 2 |
| 计划中的硬件 ID、账本地址，各一项 | 0 | 2 |
| 设计目录、运行目录各自软链到旧树，另有一项悬空账本链接 | 0 | 2 |
| 恢复全部 19 份文件后与原件逐字节一致 | 0 | 0 |

`p6.paired_scan` 另测无映像的正常归档、错误词元和同时改写两处映像标识。配好两个证据目录后的 `p6.paired_scan_evidence` 会只读核对原 43 和新 53 点，再以两点紧凑副本检查搬迁和上述错误，不启动模拟器。实测 24 组配对、5 个独立 8 节点对照及既有 CSV 全部通过。两份顶层索引摘要不变。

| 档案 | SHA-256 |
|---|---|
| `runs/122044e/extended/design.json` | `55f8573e7a6dfcaa44108468297fe9919ed575dc96b475040ee53199f31a4632` |
| `runs/bdca9d5/paired-sweep/paired.json` | `c1bef6172c2533b4334406d3c9e588df9de6c959b15eb3d9a9462236830b53cc` |

```bash
old="$PWD/runs/122044e/extended"
new="$PWD/runs/bdca9d5/paired-sweep"
python3 -B tools/experiments/paired_sweep.py --audit --baseline "$old" --output "$new"
python3 -B tests/simulator/paired_scan.py "$new" "$old" Sweep.matrix Sweep.invalid Sweep.evidence
```

Python 3.10 的 `p6.paired_scan`、`p6.paired_scan_evidence`、`p6.ospi_sensitivity` 通过 3/3。上面的 3 组 Python 测试在 3.12、3.13 均通过。历史运行资产和既有试验参数没有改动。

## Qwen3.5 受限前缀实验

`7840c88` 将 24 层及共享词表头放入一个 MCU0、Fabric128 和两扇独占窗口。输入为已验证的 `qwen-decoder-{w8a8,w4a8}-v1` 目录。省略 `--execution` 时仍执行先前的逐层验证。示例从已配置的 Release 构建树启动，所有输出目录使用新名称。

```sh
cmake -S . -B build/release -DBUILD_TESTING=ON \
  -DSIANT_QWEN_W8A8_DIR="$PWD/out/models/qwen-decoder-w8a8-v1" \
  -DSIANT_QWEN_W4A8_DIR="$PWD/out/models/qwen-decoder-w4a8-v1"
cmake --build build/release --parallel 4 --target siant-qwen-device-test siant-qwen-layer
ctest --test-dir build/release --output-on-failure --no-tests=error -R 'p6.qwen_(device|bounded)'
build/release/bin/siant-qwen-layer --stack out/models/qwen-decoder-w4a8-v1 \
  --execution bounded --context 8 --window-bytes 32768 --tile-cols 64 \
  --interrupt 3:head:commit --wire-log --output runs/qwen-check
python3 -B tests/simulator/qwen_bounded.py runs/qwen-check
```

默认预留 512 个位置。八位置真实快照和独立顺序量化 CPU 比对的 4,255,744 个数与 1,496 个激活尺度在两种精度下都相等。下表为无中断、每扇窗口 64 KiB、状态每次更新 32 列时的结果，DDR 传输量含激活、状态、KV、权重和行尺度。实际验证只执行了 8 个位置。

| 精度 | DDR 预留 B | AXI 预留 B | DTCM 预留 B | PREFETCH B | FLUSH B | 请求应答对数 |
|---|---:|---:|---:|---:|---:|---:|
| W8A8 | 810,733,184 | 184,832 | 13,472 | 6,245,419,040 | 193,628,160 | 987,757 |
| W4A8 | 561,925,760 | 250,368 | 13,472 | 4,254,959,648 | 193,628,160 | 745,549 |

- `--ddr-bytes`、`--axi-bytes`、`--dtcm-bytes`、`--window-bytes`、`--context` 上限依次为 1 GiB、256 KiB、96 KiB、64 KiB、512。窗口按 32 B 对齐，状态片列数限 8、16、32、64、128，每片的列数 × 512 B 必须装入窗口。DDR 与两个本地池分别校验，刚好装满通过，少 1 B 拒绝。F32 不适用此模式。
- 每次尝试都重新使旧的本地临时区、非活动递归状态与历史、暂存 KV 行和 DDR 工作区失效。FLUSH 完成才允许后续命令看到字节。双版本选择和 KV 前缀长度在全部层和头成功后一起提交。注入中断会检查已发布状态和 KV 逐字节不变，再以新事务票号重试。`aborted_tensor_bytes` 已计入总传输量，撤销有效位不计写流量。
- 上例 W4A8 经历 9 次尝试、8 次提交。独立脚本逐帧核对 1,463,174 对请求和应答的 CRC、端点序号、窗口代次、局部操作数、可见字节、各对象流量和计数。共传输 5,004,612,132 B，其中中断耗费 556,024,324 B。W8A8 另测 `--context 8 --window-bytes 4096 --tile-cols 8 --interrupt 7:22:tile-256`，预留 DDR 798,217,856 B、AXI 86,528 B、DTCM 11,456 B，消耗 14,859,312 对报文。该小窗口只用于边界测试。
- `layout.json` 记录实际分配、权限及对象计数。`--wire-log` 另外生成较大的 `operations.jsonl`，包含真实 v0.1 请求与应答、位置事务和单独标出的本地扩展。无日志时独立脚本只核对布局、总量与哈希。仓库中不包含模型文件和运行日志。
- 现有端点执行搬运、COPY、GEMV、量化、解包、反量化、归一化、RoPE 和逐元素操作。六种实验性本地操作为 `unit_offset`、`causal_conv4_silu`、`delta_coefficients`、`delta_unit`、`delta_tile`、`sigmoid_gate`，只读写声明的池内操作数。单独计数，不赋予 v0.1 指令号。故 `v01_loadable` 和 `frame_replayable` 均为 false，`sim_time_ns` 为 null。运行时单批单指令同步完成，未建立 Qwen 并发和成本模型。DDR 计数不含初始装载、宿主诊断快照和参考比较。以上数据不能推断实板速率或固件已支持 Qwen。

## Qwen3.5 独立 token 生成与投影分组

`266bd16` 新增 `siant-qwen-generate`。输入为十进制 token ID，范围 0–248319，无自动 BOS、分词和解码。生成模式只读取 25 个快照中的权重和尺度，逐层诊断采集关闭。运行只需原生引擎和 Python 标准库。可选独立参考使用 `tools/reference/requirements.txt` 的 Python 与锁定 F32 快照，重新量化权重并在 CPU 重算全部位置。

```sh
cmake --build build/release --parallel 4 --target siant-qwen-generate
build/release/bin/siant-qwen-generate \
  --stack out/models/qwen-decoder-w8a8-v1 --prompt-ids 760,6511,314,9338,369 \
  --max-new-tokens 4 --context 8 --projection group --save-logits \
  --wire-log --output runs/qwen-france
python3 -B tests/simulator/qwen_bounded.py runs/qwen-france
"$PY" -B tests/simulator/qwen_greedy_reference.py --decoder out/models/qwen-decoder-v1 \
  --run runs/qwen-france > runs/qwen-france/reference-check.json
```

- 最后一个提示 token 的 logits 产生第一个输出。最大有限值并列时选最小 ID。默认在采样出 248044 后停止，支持 `--eos-id` 和 `--no-eos`。输入中的同值 ID 不导致停止。`--max-new-tokens 0` 只做 prefill。提示长度加上最多回灌的输出数不得超过上下文，最后一个采样 ID 不再回灌。
- Host 仅在位置提交后读取一次完整 logits，每位置 993,280 B，在 `host_logits_read_bytes` 单列。设备 `external_tensor_bytes` 仅统计 PREFETCH 和 FLUSH，含重试。按需流式导出 `logits.bin`，按位置和词表索引递增，小端 binary32。原始 `result.json` 为 `numeric_checked=false`，参考检查独立输出，保留首差和完整向量摘要。
- 纯合成 `p6.qwen_generate` 用完整 24 层及词表维度的稀疏零矩阵和人工指定的共享嵌入行，检查并列值、两个 EOS、边界 ID、上下文、输出目录、状态撤销和物理帧。可选 `p6.qwen_generate_{w8a8,w4a8}_assets` 需要 `SIANT_REFERENCE_PYTHON`、`SIANT_QWEN_DECODER_DIR` 及相应量化快照目录。
- 锁定 tokenizer 对 `The capital of France is` 给出上述 5 个 ID。W8A8 生成 `[11751,13,198,760]`，即 ` Paris.\nThe`。W4A8 生成 `[279,6511,314,9338]`，即 ` the capital of France`。各自的 1,986,560 个 binary32 与同精度独立参考逐字节相等。另一段 `A small gear` 在两种精度下都生成 ` with a radius of`，各 1,489,920 个值完全相同。W8A8 对 8 个提示 ID 在位置 7 输出头完成后中断重试，实际计算到 11 个位置，2,731,520 个值与重算结果完全相同。以上是定点样例，不能推断总体质量。
- `--projection tile` 为原始默认，每个权重片都读取行尺度并写回结果。显式 `group` 在 QUANTIZE 完成后复用 24 KiB AXI 输入区放置连续行尺度，在 24 KiB 输出区合并最多 6,144 行。DTCM 仍保留本次完整激活码和尺度。每个组采用整数个原始权重片，最后一组按实际长度传输。组大于窗口时按窗口容量分次搬运。两种入口都支持分组，逐层和普通位置模式拒绝此选项。
- 8 个位置、每扇窗口 64 KiB、32 列状态片时，W8A8 的真实请求由 987,757 降至 535,877，W4A8 由 745,549 降至 445,349，分别减少 45.75% 与 40.27%。两者各有 1,816 个输出组，执行投影 MAC 数均为 6,015,156,224。逐对象 DDR 读写量、池预留、权重块数、所有 logits 均与原方案逐字节相等。跨精度的算术工作量相同，指令和传输量分别计。该对照只验证报文缩减，不预测实板速度。
- 带中断的 W4A8 小窗口样例中，原始 1,463,174 个请求应答对在显式 `tile` 下逐字节重现，切换至 `group` 后为 780,209。W8A8 4 KiB 极限窗口下，14,859,312 对降至 6,840,702 对。两轮的全部检查点、DDR 流量和重试过程的字节数各自与原始模式完全一致。

### Qwen 生成器直接取消与报告发布

Linux 独立命令 `siant-qwen-generate` 运行时，把本次尚未提交的文件写在输出目录内的临时子目录。直接向启动器发 SIGTERM 或 SIGINT 时，若使用默认信号处理，启动器记录第一次请求，在接管原生子进程后检查，终止并等待自己仍在运行的直接子进程，再清理临时文件并以原信号结束。它不新建或终止整个进程组。外层的 `compact_session` 仍可管理自己启动的实验进程组。对 SIGKILL、掉电和进程崩溃不承诺自动回收。

所有成功文件先关闭，再在同一文件系统内逐个创建排他硬链接，`result.json` 最后发布。错误报告也先私下完整写出，再排他发布。发布过程中若遇到新出现的文件或空间不足，按逆序仅撤回已经成功链接且当前仍与私有源文件的设备号和 inode 相同的名称。比较用 `lstat`，不会跟随被替换的符号链接。若单个删除操作失败，标准错误会标出残留路径，继续清理其他链接并返回原始发布错误。输出目录须允许硬链接，读取者应等待最终报告。多文件发布和身份检查到删除之间没有跨进程原子保证，运行中避免并发改写同一输出目录。

- 原版的三位置合成样例在首行结束时收到 SIGTERM，启动器退出后原生进程仍写满 2,979,840 B。修订后测试只给本次子启动器发送信号，返回码为 −15，无未回收子进程，输出目录只保留另行写入的文件。两位置 EOS 对照仍只提交 1,986,560 B 的 logits。
- `47308a6` 对真实 W4A8 的 8 位置 `--short` 回归与原 `d4273f8` 的 `layout.json`、`result.json` 逐字节相同。独立 CPU 比较了 1,986,560 个 binary32 值，差异 0，logits SHA-256 为 `442c472cd32d4209f69971060cf5611cfd1c30dbf7817356a3f24fdfcffccd97`。历史 `89802a2` 的 SHA 文件记录当时构建，仍由原版本复验。
- 在现有 `p6.qwen_generate` 中加入启动、阻塞、完成、已发布后的取消和发布失败回归。覆盖同名冲突、已替换常规文件和符号链接、模拟 ENOSPC、回收失败。Python 3.10、3.12、3.13 的两个轻测入口均通过，独立运行方式如下。

```sh
python3 -B tests/simulator/qwen_generate.py "$BUILD/bin/siant-qwen-generate" missing missing \
    Generation.cancellation Generation.publication
```

### Qwen 512 位置生成的资源复算

`tests/simulator/qwen_resources.py` 只读 `manifest.json`、`result.json`、`layout.json`，可直接传入生成目录或已归档的小目录。Python 标准库入口 `audit(path)` 核对文件及布局摘要，返回统计和三个原件的 SHA-256。`verify(manifest, result, layout)` 接收已解析的字典。适用对象为 24 层文本 W8A8/W4A8 的 `bounded` 单节点、两扇 64 KiB 窗口、32 列状态片、`group`、无故障完整提交。支持只做 prefill、固定长度和 EOS 提前终止。指定 `--runs` 的测试还读取两份小型 `reference.json`，比对对应运行的摘要、输入和选词。

```sh
# Q 指向包含 w8a8/、w4a8/ 两份完整默认 EOS 小档的目录
python3 -IBS tests/simulator/qwen_resources.py --run "$Q/w8a8"
python3 -IBS tests/simulator/qwen_resources.py --run "$Q/w4a8"
python3 -IBS tests/simulator/test_qwen_resources.py
python3 -IBS tests/simulator/test_qwen_resources.py --runs "$Q"
```

检查器从 `tools/models/qwen_budget.py` 的形状表与架构约束推导每个投影的片数、合并组数、每位置调用数和本地扩展的操作数流量。核对 607 个 DDR 对象、6 个 AXI 区和 6 个 DTCM 区的容量、权限、地址连续性和 32 B 对齐。18 层递推状态及历史按位置奇偶交替读写两个版本。6 个注意力层各有 8 个查询头、2 个 KV 头，单行 1,024 B，按每窗最多 64 行读取。对 n 次提交，令 T 为 1 到 n 之和、B 为各前缀长度除以 64 向上取整后的总和。键每块需一次 GEMV，值每行一次，故浮点 GEMV 共 48 × (B + T) 次，KV 读取共 98,304 × T B，写入共 24,576 × n B。权重按每位置读取一次另加共享词表的嵌入行和尺度。请求含两次 REPORT、两次 RESET 和一次 HALT，每条请求和应答各 52 B。

两组开启默认 EOS 的轨迹均到达长度上限。5 个提示 ID 开始，选词 508 次、反馈 507 次，末次选择没有再输入。512 位置的 T 为 131,328，B 为 2,304，浮点 GEMV 为 6,414,336 次。每组 KV 读 12,910,067,712 B、写 12,582,912 B。Host 从已提交 logits 读取 508,559,360 B，独立于下表设备读写量。

| 精度 | DDR 分配 B | DDR 读 B | DDR 写 B | 请求总数 |
|---|---:|---:|---:|---:|
| W8A8 | 810,733,184 | 412,390,393,856 | 12,392,202,240 | 40,919,045 |
| W4A8 | 561,925,760 | 285,000,992,768 | 12,392,202,240 | 35,125,253 |

Python 3.10、3.12、3.13 的两组小档复核均通过。反例在总流量不变时交换 K/V 的 1,024 B 或两个历史区的 32 B，在总请求数不变时错记 GEMV 格式，以及额外回送末次选词，均被拒绝。另复验了 `d4273f8` 的两份 8 位置 group 短程和 `89802a2` 的两份 512 位置固定输入记录。后者只做 prefill，反馈数为 0。相同长度下资源量相等不代表词元序列相同。

这里核对聚合资源和元数据中的反馈关系，不读取权重、原始 logits 或逐帧日志，不验证数值、状态内容或原件来源，也不对虚拟时间、硬件能力或实板性能作推断。独立数值验收仍需核对带固定摘要的参考记录。

## v0.1 规范复核和节点时间

`7842724` 补齐 OPERATORS §8.1 的 6 个查询头、2 个 KV 头手算例。两个时间步的零键让概率均等。每组的值首步分别为 1 和 2，次步加入 3 和 8 后分别为 2 和 5，第一步的结果保持不变。逐帧校验数值执行及仅计时的有效区，拒绝零个 KV 头及不能整除的头比例。原有 Tiny 和 SmolLM2 规格不变。

P3、Tiny 和 decoder 在每次运行的 `nodes[i].primary_ns` 中按同一优先级互斥归类时间。每个节点的 9 个非负整数之和等于 `sim_time_ns`。运行顶层的 `primary_ns` 是逐项跨节点合计，分母为节点数乘观察时长。CPU、DMA、串口、DDR 的独立忙时保持原有口径，因此同一时刻可以同时计入多个资源的利用率。

| 主因 | 观察依据 |
|---|---|
| cpu | 已启动的 CPU 指令或派发服务 |
| wait | 显式 WAIT 已挂起，等待 DMA 事件 |
| dma | 数据服务占用本节点的端口及 MDMA，未被前两项覆盖 |
| frame_serial | 命令或控制帧正在串行发送。同一事务中没有其他服务的应答等待或重试定时也归到此项，优先级低于后续三项 |
| ddr_contention | 共享 DDR 已就绪至获准服务的排队区间 |
| port_busy | 通信和数据口已就绪至实际启动的排队区间 |
| window_not_ready | PREFETCH 或 FLUSH 正在使用 DDR，窗口尚未交给下一方 |
| barrier | 本节点等待前驱、前位置或 Host 派发，或本位置完成后等所有节点收尾和 Host 读取 |
| idle | 没有上述依据的剩余区间 |

长上下文的 decoder 在每条无重叠的节点事务链上流式结算，事务内部保留并发区间。P3 可在同一节点上并行发起控制和 MCU 批次，因此按所有实际区间作事件扫描。失败时只计截至本次观察终点的占用，未完成写回不增加提交数。`tests/simulator/resource_checks.py` 用独立逐纳秒计数与 100 组随机短区间检查分类、重叠和截断。

- `longest_window_ns` 给出单次最长窗口占用，`axi_valid_bytes` 和 `dtcm_valid_bytes` 为已分配的有效长度总和，不含对齐留白。原有 `peak_*_bytes` 表示保留空间，`*_high_water_bytes` 表示最高结束偏移。
- `executed_macs` 是已有的实际指令工作量。`effective_macs` 只计已产出结果所需的数学乘加。P3 为 M × K，中断无完整结果时为 null。decoder 对 n 个已提交位置计入所有线性投影和完整词表，另有 n × (n + 1) × 层数 × 隐藏宽度次因果 QK 和 PV 乘加。分母非零时输出 `effective_macs_per_second`。未参与提交的失败尝试仍计入实际负载。
- `weight_read_factor` 按权重及其行尺度的实际 DDR 读取量除以不同权重字节量，P3 对应 W 和 S。仅访问部分权重且没有完整结果时不推断其分母。`cpu_busy_max_over_mean` 为最忙节点与节点均值之比。
- Linux Release 第一次复核 P3、P4、P5、P6 和独立四节点测试共 31/31 通过。P3 的单次最长占窗为 2,997,348 ns。四节点 SmolLM2 W8A8 paired 八位置总时长 12,053,209,182 ns，跨节点合计 48,212,836,728 ns，含命令及控制帧 17,741,953,968 ns、显式等待 12,220,842,464 ns。共完成 1,077,083,136 次有效乘加，单次最长占窗 3,163,420 ns。数据基于合成成本，均未使用板级测量。

## Host 派发与在途取消

P3、Tiny 和 decoder 支持在硬件 JSON 中设置 `host.dispatch_ns`，取值为 0 到 1,000,000,000 的整数。默认档为 0，走原有事件队列，省略派发器及其事件。P1、P2 使用独立链路入口，对非零值报 CONFIG。此项为合成敏感性参数，硬件尚未校准。

- 全局只有一个 Host 派发器。批次的 `ready_ns` 是前驱全部完成的时刻，随后按就绪时刻、端点和批次号排队。Host 服务结束后，命令才能申请控制口或对应 MCU 的 UART。批次 `start_ns` 仍为第一帧首位上链时刻，超时从该时刻起算。重发沿用准备好的帧。探测、RESET、重发及 logits 读取均不重复收派发费。
- `host_dispatches` 为已开始的服务数。服务途中终止仍计一次，`host_dispatch_busy_ns` 只累计终止前的区间，除以观察时长得到 `host_dispatch_utilization`。`host_dispatch_wait_ns` 汇总每个已就绪批次实际等待派发器的时间，含运行终止时仍未获服务的批次。并发等待可使总等待大于观察时长。已派发、仍在排队等待线缆时归入 `port_busy`。同节点另有执行中的指令或 DMA 时，主因仍按上表优先级计算。
- 原始轨迹增加 `host_dispatch_ready`、`host_dispatch_start`、`host_dispatch_end`。它们的 `attempt` 为 0。decoder 的 `services` 保留已开始的 `host_dispatch`，取消时尚在排队的记录标为 `host_dispatch_wait`。未开始发帧的批次其 `tx` 仍为空，不产生设备序号、命令字节或超时计数。
- 四节点 P3 以每次 400 ns 复测，548 次服务共 219,200 ns，累计等待 104,800 ns，运行时间 104,271,705 ns。改为 2,000,000 ns，命令超时 500,000 ns、无重试时，第 30 次服务进行 500,000 ns 即停止。只发出 29 帧，已用服务 58,500,000 ns，累计等待 190,496,880 ns。
- 令每次 25,000 ns，Tiny Dense 五位置为 309,057,455 ns，四节点 SmolLM2 W8A8 paired 单位置 [504] 为 1,617,542,774 ns。默认成本为 0 时 P3、Tiny Dense 和 SmolLM2 W8A8 paired 八位置分别保持 104,242,505、254,050,815 和 12,053,209,182 ns。相同输入重跑后，计划、已启用的事件轨迹、完整数值验证文件与批次摘要均和改动前一致。

## 计划等待关系与最终资源检查

- `run_cluster` 在第一帧发出前检查显式依赖与同端点顺序。遇到环时，`Schedule.issues` 保留所有尚未满足的边，去掉可独立完成的前驱。一个批次跨端点覆盖另一批次输出时会同时标出原生产者。静态检查失败不消耗序号、线缆与时间，未实际执行的前驱不被标成持有者。
- P3 和 decoder 在工作负载或位置末尾调用 `finish_cluster`。保留中的窗口、未消费事件、未结束的注意力与异常端点阻止提交。底层子计划可单独结束，便于验证残留资源和后续释放。失败诊断仅读取元数据，不替程序执行 DROP、WAIT 或 ATT_END。
- 有诊断时 `result.json` 增加 `plan_issues`。每项给出原因、批次与端点、所等批次与端点、最后持有批次和实际路由。窗口另给出索引和代次，注意力另给出状态地址。未知或不适用的坐标为 null。多位置 decoder 使用整次运行的批次号。持有路由按端点、运行代次、序号完整匹配，若资源来自本次子计划以外则只报告路由。正常运行不新增此字段。
- 预检、环和未释放资源已用直接 C++ 端点测试复核。合法无环计划有超时兜底，正常运行无法人为触发无待处理事件且批次未完成的内部异常。该分支也会收集未完成关系并报 PLAN。

## 控制口重发与同刻取消

- 重发在端口仲裁时再次检查线路。线路已被同刻的应答或其他帧占用时，只登记下一次仲裁。有效应答到达会取消尚未发出的重发，已发出的重复帧仍须排空。重发的 `ready_ns` 保留原超时时刻，下一次超时仍从重发首位开始计算。首位上链才增加在途数与帧流量。
- `p3.arbitration` 在四节点、八窗口上按逆序提交四组 PREFETCH、RESERVE、异步加载与 STORE、FLUSH。将换向设为 0、超时缩至 1 ns、允许重发 3 次用于故障注入。旧实现在 15,200 ns 已收到有效应答，却又启动未发出的重试，重复解除依赖，34,960 ns 误报 WINDOW。修复后第 14 批只发送一次，第 16 批等待第 15 批完成并排空后才于 1,175,202 ns 发出，1,179,763 ns 按预算超时，未提交的 DDR 区仍不可读。
- 同一计划将 Host 派发设为 400 ns、换向设为 521 ns、超时设为 2 ms。正常完成用时 781,714 ns，各批丢失首份应答后用时 8,702,522 ns。两轮各批只派发一次，均逐字节读回四段 2,048 B 输出。已取消的计时器不延长观测区间。
- Linux Release 重点回归 53/53 通过，Debug 开启 ASan 与 UBSan 后选测 12/12 通过。与修复前独立构建对照，默认无重发的 P3、Tiny Dense、SmolLM2 W8A8 paired 两位置 [504,3575] 分别仍为 104,242,505、254,050,815、3,010,942,758 ns。逐帧内容或批次摘要、时序、节点指标、已有数值文件及轨迹保持一致。

### 仲裁组合回归

启用 `BUILD_TESTING` 后，单独构建并运行 `p3.arbitration_grid` 即可覆盖 4,968 组确定性计划。下例从仓库根目录执行，假定构建目录已配置为 `build/release`。

```sh
cmake --build build/release --target siant-arbitration-grid-test --parallel 2
ctest --test-dir build/release --no-tests=error -R '^p3\.arbitration_grid$' -V
```

- [组合测试](../../tests/simulator/arbitration_grid.cpp) 覆盖 1、2、4 节点，2 档换向时间，4 档 Host 派发时间，23 个超时边界，0、1、3 次重发上限和 3 种丢包策略。`drop_every` 为 0 表示不丢包，1 或 2 表示丢弃每批或每个偶数批次的首份应答。失败时打印六项复现参数。
- 按帧、指令和传输事件分别核对字节数、重复执行、最晚完成时刻和已提交输出。独立计算每条物理链路和 CPU 的服务时间，检查同一资源的区间互斥。要求 1,826 组成功、3,142 组按预算超时，并单独检查上文第 16 批的同刻取消场景。
- Linux Release 相关回归 13/13，Debug 启用 ASan 和 UBSan 后 9/9。两种构建均得到 45,959 帧请求、38,281 帧应答、3,556 次重复应答、3,102 次运行中合并、21,452 次 Host 派发与 24,804 次传输启动。将相同测试链接到修复前的仿真库，能定位第 16 批在 34,960 ns 的 WINDOW 误报。

## P6 补充实验，H723ZE 两路 Linux 工程的 OSPI1 带宽敏感性

[实验脚本](../../tools/experiments/ospi_sensitivity.py) 只读 Linux 生成归档，按原始文件字节核对 `verify-clocks.json` 所指 `acceptance.json` 的 SHA-256。两路 RX0、RX2 各自绑定资源报告、IOC 与源树摘要、BIN 构建摘要、合成启动探测和时钟报告。两份报告均给出 OCTOSPIM P1 IO0–7、CLK、NCS，MDMA 通道 0 请求 22。假设 HSE 25 MHz，PLL1 的 M/N/P 为 5/104/1，CPU 520 MHz，D1HCLK 260 MHz，DCR2 分频字段为 3，故名义 OSPI1 时钟为 65 MHz。

**边界**　Linux 归档仅验证生成资源与合成 MMIO。若按八线 SDR 每拍 8 bit，纯数据相位上界为 65,000,000 B/s。效率档只缩放这个上界，实际协议、等待周期、电气性能、外设带宽及功耗均未实测。原 64 MB/s 来自 80 MHz 假设的 80%，折合此处名义上界的 98.46%。保留它作历史对照，未修改硬件档、验收阈值或板卡映射。

四节点 SmolLM2-135M W8A8 使用 `full`、固定提示 ID `[504, 3575, 282, 4649, 314]`，贪心生成 4 个 token，逐节点双 64 KiB 窗口，归一化权重常驻。分别固定 pipeline 与 paired，只改变每节点的 `data.bandwidth_Bps`。沿用 3 Mbaud、共享 320 MB/s DDR、单路控制口及数据口启动 2,000 ns、换向 500 ns。TTFT 自已加载模型的首次模拟运行起算，包含模拟 Host 读取、采样，不含分词和权重加载。稳态取 3 除以第 1 至第 4 个生成 token 的秒数。

|每节点 MB/s（十进制）|调度|TTFT 秒|稳态 token/s|UART 峰值 %|DMA 峰值 %|CPU 峰值 %|共享 DDR %|窗口占用 %|
|---:|---|---:|---:|---:|---:|---:|---:|---:|
|64 历史|pipeline|9.178239|0.545706|51.06|30.79|7.64|24.03|39.76|
|64 历史|paired|7.433480|0.674009|42.56|37.73|9.37|29.46|61.00|
|65 上界|pipeline|9.134698|0.548314|51.31|30.47|7.68|24.14|39.71|
|65 上界|paired|7.426439|0.674653|42.60|37.18|9.37|29.49|60.81|
|52 假设 80%|pipeline|9.831449|0.509360|47.67|35.33|7.13|22.43|40.39|
|52 假设 80%|paired|8.074824|0.620329|39.18|42.69|8.62|27.12|61.32|
|32.5 假设 50%|pipeline|11.921791|0.419868|39.30|46.50|5.88|18.49|41.96|
|32.5 假设 50%|paired|10.140833|0.493673|31.19|54.27|6.86|21.59|62.03|
|16.25 假设 25%|pipeline|17.433132|0.286944|26.87|63.46|4.02|12.64|44.46|
|16.25 假设 25%|paired|15.656099|0.319518|20.20|70.17|4.44|13.98|62.98|

- 表中 UART、DMA、CPU 峰值取各节点全程忙碌时间占比的最大值，各列可能来自不同节点且允许重叠。原始表另给四节点平均值和共享控制口占用。各点 AXI / DTCM 最高用量均为 258,944 / 2,368 B。
- 将 64 降至 52 MB/s，pipeline 稳态下降 6.66%，paired 下降 7.96%。paired 相对 pipeline 的稳态增益由 23.51% 缩至 21.79%，在 16.25 MB/s 时为 11.35%。52 MB/s 时 paired 的 DMA 峰值超过 UART。仅凭这一占用排序无法归因，增益只适用于此工作负载、带宽假设与调度组合。
- Linux Release 核心 `d5df46f`，本次输出 `runs/ospi-sensitivity-d5df46f-01` 约 140 MiB。10 点合计 943,620 批，独立有序 CPU 对照 11,765,760 个 binary32，逐位差异 0，均生成 `[260, 3575, 282, 260]`。两条 64 MB/s 结果的总时、首 token 时间、批数、MCU 请求帧数、AXI 峰值和账本 SHA-256 与[原 53 点记录](../../tests/simulator/paired_w8_reference.csv)一致。
- `ospi.json` 和 `metrics.csv` 保存十项指标与摘要。每组保存逐位置数值和 CPU 核验记录。仅流式累计批次 SHA-256，无法逐帧重放。`--check` 重算归档绑定、输入和已存数值证据的摘要，无需权重或 NumPy，亦不重新推理。可额外提供原始归档双向复核。

在已有 Linux 构建和只读模型资产的环境运行。以下 `assets` 指向资产所在仓库，`out` 必须是新目录。复核已有结果时直接设置 `out` 后执行最后三条命令。

```sh
assets=/home/ryan/SiANT_Sim
build=build/ospi-sensitivity-d5df46f/release
out="$PWD/runs/ospi-sensitivity-recheck-01"
suite="$assets/out/st/h723ze-suite-v3/acceptance.json"
clocks="$assets/runs/lab-h723-v3/verify-clocks.json"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
nice -n 12 "$assets/build/model-venv/bin/python" -B tools/experiments/ospi_sensitivity.py \
  --acceptance "$suite" --clocks "$clocks" --simulator "$build/bin/siant-sim" \
  --images "$assets/out/models/93efa2f097d5" --jobs 1 --output "$out"
python3 -B tools/experiments/ospi_sensitivity.py --check "$out" --acceptance "$suite" --clocks "$clocks"
cmake -S . -B "$build" -DSIANT_OSPI_SENSITIVITY_DIR="$out"
ctest -j1 --test-dir "$build" --no-tests=error -R '^p6\.(ospi_sensitivity(_evidence)?|paired_scan)$' --output-on-failure
```

默认 `p6.ospi_sensitivity` 不需要模型或 Linux 归档，覆盖双路绑定、摘要过期、重新绑定后的单路错误、参数与目录拒绝、计时和占用边界。设置 `SIANT_OSPI_SENSITIVITY_DIR` 后再注册 `p6.ospi_sensitivity_evidence`。本轮两项与 `p6.paired_scan` 共 3/3 通过。

## P6 补充验证，按外部输入逐位置生成重放命令

[siant-feedback-engine](../../tests/simulator/feedback_engine.cpp) 是 `BUILD_TESTING` 下的 Linux 测试程序，复用[固定前缀导出器](../../tests/simulator/export_replay.cpp)的[命令编码与检查点读取](../../tests/simulator/replay_stream.hpp)。每次请求只调用一次现有 `Session::submit`，保留同一会话的 KV、端点序列和窗口代次。生成端提供 C++ 预期字节，下一位置的 token 由外部控制器从固件实际返回的 logits 确定。生成端不采样，也不将命令行序列化顺序作为吞吐证据。

```sh
build=build/feedback-4ece094-01/release
cmake -S . -B "$build" -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
nice -n 12 cmake --build "$build" --parallel 1 --target siant-feedback-engine siant-export-replay siant-sim
nice -n 12 ctest -j1 --test-dir "$build" --no-tests=error -R '^p6\.(feedback_stream|export_tiny)$' --output-on-failure
engine="$PWD/$build/bin/siant-feedback-engine"
work=$(mktemp -d "$build/feedback.XXXXXX")
(cd "$work" && printf 'prefill 63\ndecode 0\nstop\n' | "$engine" tiny-dense w8a8 pipeline stream -) > "$work.jsonl"
```

- 参数依次为模型、精度、调度、`stream`、映像。Tiny Dense 和 Tiny Zero 的模型名为 `tiny-dense`、`tiny-zero`，映像填 `-`。`smollm2` 要求外部控制器先验证清单与映像，再传入普通映像文件绝对路径。支持 `f32`、`w8a8`、`w4a8` 和 `pipeline`、`paired`，四节点各双窗。
- 在空工作目录先写完并关闭 `layout.json`。标准输出的首行 `ready` 给出本地对象、词表大小和 logits 的 DDR 起始偏移，随后是 REPORT、RESET、分块 W 命令和 `seeded`。命令行沿用 `command`、`expected`、`label`。引擎不创建 `replay.jsonl`。
- 输入每行以 LF 结束，首位必须 `prefill ID`。进入 `decode ID` 后禁止返回 prefill。每位置写出真实事务及所有 R 检查点后才发送 `position`，其中计数从会话开始累计。各阶段标记立即刷新。`stop` 可在任一已完成边界退出，包括零位置，返回 `done`。非法参数、越界、截断行及未收到 stop 的 EOF 均以非零码退出，诊断仅写入标准错误。
- 上例只验证接口，两位置产生 1,474 条命令、1,384 个工作批次，写入初值 23,936 B，读回检查点 3,584 B。[交互测试](../../tests/simulator/feedback_check.py) 在两种 Tiny、三种精度、两种调度的 12 组组合中逐位置逐字节对照固定导出，另验证非法输入和 16/17 位置边界。Release 的新旧两项 CTest 均通过。另外对照重构前可执行文件，Tiny 的两种模型、三种精度、五种旧调度和三种归一化策略共 90 组，两位置固定输入下控制台输出、布局和重放文件全部逐字节一致。本轮仅验证生成侧，未运行实模推理或实板。

## P5 补充实验，保持原生 Transformers 与 v0.1 顺序不变

原生 eager 与现有 v0.1 在固定七个位置仍有 **20 / 1,029,504** 项超差。独立的[归约对照](../../tools/reference/smollm2_reductions.py)只在实验用 CPU 候选中替换 211 个逐位置线性投影的求和顺序。官方图、权重、输入、原有算子和阈值均未变。每条语料独立建 KV，完整比较所有层 q、q_rope、k、v、heads、h、x 和 logits。这里的顺序沿用数值定位报告，K 与 V 各自连续。

Linux x86-64 离线复现使用已有的 [framework-requirements.txt](../../tools/reference/framework-requirements.txt) 环境、锁定 F32 映像和固件线已核验的 Unicorn 2.1.4 wheel。输出路径应尚未创建。

```sh
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
base=/home/ryan/SiANT_Sim
output=runs/f32-reductions-0aaad35-01
"$base/build/model-oracle/bin/python" -B tools/reference/smollm2_reductions.py \
    --source "$base/out/models/sources/smollm2-135m-93efa2f097d5" \
    --model "$base/out/models/93efa2f097d5/f32/manifest.json" --output "$output" --holdout
python3 -B tests/simulator/f32_rows.py --wheel "$base"/out/unicorn/unicorn-2.1.4*.whl \
    --report "$output" --output "$output/arm.json"
```

逐坐标固定原门槛 `1e-4 + 1e-3 × abs(原顺序值)`，绝对误差取候选与未修改 eager 之差。冻结三种候选后，另取原短语料剩余 7 句和 channel-balance 的 24 句 holdout，不以留出集调参。下表每格是超差元素数，最右列另以独立全前缀 FP64 为参考。C 有序对照和独立有序 CPU 全 390 位置逐位一致，四种方法逐位置首选词均与原生一致。

| 语料 | 位置 | 元素 | 有序 v0.1 | 16 路 F32 | Neumaier F32 | 双精度点积 | eager 对 FP64 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 固定 | 7 | 1,029,504 | 20 | 0 | 0 | 0 | 0 |
| 额外 | 75 | 11,030,400 | 472 | 133 | 37 | 72 | 61 |
| 留出 | 308 | 45,298,176 | 489 | 9 | 11 | 7 | 7 |

- [C11 内核](../../tools/reference/f32_reductions.c)以完整连续行计算。16 路按列号模 16 分组，最后 8、4、2、1 折半归约。Neumaier 以 F32 乘积、部分和与补偿量求值。双精度点积仅在线性层把两个操作数转为 F64 后相乘求和，最终舍入至 F32。三者均不符合 v0.1 固定升序的点积定义，未进入生产调度、命令接口、成本表或板端程序。
- 留出集三候选分别保留原超差 7、9、6 项，另新增 2、2、1 项，各含一个 logits。每种候选都存在回退。报告同时列出以候选自身作参考的 `native_to_candidate`、反向 `candidate_to_native` 与独立 FP64 对照。额外语料的 16 路按候选本身作参考是 134 项。固定七位置的原生与有序检查点摘要须分别与已归档的 `ad690a51…` 和 `f4026273…` 一致，原验收的 `numeric_valid` 保持 false。
- `report.json` 的 SHA-256 为 `e73754613fb1d38a891d01215e5d7ac7edaf4d730115a04177bc48c5bf00b4f2`，包含各组统计、逐项超差坐标和数值。完整复核用时 529 秒，进程峰值 1,747,624 KiB，均为宿主开销。该报告绑定 `rows.json` 的 16 个固定提示投影行。每种方法在位置 0 取第 0 层 Q 和第 12 层 down 输出行 116，在位置 6 取第 29 层 down 和词表末行。
- [指令级测试](../../tests/simulator/f32_rows.py)在 68 个合成用例与 16 个真实行中比较独立 Python 舍入、Linux C 和模拟 Cortex-M7，61 个有效结果逐位相同，23 个拒绝分支保持目的字未写。Arm GCC 10.3.1、`-O2 -ffp-contract=off` 下，16 路的独立行栈帧 72 B，包括 64 B 局部数据和保存 r4、lr 的 8 B，最深栈写入也为 72 B。另三种单行函数无栈写入。数据只覆盖单行子程序，不含调用方、中断栈、批处理、ACC、跨 K 分段、板级周期或实测吞吐。Linux GCC 的 `p5.f32_rows` 无需模型，配置已有 `SIANT_FW_UNICORN_WHEEL` 可再运行 `p5.f32_rows_m7`。

## P6 补充验证，本地 SRAM 有效区检查

[有效区检查](../../src/hardware/memory.cpp)先定位第一个无效字节，再判断同批先前写入是否覆盖该字节。命中时只越过对应的子区间。实际写入仍更新载荷，只有整段有效性本来就符合目标时才跳过有效位的重复计数与填充。保留首个错误地址、对象边界、DMA 行锁、回滚和虚拟时间。

- [独立标量差分](../../tests/simulator/memory.cpp)按每个字节判定可读性。Timing 和数值实例各执行 4,096 轮固定种子测试，覆盖重置、重叠、相邻、逆序、部分覆盖、区间空洞、尾字节、零长度、超长先前写区、失效与重复写入。已有 session、paired_schedule、norm_placement 和 DMA 组另覆盖未确认提交、故障回滚及重建。
- 以 `fb9c408` 的 Release 为对照，在 Ubuntu 上固定 CPU 9。四节点 paired、resident、每节点双窗，逐次向会话输入 504、3575、282。隔离调用三次 `Session::submit` 的进程 CPU 时间总和按原版、优化版、优化版、原版的顺序测量。F32 依次为 3.046、1.200、1.227、3.041 秒，W8A8 为 1.127、0.633、0.608、1.033 秒，W4A8 为 1.174、0.662、0.643、1.191 秒。这里使用 Timing 和事件记录，独立核对每个位置的批次数、事件数、有效字节累计、DDR 字节和结束时刻。数字反映宿主在当时负载下的开销，不计入模拟设备的吞吐。
- 另以 `p6-smollm2-paired.json` 固定 `prompt_ids=[504]`、`max_new_tokens=1`、`norm_policy="resident"` 和 `ledger="digest"`，选用原始 F32、W8A8、W4A8 对应映像。每种精度的旧新 Full、Functional、Timing 共 18 次。Timing 重放对应 Full 返回的 ID。新旧结果去除墙钟时间后相等，计划与数值文件逐字节相等。三模式的批次摘要和虚拟时刻一致，F32 为 4,171,147,424 ns，W8A8 为 1,505,306,554 ns，W4A8 为 1,357,277,644 ns。整条 CLI 还包含模型校验、解析与归档，单次 F32 Timing 进程 CPU 时间从 2.97 到 3.25 秒，不能将隔离加速比外推到整条 CLI。
- Release 和启用 ASan、UBSan、`_GLIBCXX_ASSERTIONS` 的调试构建各 35 项通过，覆盖 P1–P7 中本轮涉及的内存、时序、会话和配置检查，未据此宣称全量硬件或完整模型验收。

## P5 补充审计，确认线性层逐项舍入和数学库边界

[独立审计程序](../../tools/reference/smollm2_scalar_audit.py)保留固定七位置输入、原生 eager、原顺序 CPU、历史摘要和误差门槛。仅审计程序额外使用本地 GCC、MPFR 和 GMP 开发文件，不进入仿真或设备构建。下例的完整运行使用已安装的模型参考环境，输出文件须尚未创建。

```sh
python3 -B tools/reference/smollm2_scalar_audit.py --self-check
base=/home/ryan/SiANT_Sim
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
"$base/build/model-oracle/bin/python" -B tools/reference/smollm2_scalar_audit.py \
    --source "$base/out/models/sources/smollm2-135m-93efa2f097d5" \
    --model "$base/out/models/93efa2f097d5/f32/manifest.json" --output new-scalar-summary.json
```

- [整数复算](../../tools/reference/f32_integer.c)将有限 binary32 解为符号、整数有效数和二的幂，乘积与每一次加法分别按最近偶数舍入，独立从正零起按列累加。读取的是真实投影输入和权重，复算值只用于比较。1,477 次投影的 941,359,104 次乘法及同样数量的加法，产生 1,432,704 个行末值，全部与原顺序 CPU 逐位相同。没有零积、零中间和、次正规积或次正规中间和。未逐项存储中间乘积和部分和。
- [MPFR 边界检查](../../tools/reference/f32_bounds.c)用 320 位精确结果复核 55,000 项标量运算。50,216 项有限，4,784 项非有限或溢出被拒。另有七个行测试，含零符号、次正规舍入、乘加分开舍入和非有限输入。无模型自检亦涵盖 512 个位置的全部 32,768 个旋转表值。
- 数学函数用 160 位 MPFR 分别向下、向上舍入。仅当两个界限舍入至同一 binary32 编码时接受，三角函数另按角度区间宽度扩展上下界。RoPE 表全部符合，七位置的 427 次平方根亦符合。在 glibc 2.35 上，SiLU 的 322,560 次和在线注意力的 11,340 次指数计算分别有 202 次与 5 次偏离正确舍入值，相差一个相邻浮点数。
- 仅在隔离副本中把指数换为已证实舍入值，仍按列依次计算。位置 0 的 147,072 个检查点编码保持相同，包含原有 19 项超差。全序列原有 20 项均保留，另在位置 6、第 28 层 `x[62]` 增加 1 项。无观察钩子的新建 eager 实例与原始捕获的全部 344,064 个 logits 和前 29 层 116,928 个残差编码一致。检查未发现能解决严格超差的线性层实现或标量数学库修复。
- 本次 `runs/f32-scalar-bounds-68baf54-02/summary.json` 的 SHA-256 为 `0bb7cf5fef5fe18c7faccaf714c1b937bc72630cd3c76404f7688d0550ba3845`。七位置首选词仍一致，原始 `numeric_valid=false`。这一结论限于本次固定输入，不保证其他输入的首选词一致或任何实板行为。

## P5 补充审计，投影的正零起点

[v0.1 算子规则](../OPERATORS.md)第 1、2 节规定沿 K 递增、分开舍入和 ACC 初值。C++ 与 C 内核在关闭 ACC 时从正零开始，开启时保留有效目的字的符号。[指令回归](../../tests/simulator/gemm.cpp)用 DOT、GEMV 和 GEMM 验证两种初值、最小次正规数、乘积下溢和精确抵消。Release 与 ASan、UBSan 调试构建的 `p2.dot`、`p4.gemm`、`p4.norm`、`p4.attention` 均为 4/4 通过。

[独立诊断](../../tools/reference/smollm2_zero.py)只读检查原参考代码、模型和四组既有结果。其完整运行锁定 Python 参考、权重映像、四份 `validation.json` 和配对的 `reference-check.json` 的 SHA-256。命令使用原 NumPy 1.26.4 环境。

```sh
base=/home/ryan/SiANT_Sim
py="$base/build/model-oracle/bin/python"
"$py" -B tools/reference/smollm2_zero.py --self-check
"$py" -B tools/reference/smollm2_zero.py --runs "$base/runs" \
    --model "$base/out/models/93efa2f097d5/f32/manifest.json" --output new-zero-summary.json
```

- NumPy 的 `add.accumulate` 从第一个乘积起算。在有限、分开舍入的 binary32 行中，只有所有乘积都舍入为负零时，才会与显式正零初值的结果符号不同。一旦遇到非零项或正零，两路后续累加就一致。长度 1 至 4 的 4,680 个合成输入中，恰好这 4 行不同。RMSNorm 的平方是非负数，QK 分数的零符号不改变稳定 Softmax 的指数，量化线性层走整数点积。
- 四组为 `d4273f8` 的强制前缀、短贪心、512 位置 Full 和 `53155b3` 的 512 位置贪心 Full。旧报告共记录 1,039 个位置、152,807,808 个坐标与有序参考逐位一致。本次校核原文件完整性和每个向量前四项给出的幅值下界，未重跑全部坐标。修改副本中任一份数值文件或参考报告均被拒绝。两个归档提交和本次参考源文件的 SHA-256 均为 `e6f61459d6810e1dc14c7f661f90659e0e21ee8074942874662174bb14ea79e9`。
- 全部 134,479,872 个矩阵元素的绝对值介于 9.8953×10⁻¹⁰ 和 9.3125 之间。只要一个输入的绝对值至少为 2⁻⁶⁴，每行就有一个乘积的绝对值至少为 2⁻¹²⁴。反之若所有输入都小于 2⁻⁶⁴，所有乘积至多为 2⁻⁵⁶，最多 1,536 项按最近偶数逐项相加，即使计入每步的相对舍入上界 2⁻²⁴ 和次正规绝对舍入上界 2⁻¹⁵⁰，行末绝对值也小于 2⁻⁴⁴。
- 所查每位置各层的 `q`、`heads`、`x−h` 及最终 logits 都至少有一项的绝对值大于 2⁻³²。由此分别约束 Q/K/V 的共享输入、O 输入以及词表投影输入。由于 h 自身可表示，舍入后的残差增量绝对值至多为 down 输出绝对值的两倍，故 down 的输入也不可能全小。若 gate 与 up 的共享输入全小，两者输出都小于 2⁻⁴⁴，SiLU 门控乘积将小于 2⁻⁶⁴，与 down 的下界矛盾。由此排除这四份档案的任一线性行全为负零，不外推至其他数据。
- 本次 `runs/f32-zero-86ba434-02/summary.json` 的 SHA-256 为 `77ccc74ed6d365460d8a6281f03c2f56907f0319e07cbcca8aa0c5fbc6800f78`。原生产内核与参考保持原样。[验收规则](../OPERATORS.md)第 8.2 节要求定位后评审，禁止自动放宽门槛。此次未发现保留 v0.1 顺序、原生 eager 与既定门槛时可消除固定样本 20 处超差的软件缺陷。继续分别记录设备对有序实现的一致性和[外部框架对照](models.md)的 `numeric_valid=false`。

## P6/P7 按固件指令计划复算 512 个位置的耗时

[计时驱动](../../tests/simulator/stream_timing.cpp)和[校核工具](../../tools/experiments/stream_timing.py)针对四节点 SmolLM2。历史长上下文 Full/Timing 同时使用 `pipeline` 和 `resident`。这里把归一化改为固件使用的 `stream`，每个位置重新读取 61 个 576 维 F32 增益向量，共 140,544 B。每个节点有两个 64 KiB 窗口，权重按 128 行分块，KV 按 128 个位置分块。单个 MCU 请求最多含 16 条指令。比较 `pipeline` 与 `paired` 时，映像、轨迹和硬件参数不变。

- 采用 `dc076eb/long` 已发布的宿主 C 反馈报告。每个精度固定各自 512 个实际输入 ID。前五项为 `504 3575 282 4649 314`，其后是该精度的前 507 个选词。第 508 个选词没有反馈。Timing 沿用 `infer`、`Session`、真实队列和虚拟时钟，不计算 logits 值或自行选词。
- 从模型已装载、端点已完成 REPORT 与 RESET 的状态开始计时，每位置包含共享 DDR 上 196,608 B 的完整 logits 读回。结束时全部请求已应答。每个读回耗时 614,700 ns。合成主控派发和采样均为 0 ns，不含分词、权重初装和调试检查点读出。TTFT 是位置 4 读回结束的时刻。稳态吞吐为 507 除以其后到位置 511 读回结束的秒数，首组区间为位置 5–127，其余每组 128 个间隔。
- [lab-4](../../configs/hardware/lab-4.json) 采用 520 MHz、3 Mbaud、共享 DDR 320 MB/s、控制口 100 MB/s 和合成算子成本。64 MB/s 沿用基准数据口假设。52 MB/s 仅按 Linux 两路归档的 65 MHz、八线 SDR 纯数据相位上界乘 80%，其余开销不变。两者都没有板测校准。
- 帧按逻辑批次顺序拼接，含帧头和 CRC，去掉外部握手、JSON 行和换行。分别核请求与应答。每 16 个位置核对一次请求 SHA-256、字节、DMA 事务、4 KiB 分段及各 MCU 请求字节。以冻结的连续计划为准，整段再核一次请求摘要和主机流量。裸帧只经管道传递。计时器按因果依赖和端口竞争并发执行，虚拟开始时刻可以与批次号次序不同。此处的摘要不表示 Linux 串行固件重放具有相同的并发时序。
- 每节点的 `request_bytes`、`reply_bytes` 只统计 MCU 串口，全局字段另包含 Fabric 控制帧。每个 CPU、UART、DMA、控制口和 DDR 分开统计 busy 与 idle，互斥资源各自以区间总时长作分母。跨资源可重叠，不能相加作为延迟。窗口占用为占用时长总和除以八倍区间时长。虚拟时钟保留跨位置的换向开销。

### Linux 复算

从仓库根构建，不需要连接设备。`p6.stream_timing` 使用 Tiny 的独立数值反馈驱动逐字节核对请求和应答，覆盖三精度、两调度、两档速率。测试还检查超范围、输入缺失、重复参数值、错位页、篡改摘要及计时分母。下列完整入口使用已归档的双版本计划摘要和受信任的 SHA-256。该摘要绑定冻结版与联合候选的输出、十二份旧主机报告的文件摘要。

```sh
cmake -S . -B build/stream -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build build/stream --target siant-stream-timing --parallel 1
ctest --test-dir build/stream -R '^p6\.stream_timing$' --no-tests=error --output-on-failure
base=/home/ryan/SiANT_Sim
plans=/home/ryan/SiANT_Sim-worktrees/sim/build/plan-compare-86ba434-01/summary.json
digest=2797ba59470d69fab3128b5a2cb789984bd0b5ec00b663ed1a4c4dac9d323cd6
taskset -c 21 nice -n 16 python3 -B tools/experiments/stream_timing.py \
    --engine build/stream/bin/siant-stream-timing \
    --images "$base/out/models/93efa2f097d5" --long "$base/runs/dc076eb/long" \
    --plans "$plans" --plans-sha256 "$digest" \
    --acceptance "$base/out/st/h723ze-suite-v3/acceptance.json" \
    --clocks "$base/runs/lab-h723-v3/verify-clocks.json" --output runs/new-stream
python3 -B tools/experiments/stream_timing.py --plans-sha256 "$digest" --check runs/new-stream
```

生成路径须新建。快速抽样可在生成命令追加 `--positions 16 --precisions w4a8 --rates 64000000`。精度子集按 w4a8、w8a8、f32 的顺序传递，速率按 64000000、52000000 顺序传递。复算模式用输出目录中绑定的源资料校核历史记录、逐页计数和汇总，无需模型。需要重新证明实际调用产生相同的原始帧时，须重新生成。也可配置 `SIANT_STREAM_TIMING_DIR` 和 `SIANT_STREAM_PLAN_SHA256` 启用 `p6.stream_timing_evidence`。

### 512 位置模拟结果

本次运行共 12 组、6,144 个位置。表中 TTFT 单位为秒，吞吐单位为 token/s，速率列以十进制 MB/s 表示。每个请求及其应答计一批，UART 字节数包含四节点的双向串口流量。同精度不同调度回放同一串 ID，各精度使用各自的生成轨迹。

| 精度 | 调度 | 64 TTFT | 64 吞吐 | 52 TTFT | 52 吞吐 | 批数 | UART 字节 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| F32 | pipeline | 22.147144 | 0.217769 | 24.614516 | 0.196091 | 13,126,656 | 939,569,152 |
| F32 | paired | 20.859113 | 0.231348 | 23.295144 | 0.207302 | 9,552,384 | 710,914,048 |
| W8A8 | pipeline | 9.274670 | 0.495655 | 9.929907 | 0.462373 | 7,625,216 | 519,409,664 |
| W8A8 | paired | 7.529910 | 0.603629 | 8.173281 | 0.555710 | 5,115,392 | 353,632,256 |
| W4A8 | pipeline | 8.555892 | 0.533682 | 8.833004 | 0.514568 | 7,625,216 | 554,799,104 |
| W4A8 | paired | 6.789766 | 0.662858 | 7.040007 | 0.635791 | 5,115,392 | 385,089,536 |

相同精度下，成对调度对流水调度的稳态增幅依 64 / 52 MB/s 排列，F32 为 6.24% / 5.72%，W8A8 为 21.78% / 20.19%，W4A8 为 24.20% / 23.56%。每档每位置的 MAC 数、KV 读写、归一化和 logits 主控读回字节不因切换调度改变。成对调度每位置减少 920,832 B 的 DMA 载入量，写回量相同。

| 精度 | 调度 | 最高 UART | 最高 DMA | 最高 CPU | 共享 DDR | 共享控制口 | 八窗平均 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| F32 | pipeline | 37.99% / 34.20% | 48.07% / 53.24% | 6.66% / 6.00% | 37.83% / 34.07% | 0.90% / 0.81% | 41.74% / 42.51% |
| F32 | paired | 29.94% / 26.83% | 50.97% / 56.18% | 7.08% / 6.34% | 40.12% / 35.95% | 0.89% / 0.80% | 67.60% / 68.20% |
| W8A8 | pipeline | 52.60% / 49.07% | 31.31% / 35.90% | 8.28% / 7.72% | 23.69% / 22.10% | 1.25% / 1.17% | 37.90% / 38.58% |
| W8A8 | paired | 43.06% / 39.64% | 37.87% / 42.86% | 10.02% / 9.22% | 28.66% / 26.38% | 1.25% / 1.15% | 58.68% / 59.10% |
| W4A8 | pipeline | 59.71% / 57.58% | 22.64% / 26.81% | 17.09% / 16.48% | 16.64% / 16.05% | 1.35% / 1.30% | 35.30% / 36.39% |
| W4A8 | paired | 50.69% / 48.62% | 27.83% / 32.80% | 21.16% / 20.30% | 20.47% / 19.63% | 1.37% / 1.32% | 56.97% / 58.09% |

每格仍按 64 / 52 MB/s 排列。UART、DMA、CPU 三列取四个端点各自全程忙时占比的最大值。共享资源按全程汇总，空闲占比为 100% 减忙时占比。最高占用不能单独证明瓶颈。例如 F32 成对调度在 52 MB/s 时，最忙的数据口仍有 43.82% 空闲。

| W4A8 | MB/s | 127 → 128 | 255 → 256 | 383 → 384 | 510 → 511 |
| --- | ---: | ---: | ---: | ---: | ---: |
| pipeline | 64 | 1765.88 → 1804.25 | 1853.79 → 1892.16 | 1941.70 → 1980.07 | 2029.22 → 2029.61 |
| pipeline | 52 | 1828.23 → 1866.65 | 1923.22 → 1961.65 | 2018.22 → 2056.65 | 2112.77 → 2113.22 |
| paired | 64 | 1418.59 → 1442.56 | 1498.16 → 1522.13 | 1574.75 → 1598.72 | 1650.83 → 1651.24 |
| paired | 52 | 1475.56 → 1499.59 | 1562.22 → 1586.25 | 1645.90 → 1669.92 | 1729.01 → 1729.48 |

上表为 W4A8 各位置的毫秒数。每个位置的 KV 写入量为 46,080 B，位置 i 的 KV 读取量为 (i + 1) × 46,080 B。位置 511 仍处于第四块。三种精度在零基位置 128、256、384 均新增一个 KV 块。对比前一个位置，流水调度每次新增 450 批，延迟增加 38.37330 / 38.42874 ms，成对调度新增 270 批，延迟增加 23.97321 / 24.02865 ms。

十二组计入 96,320,512 批、7,933,374,464 B 请求、5,008,666,624 B 应答。共复核 384 组请求，每组覆盖 16 个位置，与双版本冻结计划相符。两档速率之间，同一精度同一调度的各位置双向帧摘要完全一致。共有 3,796,992 次相邻批次的虚拟开始时刻与逻辑顺序相反。

结果保存在仿真工作树的 `runs/stream-timing-85d5024-01/summary.json`，SHA-256 为 `5fe923ebec4aa32894b99b179ce4711f36e5ba0a550d692003d292faff9135b6`。

旧档案 `122044e/extended` 的三种精度流水调度和 `bdca9d5/paired-sweep` 的 W8A8 成对调度，分别提供对应计时轨迹前八个位置的 Full 对照。对这四组 64 MB/s 样本逐一复核输入、时钟、流量和占用共 392 项，全部一致。另对已发布的 `steady4c` 连续 C 固件记录逐页比对，两档 W4A8 成对调度各 32 页的请求和应答摘要均一致。这里的直接固件对照只统计该样本。Timing 不提供新的数值精度或固件实测性能结论。

Release 的 `p6.stream_timing`、`p6.feedback_stream` 和 `p6.ospi_sensitivity` 通过。Debug 开启 ASan、UBSan 后通过 `p6.stream_timing` 及 16 位置证据检查。另在 16 位置样本副本注入 17 个错误，均被拒绝。12 组完整档案通过 `p6.stream_timing_evidence`。单核 Linux 正式生成耗时 2,395.07 秒，最大常驻内存 151,628 KiB，结果目录共 12,574,172 B。

### P6 四节点利用率的跨版本复算

使用 `runs/f5277be/timing` 的同一份冻结输入时，Python 3.10.12 可以复验原摘要。3.12.13 和 3.13.12 的浮点 `sum` 在四节点利用率均值上产生相同的 140 处差异，其中 CPU 54 处、UART 51 处、DMA 35 处。138 处相差 1 个浮点末位，2 处 DMA 均值相差 2 个末位，其他字段完全一致。

现在先用各节点整数忙时除以同一统计区间时长，再从正零开始按节点 0、1、2、3 依次做 binary64 加法，最后除以 4，保持原档案的舍入顺序。短测用 70 ns 区间和忙时 `[7,7,7,21]`、`[21,7,7,7]` 覆盖总量相同、顺序不同而均值相差 1 个末位的情形，并覆盖全闲、满载和 `[10,40,10,10]` 的两步偏差。

Linux Release 的 `p6.stream_timing`、`p6.stream_timing_evidence` 在以上三版解释器各通过 2/2。每版从 12 份结果重建的完整摘要含末尾换行，字节及 SHA-256 均与上文相同。临时副本只把 F32、paired、52 MB/s 全序列 CPU 均值向下改一个末位，三个版本的 `--check` 均返回 2 并报告 `changed summary`。未重跑模型，未变更原归档中的生成器摘要、计划或精确比对规则。

```bash
set -e
digest=2797ba59470d69fab3128b5a2cb789984bd0b5ec00b663ed1a4c4dac9d323cd6
for py in python3.10 python3.12 python3.13; do
    "$py" -B tools/experiments/stream_timing.py --plans-sha256 "$digest" --check runs/f5277be/timing
done
```

### P6 按端点核对 UART 线时

`stream_timing.py` 对每个位置的每个 MCU 检查成功、无重试的工作帧。命令链路参数取自已核对 SHA-256 的 `sources/lab-4.json`。两档 52 / 64 MB/s 描述数据通道，UART 另用该档的 3 Mbaud、每字节 10 位。这里没有把端点排队、处理、等待或应答后间隔加进 UART 线时。

每份应答为 52 字节，每份请求为 20 字节加 1 至该端点记录上限个 32 字节记录。先按应答字节数求完整帧数，再核对请求中是否有足量、完整的记录。按每帧分别上取整扣除应答线时后，核查请求总线时的整数纳秒取整范围，并从全短帧、全长帧两端约束可增减的记录费用。紧凑档案只能据此排除不可能的值，无法凭总字节数还原每帧长度。Tiny 用真实逐帧长度独立复算。小样本另枚举 0 至 3 帧的记录数组合，覆盖 2.4、3、6 Mbaud 和每字节 11 位的其他合法配置。

原工具 `ae274fe` 对冻结输出仍有精确摘要校验。缺口在于新生成或重新汇总时，逐位置检查未约束端点 UART 占用是否与流量相符。W4A8 paired 52 MB/s 位置 511 的端点 0 有 181,376 字节请求和 58,240 字节应答，原值 798,721,073 ns，检查区间为 798,720,747 至 798,721,493 ns。仅在内存中将该端点忙时归零，四节点 UART 均值从 37.75% 降到 26.20%。将 100 ms 忙时或 1 字节应答挪到另一端点甚至保留了总量。上述三项和向区间外越界 1 ns 的两项变异在旧版 `validate` 均误通过，新版均拒绝，原值和两端边界均通过。

单核 Linux Release 的 `p6.stream_timing` 和 `p6.stream_timing_evidence` 沿用 90 秒和 120 秒时限。Python 3.10、3.12、3.13 的小测与冻结复核均通过，12 组数据共 24,576 个端点位置，复算前后内容完全一致。原始 `summary.json` 的 SHA-256 仍为 `5fe923ebec4aa32894b99b179ce4711f36e5ba0a550d692003d292faff9135b6`。可按上节命令重复核对。无需真实模型的定向反例如下。

```bash
python3 -B tests/simulator/stream_timing.py unused unused \
    StreamTiming.test_uart_frame_rounding StreamTiming.test_uart_per_endpoint
```

## D5 长序列有序 F32 与原生框架对照

[诊断工具](../../tools/reference/smollm2_long.py)使用锁定的 SmolLM2-135M、Transformers 4.52.4 和 PyTorch 2.8.0+cpu。所有坐标从零起算。v0.1 内核、原始参考与判据保持不变。对每个有限 binary32 值，先转为 binary64，再比较原生值和有序值的绝对差是否超过 `0.0001 + 0.001 × abs(有序值)`。下列四组的 `numeric_valid` 均为 false。

- 原始强制输入为 `504 3575 282 4649 314 7042 30`，使用两个 PyTorch 算子线程，一次无缓存前向。按该条件重现七位置的原生和有序摘要。另以单线程跑同一输入，保留独立结果。
- 贪心轨迹使用 `53155b3/greedy/canonical-f32`。首五个 ID 同上，第 5、6 位置实际输入为 260、3575，和强制输入不同。两种长序列比较均按原 `93ac969/teacher.json` 使用单线程 eager。原生 `generate` 独立从提示出发，在读取仿真器生成的 ID 前完成选词。所有 508 个输出均与旧档案相同，前 507 个反馈为输入，末个不反馈。
- 无缓存路径将上述 512 个实际输入一次性送入因果前向。每位置比较 30 层各 3,264 项和 49,152 个 logits，共 147,072 项。缓存路径在 5 个提示位置后执行 507 次单位置前向。原生 `generate` 只输出 508 行 logits，因此前 4 个位置各比较 97,920 个隐层值。两条路径均核对原教师的 508 行 logits 摘要。没有以另一条路径补全缺失项。
- 原 `validation.json` 按行读取，每位置核对两个旧 `dc076eb/long` 宿主 C 归档的原始检查点、logits 和前两名分数码字。按三组 KV 头分别排列 K 和 V 的 512 位置总摘要为 `8a83ae1a75569148a1673a5834dfe99f9e79f868eecd881ef452026391de68a8`。原生比较自身的摘要则沿用七位置诊断顺序，每层 K 和 V 各自连续。批次号取 Full 归档中该层的 `producer_batch`，不推断单个坐标对应的物理时刻。

| 调用 | 超差 / 总项数 | 涉及位置 | q_rope | h | x | logits | 首选相同 / 可比较位置 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 原强制七位置，两线程 | 20 / 1,029,504 | 2 | 0 | 2 | 4 | 14 | 7 / 7 |
| 同一强制输入，单线程 | 23 / 1,029,504 | 2 | 0 | 4 | 5 | 14 | 7 / 7 |
| 512 位置，无缓存 | 255 / 75,300,864 | 50 | 1 | 99 | 139 | 16 | 512 / 512 |
| 512 位置，缓存生成 | 250 / 75,104,256 | 51 | 1 | 104 | 143 | 2 | 508 / 508 |

其余 q、k、v、heads 均无超差。无缓存中有 14 个 logits 超差发生于位置 0，在缓存生成中没有对应输出。仅取两条长序列共同覆盖的坐标，分别有 241 和 250 项超差，其中 174 项重合。两个原生路径与有序结果在 508 次生成的第一名和第二名 ID 均相同。三者的最小前两名分差都出现在位置 10，第一名为 198，第二名为 378。有序、无缓存、缓存分差依次为 0.0517616272、0.0517425537、0.0517482758。

- 四组首个超差均位于位置 0、第 12 层 `x[116]`，有序值 −0.045146964490413666，原生值 −0.04499465972185135。无缓存长序列最高误差倍数为 4.32406，位于位置 37、第 26 层 `x[164]`。缓存路径最高为 3.65480，位于位置 37、第 28 层 `h[199]`。全程最大绝对差 0.0400390625 位于位置 0、第 28 层 `x[507]`，小于该坐标允许的 3.21169961。
- 按 128 个位置分组，无缓存超差数依次为 158、30、33、34，缓存为 135、32、54、29。位置 127 均无超差，128 有 3 和 5 项，均在 h 或 x。位置 255、256、383、384、510、511 均无超差。超差最多的位置是 37，分别为 84 和 68 项。现有比较无法把差异归因于 KV 块切换。

### 两个容差带不相交的见证

给定有序值 u 和原生值 v，分别以两者为参考，允许半径为 `r(a) = 1/10000 + |a|/1000`。若 `|u−v| − r(u) − r(v) > 0`，则不存在一个实数能同时落入两段闭区间。下列间隙直接用 binary32 码字表示的有理数和十进制容差计算。此检查仅用于说明固定参考之间的差异，前述超差统计采用原单向门槛。

| 位置与坐标 | 有序值 | 原生值 | 间隙 |
| --- | ---: | ---: | ---: |
| 强制输入两线程，位置 0，第 29 层 `x[240]` | −0.025991439819335938 | −0.025736093521118164 | 75891 / 20971520000 |
| 512 无缓存，位置 37，第 28 层 `h[199]` | −0.12908697128295898 | −0.13006311655044556 | 43368699 / 83886080000 |
| 512 缓存，位置 37，第 28 层 `h[199]` | −0.12908697128295898 | −0.1299242377281189 | 31730349 / 83886080000 |

因此，在上述样本上，即使允许输出在有序值的容差带内浮动，也无法同时满足对应原生值的容差带。若保持 v0.1 有序值逐位不变，原单向判据也必然失败。这个结论不改变 v0.1 与独立有序实现和 C 端点的逐位一致性，也不代表实际硬件已通过验证。

### 独立核验及复现

[标准库检查](../../tests/simulator/native_long.py)按受信摘要验证原始文件，然后复核字段和区间计数、首差、极值、排名、真实输入历史与精确间隙。它不会重新加载权重或重算每个坐标。[数值测试](../../tests/simulator/native_long_numbers.py)默认只运行合成边界例，另可使用原生 Llama 模型直接截取上述三个坐标并独立解析归档，绕开主审计的张量组装和比较逻辑。

以下命令使用已安装的只读 Linux 资产。两个七位置控制的线程数分别由脚本指定，所有计算均限制在单核。完整诊断的成功退出表示审计完成，须从 `numeric_valid` 判断模型误差是否通过。

```sh
base=/home/ryan/SiANT_Sim
py="$base/build/model-oracle/bin/python"
src="$base/out/models/sources/smollm2-135m-93efa2f097d5"
mkdir -p runs
report=runs/native-512-new.json
digest=3ea52ccb0fc43b5c40b4d56837d64df7e9cede892c8136ed5e14da63debdcf85
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
taskset -c 21 nice -n 16 "$py" -B tools/reference/smollm2_long.py \
    --source "$src" --runs "$base/runs" --output "$report"
taskset -c 21 nice -n 16 python3 -B tests/simulator/native_long.py --report "$report" --sha256 "$digest" --negative
taskset -c 21 nice -n 16 "$py" -B tests/simulator/native_long_numbers.py
taskset -c 21 nice -n 16 "$py" -B tests/simulator/native_long_numbers.py \
    --source "$src" --runs "$base/runs"
```

仿真工作树中 `runs/d5-native-512-0671e93-01.json` 的 SHA-256 即上方 digest。两次新进程完整诊断得到逐字节相同的 1,158,477 B 报告，耗时 147.01 和 143.38 秒，最大常驻内存分别为 1,587,536 和 1,588,328 KiB。18 个损坏副本均被拒绝。另验证阈值相邻的 binary32、符号零、平局选较小 ID、缺失 logits、非有限值及 KV 头次序。直接截取原始模型见证耗时 78.57 秒，最大常驻内存 1,201,608 KiB。该路径复现两个长序列教师 logits 摘要以及三个精确间隙。

## P6/P7 首次板测前的单因素敏感度

本次使用此前已验证的 [512 位置计时档案](#p6p7-按固件指令计划复算-512-个位置的耗时)中的四节点 W4A8、`paired`、`stream`、52 MB/s。重新执行基线和五项变化。先前的 8 位置设计扫描和 OSPI 52 / 64 MB/s 对照无法给出这些条件下的长历史分段排序。

[独立计时驱动](../../tests/simulator/board_sensitivity.cpp)通过原有 `infer` 运行 Timing 会话，使用相同硬件资源、映像、布局、逻辑批次及真实端点时序模型。每次只把一项标称服务时间增加 25%。对于固定字节数的传输，等价于将对应速率乘 0.8，逐帧或逐事务向上取整。以下均为合成试验点，没有更改硬件档。

| 服务项 | 基准 | 对照 | 范围 |
| --- | ---: | ---: | --- |
| 命令口串行时间 | 3 Mbaud | 2.4 Mbaud | 四个 MCU 各自双向 UART，10 bit/B，Fabric 控制口不变 |
| 数据口有效载荷时间 | 52 MB/s | 41.6 MB/s | 每节点共享读写的数据口，固定与换向项不变 |
| DMA 固定项 | 2,000 ns | 2,500 ns | 每次已提交的数据传输，不按 4 KiB 片段重复收取 |
| DDR 有效载荷时间 | 320 MB/s | 256 MB/s | 一个共享服务端，含每位置 196,608 B 主控读取 |
| I8 GEMV 算术项 | 2 周期/MAC | 2.5 周期/MAC | 只改 `op=33, fmt=2` 的算术倍率，保留取大规则、52 周期派发和其他算子 |

主控派发基准为 0，不能按相同比例扰动。解包、等待和串口帧间空隙未做独立扫描。DDR 改速时，完整 logits 读回从 614,700 ns 增至 768,300 ns。每位置执行 2,368 条 I8 GEMV，共 134,479,872 个 GEMV MAC。

### 影响次序

相比基线，首词、稳态平均值、各段均值和每个单独位置的延迟增量次序均相同。依次是命令口串行时间、数据口有效载荷时间、DDR 有效载荷时间、I8 GEMV 算术项和 DMA 固定项。TTFT 仍以位置 4 的主控读回结束为准，稳态平均延迟以位置 5–511 的 507 个间隔计算。下表的百分比均指延迟变化。

| 增加 25% 的服务项 | TTFT 秒 | TTFT 增幅 | 稳态 token/s | 稳态平均 ms | 稳态平均延迟增幅 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 基线 | 7.040007 | — | 0.635791 | 1572.8443 | — |
| 命令口串行时间 | 7.950716 | 12.9362% | 0.566967 | 1763.7719 | 12.1390% |
| 数据口有效载荷时间 | 7.540942 | 7.1156% | 0.591039 | 1691.9360 | 7.5717% |
| DDR 有效载荷时间 | 7.201369 | 2.2921% | 0.620325 | 1612.0590 | 2.4932% |
| I8 GEMV 算术项 | 7.174926 | 1.9165% | 0.625067 | 1599.8282 | 1.7156% |
| DMA 固定项 | 7.043722 | 0.0528% | 0.635472 | 1573.6326 | 0.0501% |

下表第一行给出各段基线每位置的平均毫秒数，其余各行给出增加的毫秒数。第一段排除了提示的 5 个位置。

| 服务项 | 5–127 | 128–255 | 256–383 | 384–511 |
| --- | ---: | ---: | ---: | ---: |
| 基线 | 1442.50433 | 1529.43820 | 1615.33450 | 1699.00867 |
| 命令口串行时间 | +182.14197 | +187.94141 | +193.74101 | +199.54290 |
| 数据口有效载荷时间 | +104.91330 | +114.18085 | +123.63322 | +133.08570 |
| DDR 有效载荷时间 | +34.63552 | +37.99627 | +40.87156 | +43.17648 |
| I8 GEMV 算术项 | +26.98393 | +26.98393 | +26.98393 | +26.98393 |
| DMA 固定项 | +0.74300 | +0.77283 | +0.80287 | +0.83300 |

- 六组各 5,115,392 批。对每个位置、每 16 个位置和整个轨迹分别核对逻辑计划的请求、应答原帧摘要，全部符合冻结基线。实际输入 ID、阶段、批数、MAC、传输字节与提交数也一致。两档 52 / 41.6 MB/s 数据口的每个位置仍传输同一批数据，但共享 DDR 每位置少两次换向。以位置 0 为例，5,386 次授权含主控读回，按授权时间排列后，有 62 个条目的次序变化。靠近词表输出时，一组逻辑批次从 9381 读、8980 写、9583 读、9182 写，变为 9381 读、9583 读、8980 写、9182 写。该位置 DDR 换向数从 964 变为 962，忙时减少 200 ns。数据口变慢引起的排队变化和请求内容变化是两件事。
- 三次跨越零基位置 128、256、384 时，相对前一位置的增量在基线都是 24.02865 ms。命令口变慢时为 29.82864 ms，数据口变慢时为 24.10245 ms。
- 首板优先记录 UART 实际串行时间。另记请求结束至应答发出和下一批开始前的间隙，避免把处理与排队时间当成波特率变化。其次以多种长度测数据口，分别评估固定项、每字节成本和换向。共享 DDR 需要相应交换服务才能校准。I8 GEMV 应在相同缓冲和访存条件下核周期，其他算子需另测。此处只是固定计划的单向敏感度，未测得任何实物速率，也不能依据此排序推断参数本身的误差范围或多项同时变化的效果。

### 重现和检查

[实验程序](../../tools/experiments/board_sensitivity.py)在开始时用锁定的摘要校核旧 12 组归档、计划和映像，只向新的输出目录写入轻量记录。[独立测试](../../tests/simulator/calibration.py)从每一位置的实际起止时刻再计算 TTFT、稳态、成段增幅和排序，覆盖负增量、并列、向上取整和输入拒绝。默认执行合成测试，传入 `--engine` 可测试非法参数和 ID，传入 `--check` 及受信摘要可检查归档和故障副本。

```sh
base=/home/ryan/SiANT_Sim
old=/home/ryan/SiANT_Sim-worktrees/sim/runs/stream-timing-85d5024-01
build=build/board-sensitivity
out=runs/board-sensitivity-new
cmake -S . -B "$build" -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build "$build" --target siant_core --parallel 1
c++ -std=c++20 -O3 -DNDEBUG -ffp-contract=off -Wall -Wextra -Wpedantic -Wconversion -Werror \
    -Iinclude tests/simulator/board_sensitivity.cpp "$build/libsiant_core.a" -o "$build/board-sensitivity"
python3 -B tests/simulator/calibration.py --engine "$build/board-sensitivity"
taskset -c 21 nice -n 16 python3 -B tools/experiments/board_sensitivity.py \
    --baseline "$old" --image "$base/out/models/93efa2f097d5/w4a8/manifest.json" \
    --engine "$build/board-sensitivity" --output "$out"
```

另建目录并在生成命令追加 `--positions 16` 可快速验证六组前 16 个位置。复核已有报告须使用受信任的摘要。下例以仿真线本次完整报告为准，不需要权重或原始 12 组目录。

```sh
out=/home/ryan/SiANT_Sim-worktrees/sim/runs/board-sensitivity-3b1f5ae-01
digest=5581564098a66a6cf7c38c91d1df470724ef6ced7eefebbfbe87483255e0c613
python3 -B tools/experiments/board_sensitivity.py --check "$out" --sha256 "$digest"
python3 -B tests/simulator/calibration.py --check "$out" --sha256 "$digest"
```

完整结果目录 3,248,472 B，包含 `experiment.json`、冻结的基准点和输入报告、每种设置的逐位置服务及双向帧摘要和 `summary.json`。完整生成耗时 849.78 秒，最大常驻内存 53,140 KiB。重新从源码构建的核心库和驱动均逐字节相同，六组前 16 位置全部输出也相同。独立测试复核 3,072 个位置，并拒绝 13 种非法驱动输入和 17 种末位置、配置或报文损坏。复算报告可验证已存数字与摘要，重新生成才能重新观察每个请求和应答字节。

## P6 W4A8 逐层载入试验（测试专用，四节点、512 位置）

[帧变换](../../tests/simulator/packed_plan.cpp)只接受 SmolLM2-135M 的 W4A8、`paired`、`stream`、四节点各两扇 64 KiB 窗、128 行与 128 位置分块。基准来自已核验的 `stream-timing-85d5024-01` 中两份同输入 Timing 和 `sources/canonical-w4a8-paired.json` 的连续有序读回。UART 仍按 3 Mbaud，DDR 仍按 320 MB/s，52 和 64 MB/s 分别为两个独立的数据口假设。均属软件实验，不能视为实板参数、吞吐或默认调度。

- 测试目标把 `src/runtime/session.cpp` 编译为名称独立的 `PackedSession`，仅在这个对象内把原本的 `plan_step` 调用指向 `packed_plan_step`。它先调用原规划器，逐记录验证原投影及依赖，变换后重新计算窗口代次和完成边。所有压缩行从实际已载入的本地跨度反查 DDR 源地址，比较两条计划的完整算术记录和次序。旧版规划器、生产入口、帧格式、核心算术和成本均未修改。
- 保留原始微块。Q 和 O 的 113+31 行共同载入。gate 和 up 的七个微块按 2+2+2+1 载入，down 的四个微块为 1+1+2。先导实验中，down 直接合为 2+2 会让 52 档该阶段每位置慢 1.22034 ms。W、W_next 交替使用，各 65,088 B。最大一次压缩载入 65,088 B，尾块严格按剩余行读取。每次 UNPACK4 以后先完成对应的 GEMV 和 DEQUANTIZE，再复用 DTCM 的 65,088 B 解包区。
- 首批与 QUANTIZE 同帧的 W 改用同步 LOAD。其余异步传输仍在本帧 WAIT，最长 16 条。I8 词表输出只改变初始同步方式，不合并载入。每位置每节点少 120 帧、481 条 MCU 记录及 180 次权重 DMA，因而少 24,032 B 双向 UART。在 3 Mbaud、每字节 10 位下，每节点少约 80.107 ms 原始串行服务。四个端口并行，且长载入削弱了计算与传输的重叠，不能直接把这些时间相加或当作端到端收益。
- [原生驱动](../../tests/simulator/packed_run.cpp)只接收数据口速率、位置数与已验证的映像。每档独立从输入 `[504,3575,282,4649,314]` 开始，以实际输出贪心反馈，共生成 508 个 ID，末次预测不回填。数值和时间均由 Full 实际执行。按原逻辑批次顺序流式验证包含 CRC 的请求和应答，不含 REPORT 和 RESET 的 16 帧。外部校验器重建每条成功应答，逐位置核对 147,072 个 binary32、有符号零、logits、输入和 top1。每步检查 180 次当前 KV 行写回，结束后按同一顺序完整复读所有 K/V 行，防止后续误覆盖。所有检查点和 KV 复读都是已提交 DDR 的测试观察，不计入模拟时钟。时间包含正常主控读取 logits。

| 数据口假设 | 原 TTFT 秒 | 候选 TTFT 秒 | 原稳态 token/s | 候选稳态 token/s | 稳态平均延迟降幅 | 每个位置节省 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 52 MB/s | 7.040007 | 6.877354 | 0.635791 | 0.649218 | 2.06826% | 32.530530 |
| 64 MB/s | 6.789766 | 6.575025 | 0.662858 | 0.682282 | 2.84686% | 42.948240 |

TTFT 截至第 5 个提示 ID 的主控读取，稳态包含零基位置 5–511 的 507 个间隔。两档均无回退位置。四段 5–127、128–255、256–383、384–511 内的平均延迟降幅依次为 52 档 2.25514%、2.12696%、2.01386%、1.91468%，64 档 3.09222%、2.92385%、2.77497%、2.64413%。三次跨块增加的时间在各档内保持原样，分别为 24.028650 和 23.973210 ms。越靠近上下文末端，注意力成本越高，固定节省的占比越小。

每档工作批 5,115,392 → 4,500,992，MCU 工作帧 1,634,304 → 1,388,544，双向命令数据 385,089,536 → 335,872,000 B，DMA 提交 2,895,360 → 2,526,720。两者的 DMA 分段仍为 13,566,464，载入均为 49,486,137,344 B，写回均为 751,828,992 B，乘加均为 73,392,390,144。AXI 和 DTCM 的每节点分配峰值分别维持 222,080 和 67,456 B。候选每档的 75,300,864 个 F32 读回与原 C 记录逐位置同位，也与旧 `53155b3` 的 pipeline、常驻归一化 Full 提取值一致，包含 4 个负零。此处有序数值核查不改变 D5 的原生框架判据。

### 为何命令减少约 12.8%，总延迟只减少约 2%–3%

[临界链驱动](../../tests/simulator/packed_path.cpp)对五组前 16 个位置单独执行 Timing，逐位置核对时钟和双向工作帧摘要。从最后完成的批次回溯就绪时刻最晚的前驱，同一时刻优先批号小者。排队时间计在被阻塞的批次，不能再把阻塞它的其他节点服务相加。所有列均为每位置毫秒，正数表示比原计划更慢。

| 临界链项目 | 52 档改合并 | 64 档改合并 | 52 档仅将原计划 3 Mbaud 改为 2.4 Mbaud |
| --- | ---: | ---: | ---: |
| UART 串行 | −80.106887 | −80.106887 | +182.279584 |
| 控制服务 | −0.547200 | −0.547200 | 0 |
| DDR 服务 | −0.036000 | −0.036000 | 0 |
| DDR 排队 | +9.237000 | +9.237000 | −0.137612 |
| 非算术指令派发 | −0.048100 | −0.048100 | 0 |
| 同步 W | +105.506063 | +85.769000 | 0 |
| WAIT 额外阻塞 | −66.535406 | −57.216053 | 0 |
| 端到端变化 | −32.530530 | −42.948240 | +182.141972 |

算术、控制排队、其他同步 DMA 和主控读取的差额均为零。同步 W 与 WAIT 的变化可换一个角度核算。52 档 DMA 忙时减少 0.360180 ms，算术重叠和派发重叠分别减少 39.318737 和 0.012100 ms，净增加 38.970657 ms。64 档相应数值为 0.360000、28.903847 和 0.009100 ms，净增加 28.552947 ms。这是同一段时间的第二种分解，不能在表中重复计入。52 档仅 gate/up 就失去 19.290780 ms 的算术重叠，且多排队 4.233 ms，实际仅快 6.565950 ms。

[交叉核查](../../tests/simulator/packed_path.py)再遍历两档 512 个位置的原有计数。每个位置的总时间差都与上述临界链差额相同，四节点合计的 UART、DMA、计算、重叠、WAIT 和共享控制、DDR 服务差值也分别等于对应的单链差值乘四。后 496 个位置没有保留逐事件链，不能因此断言其每个仲裁顺序都相同。

**使用边界。** 52 档原计划的命令速率由 3 降至 2.4 Mbaud，TTFT 变为 7.950716 s，稳态从 0.635791 降至 0.566967 token/s。这组只改串行速率。合并同时改变 DMA 时长、重叠和 DDR 争用，不能按字节降幅线性估计收益。试验未测合并版 2.4 Mbaud。相对于同档原调度，若候选在关键路径引入的额外净开销达到每位置 32.530530 或 42.948240 ms，本实验的时间优势就会被抵消。该数值是本配置内的差值推导，不能当成板级阈值。

继续保持试验隔离。首板应分别测完整 16 条请求的收发与停等、32,256/41,472/46,080/65,088 B 载入的分段时间、单/双微块计算与 DMA 同时运行时的 WAIT 和 CPU 变化，以及缓存维护和总线争用。若有实现共享存储的服务端，还需测四节点一起预取时的响应排队。未取得这些证据前，保留原默认策略。

### Linux 复算

下列命令使用新建目录，运行 Python 3.10+ 标准库、CMake 与 C++20，权重无需联网。先执行小型合成测试，再生成两档 Full。追加 `--positions 16` 可做短测。输出目录已存在时程序拒绝覆盖。

```sh
old=/home/ryan/SiANT_Sim-worktrees/sim/runs/stream-timing-85d5024-01
image=/home/ryan/SiANT_Sim/out/models/93efa2f097d5/w4a8/manifest.json
build=build/packed-new
out=runs/packed-new
cmake -S . -B "$build" -G 'Unix Makefiles' -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$build" --target siant-packed-check siant-packed-path --parallel 1
ctest --test-dir "$build" -R '^p6\.packed_load$' --output-on-failure
taskset -c 21 nice -n 16 python3 -B tests/simulator/packed.py \
    --engine "$build/bin/siant-packed-run" --manifest "$image" --baseline "$old" --output "$out"
```

[数值归档复核](../../tests/simulator/packed_check.py)可免权重，用已知的 `index.json` 摘要校验原始时序、逐位置数值与报文摘要，再从起止时刻独立计算各区间的影响。绑定器重新计算请求和预期应答。重新执行 Full 才能再次观察全部原始计算结果。下例第一条 Python 命令免权重，第二条使用同一份映像运行前 16 个位置的计时。

```sh
out=/home/ryan/SiANT_Sim-worktrees/sim/runs/packed-w4-3560cf7-01
digest=0818ad751085fb28af2925bbb363c4f88057df2b2ff69a7a65de52349a19197f
python3 -B tests/simulator/packed_check.py --verify "$out" --baseline "$old" --trust "$digest" \
    --bind "$build/bin/siant-packed-check" --summary "$build/checked.json"
command=/home/ryan/SiANT_Sim-worktrees/sim/runs/board-sensitivity-3b1f5ae-01/command.json
taskset -c 21 nice -n 16 python3 -B tests/simulator/packed_path.py --bin "$build/bin" \
    --manifest "$image" --baseline "$old" --command "$command" --full "$out" \
    --trust "$digest" --output "$build/path.json"
```

C 与 M7 软件解释器可从全新空目录运行 `siant-packed-feedback smollm2 w4a8 paired stream /绝对路径/weights.bin`，继续使用原反馈接口。调用者必须先验证映像。输入 `prefill 504` 后输入 `stop` 可复算首位置 8,386 个工作批及 333 个读回片段。该入口输出所有启动和权重装载命令，宜直接经管道交给校验器。

V1 的 Full 执行来自 `97d53fd`，流式验证来自 `4a73a27`。审核发现 V1 的算术差分单独使用时能放过把第 15 批量化移给另一颗 MCU、把第 6 批 FLUSH 改写到另一 DDR 对象的反例。原合法执行没有这些改动。V2 的 `046e563` 在每个候选计划中强制核对节点、阶段依赖、DDR 目标、存储区来源及解析后的算术操作数。`a39f749` 的独立绑定器还逐个检查 W/W_next 每次载入后的有效跨度、WAIT、消费顺序和换槽，分别处理原始与合并计划。归档 `binding.json` 由 V2 重新规划两档共 9,001,984 组请求和成功应答，与 V1 Full 两档逐位置逐字节摘要一致。V2 独立重跑了两档首位置全数值。512 位置的 V2 绑定是请求与预期应答重建，不能声称另跑了一次 V2 全长数值。

- V1 和 V2 都保留在仿真工作树的 `build/packed-w4-3560cf7-01` 与 `build/packed-checked-4a73a27-01`。两组 Linux Release 核心库 SHA-256 都是 `0f153ff0a6885e5615bce83e82f9ad486ff7662b9ec2827f36b3798457292af5`。旧反馈、原计时与生产模拟引擎的对照构建逐字节相同。GNU Make 与 Ninja 的候选 ELF 因主程序与会话对象的链接先后不同而有不同摘要，使用相同对象逆序重链即可复算。V1 两档的首位置报告在不同链接顺序间逐字节相同。
- 两档 V1 Full 在 CPU21、nice 16 下累计消耗 1,361.69 用户态 CPU 秒，墙钟 30 分 27.11 秒（同期有同核低优先级构建），峰值 156,424 KiB。全程流式处理，未保存多 GB 的逐帧文件。
- `p6.packed_load` 覆盖八个上下文边界、非法配置、错地址、换节点、K/V 交换、写入 W/W_next 片内子区、在途覆盖、短尾旧字节和重叠重复计费。无权重测试只为 Timing 创建稀疏长度占位输入。恰好 16 条的 120 个批次在应答丢失重试后，每条 DMA 指令都只执行一次，持续丢失回复时不能继续本会话，当前 KV 无效，旧 KV 保持。

- V2 的 Release、Debug 和 ASan+UBSan 独立构建均通过 `p6.packed_load`。原反馈与原计时回归均通过。ASan+UBSan 下原计时回归在同核长测期间曾触及 90 秒限制，单独复测耗时 53.48 秒，未改变超时阈值。
- 原归档 `binding.json` 的 SHA-256 为 `0d78cc82a657d8ff9d43a51f153687881f6f0415be45f71e3da279bb207d41b0`，`path.json` 为 `217b532372f64c8307d0d918c12257eb5f40c8917e6c813cef18f7b636b468a1`。检查器错误提示含编译时 `__FILE__` 源路径，因此在不同目录编译时应分别检查 ELF 摘要及数据绑定结果。将同一源以绝对路径和相对路径分别编译后，重新绑定的报告只有检查器摘要不同。两档各将末位置的 UART、计算、DMA、WAIT、重叠、控制、DDR 忙时或结束时刻单独改动 1 ns，16 项均被资源交叉核验拒绝。此处的工作帧 SHA-256 覆盖每条二进制整帧及其 CRC，按逻辑批次排列，不计换行。两档请求均为 `60c4d5fb684b62d8fc5a21281024500999446b0a1873bab1ac03bb9d63112894`，应答均为 `2b9371b6d41f03e2859779d8aa6618329e644f2247fcd85e74fb5e4a63ea4057`。

## P7 链路采样前的离线审计

[H723 手册第 5 节](../STM32H723.md#5-上板标定交付物)要求把命令往返、窗口等待和数据搬运分开。原有[拟合器](../../tools/calibration/fit.py)接收已归一化的样本。只看拟合残差无法判断一条记录是否混进了队列等待。新建的[测试驱动](../../tests/simulator/link_trace.cpp)和[审计器](../../tools/calibration/trace_audit.py)用原版 `run_cluster` 复核这种采样设计。两者只处理固定的合成场景，所有输出带 `source=synthetic`、`measured_hardware=false` 和 `fit_eligible=false`。没有生成可供回填的成本表，没有改动旧档案、默认成本或板级接口。

### 已验证的采样范围

使用 lab-4 默认服务参数和公共虚拟时钟。每场建立新会话，先完成 RESET 再记工作批。所有时长为整数 ns，Host 派发假设为零。合计 38 场、790 个逻辑批次、336 次 UART 请求及对应物理应答、910 帧控制通信、325 笔窗口 DMA 和 325 笔 DDR 服务。

- **命令停等。** 依次扫描 1、2、4、8、16 条 NOP。每点连续两批，4 和 16 条整组留出。按 v0.1 独立构造含 CRC、端点、代次和序号的帧，核对请求、执行、回复、下一请求四个边界。单个 16 条请求为 532 B，用时 1,773,334，处理 1,600，52 B 应答 173,334。两次合计 3,896,536。另一次异步载入诊断中，首个 MCU 应答发出后丢失，10 ms 预算从第一位起算。原请求只重发一次，物理应答累计两帧，内核和数据搬运各执行一次。该场不进入拟合或留出。
- **长度和方向。** 单节点同步训练长度为 32、256、4,096、65,536 B。分别读、读、写、写、读，首笔无前向历史，训练时排除。每方向都包含连续和换向两类，共 8 个训练点。相同训练长度的异步场只用于对照。留出长度为 96、4,095、4,097、32,768 B，每种长度均在 1、2、4 节点运行同步和异步两种操作。按实际服务顺序推导方向变化，按服务起止计算斜率。读方向留出 168 笔、写方向 112 笔，含首笔。数据口和 DDR 分别用原有 `link` 拟合，选出的基准参数在以上留出服务上的最大绝对误差都为 0 ns。这仅验证合成公式和拆分方式。
- **重叠和排队。** 每个节点用独立缓存行执行 4,096 B 的 FILL。同步时它在数据完成后开始，异步时与 MDMA 并行。逐笔核对 FILL 和 WAIT 派发隐藏的部分，余下时间才是 WAIT 阻塞。32 B 异步场的五笔数据均被 FILL 覆盖，65,536 B 异步场的 WAIT 余时合计 5,090,615。队列按 `start-ready` 计算，按就绪时间及端点号重建共享服务。四节点 32,768 B 场的 DDR 服务合计 2,052,600，排队合计 1,518,920。所有节点的忙时与排队可以并发，端到端只取最后完成时刻。每条节点链扣除重叠后另行对账。

### 两类可复算的歧义

1. 给原[合成示例](../../configs/calibration/synthetic.json)每条 data 观测在内存中加 5,000 ns，固定费从 1,900 增至 6,900 ns。改为每字节加 4 ns，带宽从 50,000,000 降至 41,666,667 B/s。三组训练最大误差均为 0 ns，留出最大误差均为 6 ns。[回归测试](../../tests/simulator/link_trace.py)也把这两种时长分别藏在 32 B 异步场的 FILL 内，保持帧和总时长不变。逐段审计均拒绝，还会拒绝服务缺边、错序号、伪造换向时长、DDR 提前 1 ns 启动、把排队并入服务、混入实测标签或把训练帧复制到留出组。
2. 即使无噪声，纳秒取整仍会使多个参数组产生完全相同的训练时长。对同方向历史的两笔传输，令 `d` 为时长差，`u` 为字节差乘 10⁹，兼容速率须满足 `d−1 < u/rate < d+1`。仅用训练点推导有限区间，再逐个检验整数速率及对应的固定费和换向费。以下各行在两个方向都成立，`train_compatible.ranges` 保留成对关系。未用留出集重新选择参数。

| 资源 | 兼容速率 B/s，含两端 | 固定费 ns | 换向费 ns |
| --- | ---: | ---: | ---: |
| 数据口 | 63,999,938 至 63,999,999 | 1,999 | 500 |
| 数据口 | 64,000,000 至 64,000,062 | 2,000 | 500 |
| DDR | 319,998,438 至 319,999,999 | 199 | 100 |
| DDR | 320,000,000 至 320,001,562 | 200 | 100 |

NOP 训练帧分别按位数和线上时长求交，只能约束到 3,000,000 至 3,000,003 baud。Fabric 请求和应答全为 52 B，单一帧长无法独立估计固定开销与带宽。上述实验没有提供实板采样器或采集协议。首板仍需记录时钟对齐、实际首字节、缓存与中断策略、CPU 启停代价、错误率及重复采样的中位数和 P95。若交换侧无法提供对应的服务入口与完成时刻，DDR 排队应保留为未知，不得由 MCU 往返时间反推已测服务。

### Linux 复算

使用 C++20、CMake、Ninja 和 Python 3.10+ 标准库。输出需指定新目录。原始 JSONL 首行为时钟和列名，后续按场景及批次排列，跨节点顺序从事件时间还原。离线复核入口需要独立保存的报告摘要，并从原始轨迹重算全部字段，同时绑定 lab-4 和原合成示例的字节摘要。

```sh
build=build/link-audit-new
out=runs/link-audit-new
cmake -G Ninja -S . -B "$build" -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
taskset -c 14 nice -n 15 cmake --build "$build" --target siant-link-trace --parallel 1
taskset -c 14 nice -n 15 ctest --test-dir "$build" -R '^p7\.link_trace$' --output-on-failure
taskset -c 14 nice -n 15 python3 -B tools/calibration/trace_audit.py \
    --engine "$build/bin/siant-link-trace" --output "$out"
python3 -B tools/calibration/trace_audit.py --check "$out" \
    --sha256 cf5343a161e774a02fcfa8ecb046e5ac5c0708fded61d71d3fcd1349634629a6
```

仿真工作树保留 `runs/link-audit-a1a7329-01`。原始 `trace.jsonl` 为 724,043 B，SHA-256 为 `ad689a76d6fe7ed9857ae8dce9b079d73274dcaa639783831c05b723681630f4`。`audit.json` 为 41,291 B，摘要见复核命令。GCC 11.4 的 Release 和 Debug 加 ASan、UBSan 输出相同轨迹。Release 的 `p7.cpu_cost`、`p7.cost_cli`、`p3.arbitration_grid`、`p7.link_trace` 和 `p7.calibration` 均通过。

## 跨 Fabric 队列的 DDR 读写顺序

依据 `docs/ISA.md` §3.3，`run_cluster` 在发出第一帧前校验同一计划内的 `PREFETCH` 与 `FLUSH`。原入口可以让队列 1 先读出 4 B 的 `21 21 21 21`，队列 0 随后提交 `a5 a5 a5 a5`，对缺少依赖的计划仍报成功。只等待 MCU 的 `STORE` 也无法保证写入 DDR 的应答已经返回。窗口复用、相同代次或一次恰好排在写入后的 DDR 仲裁都不能替代前驱。

校验采用 64 位半开区间。端点 FIFO 与显式前驱共同形成有向图。对跨队列的重叠读写，允许读取依赖写入成功，也允许写入等待旧值快照读取成功。路径可以经过 MCU、跨越多条队列或指向编号较大的前驱。两端均不可达时，以读取批次报告 `PLAN / unordered_ddr_access`，同时保留写入批次、双方端点和读窗口代次。拒绝时虚拟时间为零，不分配序号、不触发事务。零长度与地址加长度溢出的读取报 `input_range`。既有 `output_range`、跨队列 `output_overlap`、循环依赖、独立读及相邻区间规则保留。

对写区间按起点排序，以终点的前缀最大值定位候选，避免同队列重复写入的短片段掩盖较早的长片段。按有效拓扑顺序为需要比较的 Fabric 队列分别传播可达的最新批号。每条队列内的批号严格递增，因此可判定直接和传递依赖。每个实际参与此检查的队列最多新增一列 32 位批号。静态校验不计入模拟时钟。不同 `run_cluster` 调用之间仍由调用方等待前一计划成功、排空，并按模型要求复位或保留状态。

### 验证与范围

- `p3.arbitration` 增加端点 0/31、窗口复用和过时代次、已初始化和空 DDR、嵌套写入、单字节重叠、非法端点及无效图等对照。丢一次应答后共发送两帧请求，仅提交一次 4 B，读者等收到成功应答后才启动。两次均丢失时读者未发帧。
- Linux 工作树的 `build/ddr-read-audit-21229d2-01` 保留旧探针，`build/ddr-order-21229d2-new01` 保留修复后的核对结果。15 个案例中 7 个无序输入提前拒绝，其余 8 个结果与时序未变。原始链接审计的 `trace.jsonl` 摘要仍为 `ad689a76d6fe7ed9857ae8dce9b079d73274dcaa639783831c05b723681630f4`。
- 独立按图重建并调用当前校验器，P3 的 7 个计划和 Tiny Dense 的 432 个位置全部通过。四节点 SmolLM2 canonical stream 三精度、pipeline/paired 各 512 个位置，先核对 52 与 64 MB/s 两档归档输入及每步双向帧 SHA-256 一致，再对每份唯一计划重新编码请求和成功应答。48,160,256 批共有 130,836,480 对重叠读写，其中 33,782,784 对同队，50,397,696 对跨队先写后读，46,656,000 对跨队先读后写。未出现无序对。`long.txt` 的 SHA-256 为 `8994b065790e58a01dedad051527b5e0e0184737a3bc5b0f8240a1621b139ece`。此处核对的是计划合法性和帧摘要，未重跑长程数值和端到端时延。
- 仅在上述工作树构建目录运行的 `closure.cpp` 以 `0xdde21229` 为种子，生成 50,000 份小图，独立用全图传递闭包检查目标判定。16,656 份通过，33,344 份拒绝，零分歧。Release 相关回归 62/62，Debug 加 ASan、UBSan 的仲裁、时钟、窗口、重试、会话与链路回归 10/10。以下最小入口可复算新增断言和已有仲裁网格。

```sh
build=build/ddr-order-new
cmake -G Ninja -S . -B "$build" -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$build" --target siant-tests siant-arbitration-grid-test --parallel 1
ctest --test-dir "$build" -R '^p3\.arbitration(_grid)?$' --output-on-failure
```

### 静态链接与旧证据

`21229d2` 保留原入口。GCC 11.4 Release 前后比较仅核心静态库的 `cluster.cpp.o` 变化。保持同一组调用方目标文件，仅换库重新链接，`siant-endpoint-test` 和 `siant-compute-test` 未变。`siant-sim-engine`、`siant-feedback-engine`、`siant-export-replay-engine`、`siant-stream-timing`、`siant-link-trace`、`siant-tests`、`siant-arbitration-grid-test`、`siant-paired-path` 和 `siant-packed-{feedback,check,path,run}` 共 12 个 ELF 包含 `run_cluster` 并改变摘要。`links.txt` 记录该对照，SHA-256 为 `69df6c433d402ea530093d01090d8a7cc712cdfe76e35e73925d957c994d2616`。既有实验仍按各自冻结源码与指纹复现，不替换旧档案。此次只修正模拟器的计划检查，未更改链路协议、端点执行或板级参数。

## W8A8 成对调度的归一化输入复用

仅 `BUILD_TESTING` 下的独立目标使用 `a5cc167` 的 [规划器](../../tests/simulator/norm_plan.cpp)。`siant-sim`、固件和已有 W4 实验均未启用此变换。条件固定为 SmolLM2-135M canonical W8A8、`paired`、`stream`、四节点各两扇 64 KiB 窗、128 行与 128 位置分块。除 52 和 64 MB/s 两档外保持 lab-4 原有合成参数。结果用于软件方案对照，首板实测仍需独立标定。

W8A8 的满块为 113×576 = 65,088 B，或 42×1,536 = 64,512 B。再加一整行就超过 64 KiB 单窗容量。此前 W4 的双微块方案无法直接复用，但每个位置存在 61 次可精确定位的本地输入复用。

- 节点 0 的词元嵌入先反量化到 X。后续 60 次残差 ADD 的结果在 Y。每次保留完整 STORE 和 FLUSH，应答成功后才发起增益预取。中间没有能够覆盖 X 或 Y 的本地写入。写回后的 DDR 残差仍然保留至后续残差相加。
- 原本的两次 PREFETCH、一次双 LOAD 批、一次 RESERVE、一次 RMSNORM 与 STORE 批、一次 FLUSH，共 6 个批次。现在按顺序发起增益 PREFETCH（窗口 4）、输出 RESERVE（窗口 0）、单个 `LOAD G, RMSNORM, STORE Y` 批和 FLUSH。首个归一化读 X，后续均完整原地读写 Y 的前 576 个 F32，符合 `docs/OPERATORS.md` §4.2。增益 G 与输出独立，每步仍读 61×2,304 B 增益，不在位置间缓存。
- [核对器](../../tests/simulator/norm_check.cpp)覆盖首尾、128 位置边界、错误归属、过时代次、非法配置、部分重叠和错误增益、回复丢失、失败会话隔离与重新装载。合并后的单个 MCU 帧最长 8 条记录，不新增事件槽。节点 0 每位置减少 61 批，Fabric128 同样减少 61 批，窗口 0 少经历 61 次分配。其他节点、窗口代次、计算和已提交的输出保持不变。
- [独立逆变换](../../tests/simulator/norm_reuse.py)在逐帧核对 CRC、序号和完整成功应答后，从上一次 FLUSH 取得原始 DDR 读地址，补回重复的 PREFETCH 及 LOAD，拆开指令，恢复窗口代次、端点序号及 CRC。逐步比对旧版 Timing 的原始请求和应答摘要。另用刻意篡改操作数后重算 CRC 的 12 个负例检验该流程。

### 两档 Full 与原有 Timing

原档案为 `runs/f5277be/timing`。位置 0–4 的提示 ID 固定为 `[504,3575,282,4649,314]`。此后 [Full 工作进程](../../tests/simulator/norm_run.cpp)只根据刚读回的 logits 贪心选词，最后一次预测不回填。每个速率均为 512 个位置、508 个生成 ID，未给工作进程提供后续 token 或参考结果。TTFT 截止位置 4 的 Host 读取完成，稳态统计后续 507 个间隔。模型已载入，建链、分词和验证读回不计入时延。

| 数据口假设 | 原 TTFT (s) | 复用 TTFT (s) | 原稳态 (token/s) | 复用稳态 (token/s) | 平均间隔降幅 | 各位置节省 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 52 MB/s | 8.173281335 | 8.050209260 | 0.555710 | 0.563417 | 1.36785% | 24.614415 |
| 64 MB/s | 7.529910390 | 7.409372255 | 0.603629 | 0.612543 | 1.45521% | 24.107627 |

每个位置都复核了差额。归一化阶段只有节点 0 活跃，少 61 次 MCU 停等、61 次共享控制请求及 61 次激活加载。每次少 104 B 双向 UART，分帧向上取整后少 346,667 ns。共享控制少 3,040 ns，DDR 服务少 7,400 ns，LOAD 派发少 100 ns。数据 DMA 少 46,308 ns 或 38,000 ns。剩余的增益读取仍有换向费用，算术、异步重叠、WAIT 和 Host 读取均不变。每位置计时差恰为这些差额之和乘 61。零基位置 128、256、384 相对前一位置增加的时间仍分别为每次 24.028650 ms（52 档）及 23.973210 ms（64 档）。

每档工作批 5,115,392 → 5,052,928，DMA 提交 2,895,360 → 2,864,128，载入 76,665,227,264 → 76,593,268,736 B。写回 751,828,992 B，增益读取 71,958,528 B，乘加 73,392,390,144，节点 AXI / DTCM 分配峰值 222,080 / 2,368 B 均不变。每档的 75,300,864 个 binary32 与冻结 C 记录逐位置同位。每步另核对 180 行当前 KV，最后再读完整 KV 逐位置核对以排除后续改写。这些实验不改变原生框架的精度判定。

### Linux 复现

以下命令使用 GCC 11.4、CMake 3.22、Ninja 和 Python 3.10+，需本地已有已锁定的 W8A8 模型与原 Timing 档案。`p6.norm_reuse` 自身只需标准库和稀疏长度占位文件，不依赖真权重。故障注入使用 Timing，不据此作数值声明。`siant-norm-feedback smollm2 w8a8 paired stream /绝对路径/weights.bin` 沿用普通反馈进程的协议，在全新空目录运行，调用方先验证映像。

```sh
build=build/norm-w8-new
out=runs/norm-w8-new
base=/home/ryan/SiANT_Sim
cmake -G Ninja -S . -B "$build" -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$build" --target siant-norm-check --parallel 1
ctest --test-dir "$build" -R '^p6\.norm_reuse$' --output-on-failure
taskset -c 9 nice -n 14 python3 -B tests/simulator/norm_reuse.py \
    --engine "$build/bin/siant-norm-run" --positions 512 --output "$out" \
    --manifest "$base/out/models/93efa2f097d5/w8a8/manifest.json" \
    --baseline "$base/runs/f5277be/timing"
```

仿真工作树的 `runs/norm-w8-5916dcd-01` 保存约 1.3 MiB 摘要。原执行程序、脚本副本、输入摘要及日志在 `build/norm-w8-5916dcd-01`。两档累计 1,108.94 用户态 CPU 秒，墙钟 18 分 34.06 秒，最大常驻内存 216,520 KiB。原工作进程 SHA-256 为 `9f726df3a0983ae5d9197cbe28815aaf0e9a124b8188e3eecfc43788309c4062`。下面从受信索引检查存档，并从代码重建全部工作帧、复核两次转换和时序差额，不重复执行数值计算。`--engine` 指向生成档案的原 ELF，`--check` 可用新编译的检查器。

```sh
taskset -c 9 nice -n 14 python3 -B tests/simulator/norm_check.py \
    --archive runs/norm-w8-5916dcd-01 \
    --trust 933480c590280ca634bb9e29bc9aa2d3f373cf80aebd180e0a23e475581043f3 \
    --baseline "$base/runs/f5277be/timing" \
    --engine build/norm-w8-5916dcd-01/frozen/siant-norm-run \
    --check "$build/bin/siant-norm-check"
```

[复核程序](../../tests/simulator/norm_check.py)已分别重建两档各 5,052,928 对工作帧。两档请求 SHA-256 均为 `8537185b8f881602aa3fd9b6e3eab9b1fc2b389d8e30be34dcd2efce13e714dd`，应答均为 `291165c89cf3bf4ba7c66666ad8ce95e5fdbc965b19b229b54ddaf15d8396e9b`。均按逻辑批次顺序拼接含 CRC 的原始帧，不含建链。两档检查点 SHA-256 均为 `c1d1f3f6656ac8244c8df784362a8fde19a7f14a2aa53ed9ab7dafe938a34f09`。

### 补充诊断的边界

- **仅前 16 个位置的首块同步。** 仿真工作树 `build/norm-w8-5916dcd-01/sync` 的 `shift.cpp` 单独把首个 W 与 QUANTIZE 同批的 `LOAD_ASYNC` 改为同步 `LOAD`，移除该次 WAIT，其他批次不变。固定原始或本地复用两个起点，52 / 64 MB/s 各执行 16 位置 Full。四组都能逐位置补回 WAIT 与异步载入并恢复起点的双向帧摘要，读回与同一有序 C 记录同位。两种速率下，相对各自起点每个短程位置再省 11.000430 ms。每节点少 121 条各 32 B 的指令，每条少 106,667 ns 串行服务。原重叠的 91 次长度 576 的量化与 30 次长度 1,536 的量化分别增加 11,177 ns 和 29,639 ns。由此得到 91×(106,667−11,177) + 30×(106,667−29,639) ns，和轨迹相符。该诊断没有新增正式模式，也未覆盖 512 位置。
- **W4 V2 与新版 DDR 校验器。** 仿真工作树 `build/norm-w8-5916dcd-01/ordered-v2` 的 `check.py` 直接包含 `5916dcd` 的 `src/runtime/cluster.cpp`，逐位置调用实际的 `DependencyGraph::validate`。另核对 V2 权重片段的生存期、独立可达性与原 W4 两档逐位置帧摘要。每档 4,500,992 批，15,301,120 对重叠读写，未出现无序对，全部请求及预期成功应答摘要与原始 Full 一致。`report.json` 的 SHA-256 为 `a3d807aa279826c902b65db5e14aa188058df2e4f3007059598c8d13d2658e6b`。此项为计划和协议复核，未执行新的 W4 推理。

### 追加可重复入口

以下可选目标只编译研究用进程。它们既不修改常规 `Session`，也不覆盖上述归档。输入目录需保留当时的原始索引和摘要。旧档案与其 ELF 仍按原提交复验。

```sh
cmake --build "$build" --target siant-replay-studies --parallel 1
taskset -c 9 nice -n 14 python3 -B tests/simulator/replay_studies.py \
    --bin "$build/bin" --baseline "$base/runs/f5277be/timing" \
    --manifest "$base/out/models/93efa2f097d5/w8a8/manifest.json" \
    --norm-full runs/norm-w8-5916dcd-01 --packed-full runs/packed-w4-3560cf7-01 \
    --output runs/replay-studies-new
```

[重建脚本](../../tests/simulator/replay_studies.py)先核验原始索引、逐位置记录、C 参考和 W8 映像。两档各运行三个独立 16 位置 Full 进程。A 是归一化输入复用，B 是[首块同步](../../tests/simulator/sync_probe.cpp)，AB 在 A 上叠加 B。A 与冻结的 512 位置前缀逐字段匹配。B 和 AB 的每帧检查、读回及资源计数另绑定初版四组原始短测的规范化 JSON 行摘要。AB 先恢复 A，再逆变换回普通成对计划。`intervals_vs_original` 的基准始终为原始成对调度，B 与 AB 的逐位置 `saved_ns` 则分别相对原始和 A。

W4 使用[独立预检器](../../tests/simulator/packed_preflight.cpp)，在 `--wire` 路径先给出一个跨 Fabric 无序且仅重叠 1 B 的反例，要求报 `unordered_ddr_access`。合法计划经真实 `run_cluster` 通过图校验，在首个派发回调抛出哨兵，确认端点序号、事件与窗口均未改变。随后复用 V2 的权重生存期检查、请求与预期成功应答编码，逐帧和逐位置复核原档案与 `binding.json`。每档 512 个计划，4,500,992 批。这里既不执行工作帧，也不重新测算 W4 时间或重复统计独立可达对。

本次独立重建目录为仿真工作树 `build/studies-a5cc167-01/proof_v1/result`，索引 SHA-256 为 `c1c7af8b9dc669fea2cc165cc02d36e77570257a892a36670ad98b2be8acec12`。Ninja 重建 A 的 ELF 摘要仍为 `9f726df3…09c4062`，四个 B 与 AB 结果与原始短测逐行摘要完全一致。单核墙钟 104.98 秒，峰值常驻 212,300 KiB。硬件验证状态仍为 false。

## D7 成对调度的双窗交错与尾帧重排

[双窗计划](../../tests/simulator/wave_plan.cpp)仅供测试。固定四个节点、每节点两个 64 KiB 窗、成对调度、逐次取归一化参数、3 Mbaud。52 和 64 MB/s 是两组数据相位假设。基准分别为 W8A8 输入复用 A 与 W4A8 packed V2。所有比较均使用相同精度和速率的基准，没有改成本表、正式调度、v0.1 端点或板卡设置。

### 选择规则与代价

尾帧重排把最后一段异步载入及其计算和 WAIT 移到末尾 STORE 所在的 MCU 帧。前一帧只消费第一个窗，可与另一窗的 PREFETCH 并行。长投影交错则沿 WAIT 拆一对载入，在第二窗仍被消费时放行第一窗的下一次预取。两者都要等前一使用者整帧完成才能复用其窗，禁止跨帧挂起 DMA。校验器跟踪四个 MCU、四个 Fabric 队列的隐式顺序与显式前驱，核对各端点每条指令的所有字段、顺序、层与阶段、代次、事件槽、窗口票据和发布依赖。

在前 16 位置逐项试验。下表为相对各自基准的**每位置缩短毫秒数**，负值表示变慢。前两行分别把一种变化应用到该类全部候选位置，含输出层。最后一行采用相同的跨速率规则。

| 试验 | W8 52 | W8 64 | W4 52 | W4 64 |
| --- | ---: | ---: | ---: | ---: |
| 仅尾帧重排 | 9.221229 | 1.639569 | 5.354949 | −2.226711 |
| 仅长投影交错 | 30.374404 | 31.370498 | 6.766924 | 7.763018 |
| 固定组合 | 39.112714 | 40.108808 | 13.966954 | 14.963048 |

输出层单用尾帧重排在 64 MB/s 下增加 7.098741 ms，其中关键路径上的 DDR 排队增加 7.220860 ms。W4 的 gate、up 单用交错在两档都增加 2.328 ms。由此固定 W8 的 Q、O、down 用尾帧重排，gate、up 用交错。W4 只有 gate、up 用尾帧重排。两者的输出层均用交错。另在首位置分别强制 MCU 优先和 Fabric 优先的合法串行次序，结果与各端点报文保持一致。该串行对照只用于检查依赖。

[时序记录器](../../tests/simulator/wave_run.cpp)按最晚完成的前驱向前回溯，同刻取编号较小者。共享服务排队计入受阻事务，同一时段只计一次。下表是前 16 位置的关键路径拆解，单位为 ms/位置，取组合减基准。其他分量的差为零。关键路径上不再需要等待的服务仍消耗物理资源，不能据此推断传输量减少。

| 精度与 MB/s | UART | 控制服务及排队 | DDR 服务 | DDR 排队 | 总差 |
| --- | ---: | ---: | ---: | ---: | ---: |
| W8 52 | +25.920306 | −0.927200 | −47.827600 | −16.278220 | −39.112714 |
| W8 64 | +25.920306 | −0.927200 | −47.827500 | −17.274414 | −40.108808 |
| W4 52 | +11.520066 | −0.380000 | −21.115600 | −3.991420 | −13.966954 |
| W4 64 | +11.520066 | −0.380000 | −21.115500 | −4.987614 | −14.963048 |

每位置 W8 / W4 分别多 432 / 192 个 MCU 工作帧。每帧多 20 B 请求开销与 52 B 应答，串口总量增加 31,104 / 13,824 B。四节点串口忙时之和分别增加 103.681224 / 46.080264 ms。DDR 含 Host 读取的换向从 964 次降至 962 次，实际模拟服务忙时每位置只减少 200 ns。CPU 工作、DMA 提交、载入与写回数据量不变。收益依赖板上的服务时间、排队及两窗可重叠程度，启用前仍需核实串口停等、MDMA 和 DDR 并发。

### 两精度各两档的 512 位置 Full

[Full 验证](../../tests/simulator/wave.py)使用真实映像。工作进程仅接收精度、速率、映像和位置数。固定提示为 `[504,3575,282,4649,314]`，此后取刚提交的 logits 贪心反馈。生成 508 个词元，最后一个不再反馈。TTFT 含五个提示位置及模拟的 Host 成本，不含装载、建链和分词。稳态取后续 507 个间隔的总时长。下表由基准指向组合，时间单位为秒。

| 精度与 MB/s | TTFT | 稳态 token/s | 稳态增益 |
| --- | ---: | ---: | ---: |
| W8 52 | 8.050209260 → 7.854645690 | 0.563417 → 0.576112 | 2.2533% |
| W8 64 | 7.409372255 → 7.208828215 | 0.612543 → 0.627971 | 2.5187% |
| W4 52 | 6.877353935 → 6.807519165 | 0.649218 → 0.655159 | 0.9151% |
| W4 64 | 6.575024640 → 6.500209400 | 0.682282 → 0.689319 | 1.0314% |

四组 2,048 个位置分别与前 16 个位置的固定节省量一致。零基位置 128、256、384 相对前一位置仍增加 24.028650 ms（52 MB/s）或 23.973210 ms（64 MB/s）。各档的 75,300,864 个 binary32 读回按每位置 147,072 个值的原始字节核对，包含正负零。逐位置检查输入、贪心选择、logits、全部检查点和 KV，最后再从已提交缓存重读全部 KV。与原有序 C 记录和对应基准一致，原生框架的严格误差判定不变。

组合全程忙时占比如下。UART、DMA、计算使用四节点累计忙时除以四倍历时，控制口和 DDR 各自全局独占。各资源可并行，百分比不能相加。节点分配峰值为 AXI 222,080 B，DTCM 在 W8 / W4 分别为 2,368 / 67,456 B，单帧记录最多 8 / 12 条。

| 精度与 MB/s | UART | DMA | 计算 | DDR | 控制口 |
| --- | ---: | ---: | ---: | ---: | ---: |
| W8 52 | 34.38% | 42.06% | 8.88% | 27.33% | 1.18% |
| W8 64 | 37.47% | 37.28% | 9.68% | 29.79% | 1.29% |
| W4 52 | 36.61% | 31.12% | 20.15% | 20.22% | 1.21% |
| W4 64 | 38.52% | 26.63% | 21.20% | 21.28% | 1.28% |

用零基位置 `p`、`b = p // 128` 可独立核对下列逐位置计数。两精度均写回 1,468,416 B，乘加数为 `134514432 + 34560p`。

| 精度 | MCU 帧 | Fabric 帧 | MCU 记录 | 载入 B | DMA 提交 | DMA 分段 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| W8 | 3428 + 90b | 6468 + 180b | 13666 + 450b | 137822788 + 46080p | 5324 + 180b | 36606 + 180⌊p/16⌋ |
| W4 | 2769 + 90b | 5809 + 180b | 13723 + 450b | 84879172 + 46080p | 4665 + 180b | 23707 + 180⌊p/16⌋ |

### 归档与双向复核

仿真工作树的 `runs/wave-973ae61-01` 保存每位置摘要、输入与计时。`973ae61` 提供反馈进程，`ba4c83e` 提供 Full 进程。Ninja Release 对应 ELF 已分别锁定为 `7b6654d6e6ddd45b6cfc0637254610fc2303f7a31a91c62131cf5c950e4b7a4f` 和 `5661c15cd9c8d82813ab88cea0e33edfff8d39d5733e35bbed577827be37346b`。W8 两档合计墙钟 15 分 43 秒，峰值常驻 220,552 KiB。W4 两档合计墙钟 27 分 29.85 秒，峰值常驻 160,840 KiB。墙钟受服务器负载影响。

[归档复核](../../tests/simulator/wave_check.py)已从 `5a03ba1` 重建每档 W8 的 5,274,112 对和 W4 的 4,599,296 对工作帧。按逻辑批次顺序拼接含 CRC 的原始工作帧，不含 16 个建链帧。对每位置的新请求按端点拆成 32 B 指令，仅用原计划的 `(端点, 记录数)` 二字节边界表重组原请求，再重算序号、成功应答和 CRC。检查两方向和两版本的摘要，核实没有剩余指令。重建只验证计划、报文和已存计数，不重复执行数值推理。下面列出 SHA-256，同精度两档的报文和读回相同。

| 精度 | 文件或内容 | SHA-256 |
| --- | --- | --- |
| W8 | index.json | `263ce206207f92fe4254ead138b13c45d903a441c07f3749d2a79280a58fb8f5` |
| W8 | 52000000.json | `7b80afbe123759d9b25f6c942f5248ecd16d142af44e29cf82051a9574f62c04` |
| W8 | 64000000.json | `cedd60640e4cac86f1ff8d1d098bd04a85740d7d8faf18cfddb365584cfacc5b` |
| W8 | 请求 | `ed04b1633ffc0ed82fcb0ba70c4cca89f13ae99e3b0db3644b4942fdd28cdb5c` |
| W8 | 应答 | `0da3fa548a70b4a7ed0e821ca5db4b8dda2904052bac619c0077611e4134f1af` |
| W8 | 检查点 | `c1d1f3f6656ac8244c8df784362a8fde19a7f14a2aa53ed9ab7dafe938a34f09` |
| W8 | KV | `6ad0299a1360e8a4d2f573224ab27200d77da4759902bc80190127d5f8573475` |
| W4 | index.json | `9aae4d0edffb567b751295da2f6e4975b6b1c500a7c6648cf4cd2866e01921cb` |
| W4 | 52000000.json | `f8a2fe809b76639da56aec43685b6d078ac0772e5f748f36aa8130c45a4e2601` |
| W4 | 64000000.json | `07d2752f8177ace112364e7a7d401b915906a3cfb9cdfdc148de1f156773a29b` |
| W4 | 请求 | `06f45b61a0014ca7f49896a91965a6c5e3121a6c9be3b641231c22efa9441acd` |
| W4 | 应答 | `212866a5d7d8842a039e87abded5bd83b8973d2bdc572c35eb616fc895d34e98` |
| W4 | 检查点 | `861bb22051ea2c24e220409e641ab4d1b48fd1e779926935f90fa008165b22e5` |
| W4 | KV | `10db8325224f1f9f28795a6d2b7360f09c72501df724f1c7885232f6ebbe5cef` |

### Linux 复现与故障覆盖

使用 GCC 11.4、CMake 3.22、Ninja、Python 3.10+，需要本地既有映像和冻结的三组基准。以下命令在仿真源码根目录运行。`p6.wave_overlap` 不依赖真实映像，覆盖两种精度、九个边界位置、非法布局和输入、无效前驱、改动指令、跨帧 WAIT 与窗口提前复用。对尾帧和拆分帧分别丢第一次应答及持续丢应答，核对重发次数、DMA 字节、超时截断、KV 有效区、会话失效与全新会话。稀疏占位映像只用于这些 Timing 故障对照。每种精度的控制进程限时 150 秒，CTest 总限时 240 秒。

清理测试的重复建图后只在故障测试间传递变异前记录的批次编号，先释放已核对的成功日志，再提交故障位置。使用 `-fsanitize` 的构建在 CTest 内单独运行此项，避免与其他大测试竞争。单核 Release 用时 4.05 秒，Debug 加 ASan、UBSan 与泄漏检查用时 87.09 秒，峰值常驻 522,496 KiB。新旧检查器在两种精度、两档速率下的前 16 位置 `--wire` 输出逐字节一致，含状态行、双向帧与原始边界表。Full 与反馈进程的 Release ELF 也分别逐字节相同。

```sh
s=/home/ryan/SiANT_Sim-worktrees/sim
m=/home/ryan/SiANT_Sim
b=build/wave-clean
out=runs/wave-clean
cmake -G Ninja -S . -B "$b" -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$b" --target siant-wave-check --parallel 1
ctest --test-dir "$b" -R '^p6\.wave_overlap$' --output-on-failure
mkdir "$out"
for fmt in w8a8 w4a8; do
    if [ "$fmt" = w8a8 ]; then
        original="$s/runs/norm-w8-5916dcd-01"
        trust=263ce206207f92fe4254ead138b13c45d903a441c07f3749d2a79280a58fb8f5
    else
        original="$s/runs/packed-w4-3560cf7-01"
        trust=9aae4d0edffb567b751295da2f6e4975b6b1c500a7c6648cf4cd2866e01921cb
    fi
    # 复核已冻结的 Full 结果，使用生成当时的 worker 和新构建的检查器
    taskset -c 9 nice -n 14 python3 -B tests/simulator/wave_check.py \
        --engine "$s/build/wave-c00bb81-01/locked/siant-wave-run" \
        --check "$b/bin/siant-wave-check" --trust "$trust" \
        --archive "$s/runs/wave-973ae61-01/$fmt" --original "$original" \
        --baseline "$m/runs/f5277be/timing"
    # 需要完整复算时，在新目录中独立生成两档 Full
    taskset -c 9 nice -n 14 python3 -B tests/simulator/wave.py \
        --manifest "$m/out/models/93efa2f097d5/$fmt/manifest.json" \
        --engine "$b/bin/siant-wave-run" --positions 512 --original "$original" \
        --baseline "$m/runs/f5277be/timing" --output "$out/$fmt"
    cmp "$s/runs/wave-973ae61-01/$fmt/52000000.json" "$out/$fmt/52000000.json"
    cmp "$s/runs/wave-973ae61-01/$fmt/64000000.json" "$out/$fmt/64000000.json"
done
```

原始 W8 输入复用与 W4 packed V2 索引依次为 `933480c590280ca634bb9e29bc9aa2d3f373cf80aebd180e0a23e475581043f3` 和 `0818ad751085fb28af2925bbb363c4f88057df2b2ff69a7a65de52349a19197f`。更换编译环境时 ELF、索引可能变化，应单独比对两档报告。`siant-wave-feedback smollm2 w8a8 paired stream /绝对路径/weights.bin` 沿用逐位置反馈协议，精度也可为 `w4a8`，须由调用方验证映像并在独立空目录运行。

短测对照包在 `build/wave-controls-ba4c83e-01`。其 `SHA256SUMS` 的 SHA-256 为 `c8a1390c98d67a044885ec834865a740e6c7b94963e4b7adb1f99cdf65c82f46`。运行 `python3 -B build/wave-controls-ba4c83e-01/control.py check` 可核对冻结输入和短测摘要，按同目录说明使用 `smoke` 重跑首位置，或使用 `all` 补跑 16 位置选择试验。`hardware_verified` 仍为 `false`。

## D7 双窗调度对命令停等的敏感度

**仅凭 52 和 64 MB/s 两个数据口假设，暂不建议切换正式调度。** 交错能隐藏部分共享服务，但每个 MCU 每位置在 W8 多出 108 帧，在 W4 多出 48 帧。命令链路每批多一次不可重叠的等待，就可能反转两套计划的排序。以下用 `894b23d` 的[独立测试目标](../../tests/simulator/wave_gap.cpp)和[标准库检查器](../../tests/simulator/wave_gap.py)区分两种影响。

- 串行对照仅把 MCU 命令口从 3 改为 2.4 Mbaud。请求与应答分别按 `ceil(完整帧字节数 × 10 × 10⁹ / baud)` 计时，各算一次，不留额外间隙。
- 固定间隙对照保持 3 Mbaud。定义 Δ 为 MCU 成功应答的最后一位到该批可发布完成之间，原模型尚未计入的额外独占等待时间。物理回复已验收并取消超时，再用原时钟的到达事件延迟通知后继。每批只增加一次 Δ。端点隐式 FIFO、显式依赖均须等到发布。其他端点和独立的 DDR 请求仍可推进。Fabric、探测和 RESET 不加这项等待，Host 共享派发仍为 0。Δ 不含串行、指令派发、计算、搬运、WAIT 和排队。不能把整个往返时间、等待前驱的空闲或主控单队列派发时间填入 Δ。

仅编译测试专用的会话和调度器实例。沿用真实 `Exchange`、依赖图、控制口与 DDR 仲裁。对每种速率都从相同的四节点双窗 `paired / stream` 计划出发，W8 基准为 A，W4 基准为 packed V2。每一组以全新 Timing 会话逐位置重放各自冻结的输入。正常运行不注入故障，重试次数设为 0。使用只提供文件长度的占位映像，不重新计算 logits，不选择下一个词。每位置从管道接收请求和成功应答原字节，分别对照对应 Full 摘要。零间隙 3 Mbaud 还要复现逐位置耗时、DDR 忙时、组合计划的关键路径和队列分项。新运行没有修改原 Full 和 C 固件的数值证据。

每位置检查所有显式和隐式前驱的实际放行时刻，保持 MCU 内部服务总时长不变。总额外占用是 MCU 批数乘 Δ。端到端只沿当次仲裁后的最长依赖链逐段核算，使用链内 MCU 批数乘 Δ，并计入链内串行、MCU 本体、控制服务、DDR 服务和各自排队，末尾再加一次 614,700 ns 的 Host 读回。四路等待可以相互重叠，不能把占用总和直接当作延迟。

### 前 16 位置的局部反转

每个精度与速率组合均测试 9 对条件，合计 1,152 个位置和 10,461,312 对工作帧。下表给出两相邻采样点的逐位置差值，正数为组合更快。这里只报告实际采样结果，不假定排队变化连续或全局单调。

| 精度与 MB/s | Δ 较小点 µs | 节省 ns | Δ 较大点 µs | 节省 ns |
| --- | ---: | ---: | ---: | ---: |
| W4 52 | 281 | 35,694 | 282 | −12,306 |
| W4 64 | 288 | 1,349,354 | 289 | −82,966 |
| W8 52 | 358 | 5,454 | 359 | −102,546 |
| W8 64 | 360 | 74,194 | 361 | −33,806 |

W4 的 64 MB/s 档第 0 位置能解释线性估算为何会错。Δ 由 288 增至 289 µs，原计划关键路径上 910 个 MCU 批多付 910,000 ns，但 DDR 排队从 69,015,020 ns 减至 67,632,220 ns，控制口排队另减 1,520 ns。该位置反而缩短 474,320 ns。组合关键路径的 958 个 MCU 批增加 958,000 ns，其余分量不变。两方案差值跳变 1,432,320 ns，其中新增帧的直接差额为 48,000 ns。另在 Δ 由 0 增至 100 µs 时，组合相对基准的优势从 14,963,048 ns 增至 17,485,828 ns。若把排队视为不变，两处都会误判。

### 连续 512 位置的四类对照

每种精度、每档数据口均运行 3 Mbaud 零间隙、2.4 Mbaud 零间隙及 3 Mbaud 下的两个非零间隙。W4 取 250 / 300 µs，W8 取 350 / 400 µs。下表依次为原计划和组合。TTFT 是前五个位置的累计时长，稳态按其后 507 个位置总时长折算，不包含分词或建链。正的节省值表示组合更快。

| 精度与 MB/s | Mbaud | Δ µs | TTFT 秒 | 稳态 token/s | 每位置节省 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| W4 52 | 3 | 0 | 6.877354 → 6.807519 | 0.649218 → 0.655159 | 13.966954 |
| W4 52 | 2.4 | 0 | 7.687931 → 7.633184 | 0.584380 → 0.588143 | 10.949360 |
| W4 52 | 3 | 250 | 8.012638 → 8.005019 | 0.562199 → 0.562681 | 1.523694 |
| W4 52 | 3 | 300 | 8.240138 → 8.244519 | 0.547494 → 0.547232 | −0.876306 |
| W4 64 | 3 | 0 | 6.575025 → 6.500209 | 0.682282 → 0.689319 | 14.963048 |
| W4 64 | 2.4 | 0 | 7.392475 → 7.325875 | 0.610521 → 0.615527 | 13.319999 |
| W4 64 | 3 | 250 | 7.713561 → 7.697709 | 0.586601 → 0.587694 | 3.170314 |
| W4 64 | 3 | 300 | 7.934155 → 7.937209 | 0.571060 → 0.570861 | −0.610966 |
| W8 52 | 3 | 0 | 8.050209 → 7.854646 | 0.563417 → 0.576112 | 39.112714 |
| W8 52 | 2.4 | 0 | 8.870486 → 8.708010 | 0.513419 → 0.522130 | 32.495300 |
| W8 52 | 3 | 350 | 9.743743 → 9.739396 | 0.469595 → 0.469786 | 0.869454 |
| W8 52 | 3 | 400 | 9.985993 → 10.008646 | 0.458670 → 0.457718 | −4.530546 |
| W8 64 | 3 | 0 | 7.409372 → 7.208828 | 0.612543 → 0.627971 | 40.108808 |
| W8 64 | 2.4 | 0 | 8.236522 → 8.062192 | 0.553479 → 0.564370 | 34.865939 |
| W8 64 | 3 | 350 | 9.099352 → 9.093578 | 0.503413 → 0.503706 | 1.154695 |
| W8 64 | 3 | 400 | 9.341599 → 9.362828 | 0.490879 → 0.489858 | −4.245806 |

16 组配对共 16,384 个位置，155,418,624 对工作帧。每组在自身 512 个位置的节省量均一致，前 16 位置全部计时列也与独立短测一致。零间隙时，仅降至 2.4 Mbaud 会使两方案都变慢，仍保留组合优势。3 Mbaud 时，W4 在 250 µs、W8 在 350 µs 仍有优势，在 300 µs 和 400 µs 则分别落后。这两个较高的等待值在两档速率下共计 2,048 次逐位置比较，组合全部落后。其他 6,144 次比较中组合均更快。前述 1 µs 间隔的邻近点只覆盖零基位置 0 至 15。

零基位置 128、256、384 相对前一位置的跳幅在两种方案中一致。3 Mbaud 且 Δ 为零时，52 / 64 MB/s 分别跳增 24.028650 / 23.973210 ms。关键路径上多 30 个 MCU 批，非零间隙时各跳幅相应增加 30Δ。单改为 2.4 Mbaud 时各增加 5.799990 ms。510 到 511 没有再换块，分别只增 0.469890 / 0.414510 ms。以上分解均逐组比对实际时刻。

本次 512 位置实验在 Linux 单核耗时 50 分 31.39 秒，运行峰值常驻 60,048 KiB。22,083,796,992 B 原始双向帧只经管道核对，五份长程 JSON 共 2,057,481 B。档案位于仿真树 `build/wave-gap-final-4edf615-01`。`p16/index.json` 的 SHA-256 为 `be9f7655061b0ab4c5660b8a69fdf1c182e9a3fc492c5392c654efe4d6054088`，`p512/index.json` 为 `230ff4baf79531ce9212893c1565ca5e23261cd32ac9113332d1d121a672ffe1`。两者均绑定当时的 `Release/bin/siant-wave-gap`，SHA-256 为 `a04c69611a77d4861ad5db0a2854892b1151b6cbaece57fa35f5378038fe37ef`。

### 检查与复现边界

`--self-test` 不需要任何模型档案。小夹具中首个 MCU 的应答在 346,768 ns 到齐，Δ 为 300,000 ns，故同端点下一请求和依赖该结果的 Fabric 操作均在 646,768 ns 才可发出。另一 MCU 的应答和共享 DDR 的第二笔服务在此期间完成。500,000 ns 的物理应答时限不会触发重试，改成 346,767 ns 则如期超时。另用 13 份临时报告重新计算文件摘要，漏记或重复记 Δ、把 Δ 计入串行、篡改排队或本体、混用波特率和间隙、缺行、漏算尾步、改来源等均被拒绝。另对长测副本的 127、128、255、256、383、384、510、511 位置分别修改计费项、记录或分块摘要，八项均被拒绝。换用旧版程序、传入错误索引摘要也会拒绝。小夹具通过了 Release 和 ASan、UBSan 检查。

首板应在同一批记录请求与应答首末位、MCU 指令和 MDMA 完成、应答验收与完成通知、下一批就绪及真正发出的时刻。先校时，再按实际帧长、单节点和四节点竞争分别统计。按 H723 手册预热，保留原始重复样本、中位数、P95 及留出轨迹。若仅 UART 存在重新使能时间，而完成通知已能提前放行 Fabric，则与本实验的 Δ 定义不同。若软件只由一个共享线程派发，应另按共享资源建模。时钟、队列和重叠拆分清楚前，不能把表中的反转点作为板卡规格或上线阈值。

```sh
s=/home/ryan/SiANT_Sim-worktrees/sim
b=build/wave-gap-clean
cmake -S . -B "$b" -G Ninja -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$b" --target siant-wave-gap --parallel 1
python3 -B tests/simulator/wave_gap.py --engine "$b/bin/siant-wave-gap" --self-test
for n in 16 512; do
    taskset -c 9 nice -n 14 python3 -B tests/simulator/wave_gap.py \
        --engine "$b/bin/siant-wave-gap" --positions "$n" \
        --norm "$s/runs/norm-w8-5916dcd-01" --packed "$s/runs/packed-w4-3560cf7-01" \
        --wave "$s/runs/wave-973ae61-01" --output "runs/wave-gap-new-$n"
done
```

只复核已归档长测时，以下命令校验来源、参数、原工作进程摘要、时序分项与区间汇总。

```sh
s=/home/ryan/SiANT_Sim-worktrees/sim
old="$s/build/wave-gap-final-4edf615-01"
taskset -c 9 nice -n 14 python3 -B tests/simulator/wave_gap.py \
    --engine "$old/Release/bin/siant-wave-gap" --positions 512 \
    --norm "$s/runs/norm-w8-5916dcd-01" --packed "$s/runs/packed-w4-3560cf7-01" \
    --wave "$s/runs/wave-973ae61-01" --check "$old/p512" \
    --sha256 230ff4baf79531ce9212893c1565ca5e23261cd32ac9113332d1d121a672ffe1
```

复核模式不重跑 512 个位置。要验证每一帧的原字节，须重新运行生成命令。`index.json` 的 `columns` 定义每个 `values` 向量的列顺序，`streams` 为按逻辑批次排列的含 CRC 双向原始工作帧串联摘要，均排除建链。`--check` 严格绑定生成该索引的原始 ELF。检查断言编入的 `__FILE__` 可能包含绝对源码路径，异目录构建即使源码一致，ELF 和索引也可能不同。独立重建时逐字节比较四份报告，再逐字段比对两个索引中除 `engine_sha256` 外的全部内容，分别登记两份 ELF 及其对应的原始索引，不能替换或重签旧索引。

## D7 首板命令停等的离线取样核验

[ack_samples.py](../../tests/simulator/ack_samples.py) 补充 [H723 §5](../STM32H723.md#5-上板标定交付物) 中命令往返到下一批可发之间的取样。原 `trace_audit.py` 校验既定合成轨迹，`wave_gap` 试验给每次成功应答施加假设的 Δ。本入口只检查离线观测的自洽性，不连接硬件、不规定板端日志格式、不生成成本表或调度选择阈值。当前结果只有合成样本。

### 取样与时钟

1. 一份输入对应一轮连续成功工作批次、一组固定条件和一个运行代。先分开单端与多端竞争、帧长、工作负载、缓存、中断、时钟、正式样本和留出轨迹，分别保留原始仪器数据和时钟校正依据。`conditions` 记录板号、硅版本、固件、构建、日期、缓存、中断、名义 `baud`、保守速率上界 `max_baud`、共同单调时基 `clock` 和每个时间标记的最大绝对误差 `error_ns`。使用同一时间原点的非负整数纳秒，误差应含时间量化、校时漂移及观测扰动。跨端点未对齐时不得填写相同 `clock`。
2. `nodes` 为每个 MCU 给出 `endpoint`、`first_seq`、`last_seq`、独立的 `counter` 及 `max_hz`。`rows` 按请求首位升序排列，可交错并发。每行绑定同一 `run`、`source`、`role`，只接收 `attempts=1`。`wire` 保留完整 `request_hex`、`response_hex`，`tx_ns` 和 `rx_ns` 各记从首起始位到最后停止位结束的区间。按 [ISA §2](../ISA.md#2-传输帧) 检查长度、版本、CRC、指令头、运行代、连续序列和成功应答完整内容。实际物理耗时与 8N1 名义串行分列，按 `max_baud` 和时间误差检查不可能的短帧。建链、HALT、重传和故障单列保留，不能删除后拼接为一次连续成功采样。工具不校核指令操作数、内存、完整计划或仪器来源。
3. `device` 可空。需要 DWT 时，在本节点收到完整请求后、开始应答前包围所测操作，记录同一 `counter` 的原始 32 位 `start` 和 `stop`。按模 2³² 求差。考虑相位，在外部处理时间加两倍误差后按 `max_hz` 向上取整所得周期上界必须小于一圈，且差值须大于零、不超过上界。仅给出本地周期，不能把各节点原始 DWT 当作对齐时间，不能将已包含在命令往返内的 CPU、WAIT 或 MDMA 时间再加一次。
4. `host` 与 `wire` 必须同一时基。记收到成功应答末位为 A，`verified_ns` 为验收完成，`published_ns` 为真正对其他批次发布完成的时刻 P。`ack_activity` 在 [A,P) 中依序列出有观测依据的 `[类别,起点,终点]`，`local` 限端点独占的新增处理，`shared` 占用唯一共享主控，`queue` 与 `blocked` 为发布前排队与阻塞。空白自动记 `ack.unknown`。没有特定活动证据时给空数组，不能仅因串口空闲就标 `local`。
5. 记同端点下一请求首位为 N。在这条**下一请求**的 `host` 中，`parents` 列出采样内其他 MCU 前驱的 `[endpoint,seq]`，`external_ready_ns` 记录其余前驱含 Fabric 和输入的最晚就绪，`port_ready_ns` 为端口重启后持续就绪的时刻。`backpressure_ns` 逐段列出 [A,N) 内发送受阻的实际半开区间，允许中途解除再阻塞。`dispatch_ns` 依次为可派发批次入队、共享主控开始、服务结束，入队必须晚于或等于本端 P 及所有前驱发布。单次派发服务须连续且与所有端点的共享服务互斥。空反压数组与时间零须有明确无阻塞或已就绪的依据。取样缺门控证据、端口多次重新初始化或多线程派发时不能套用此简化口径。

### 如何读报告

- 每个后继的 `after_previous.partition_ns` 对 [A,N) 取所有边界切片，同时存在的原因用 `+` 并列。只有这些互斥切片相加才等于 `gap_ns`。`publication_ns` 单独计算 P−A。`local_only_ns` 只累计明确的本地活动中未被前驱、端口或反压覆盖的片段，`local_overlap_ns` 是余下的有标记本地片段。它们不能直接给出消除某个环节后的端到端节省，排队或仲裁可能改变。`ack.unknown` 存在时保留已观测部分，若 A 与 P 同刻但时标误差非零，也标为未分辨。这两类过渡不给本地独占总量的区间，不参与本地分位数。
- `host_queue_busy_ns` 由入队等待与实际共享服务区间求交，未解释部分另记 `host_queue_unattributed_ns`。等待其他前驱后到入队之间的空白为 `admission_unknown`。`first_eligible_ns` 与 `stable_eligible_ns` 分别给出第一次可发、持续可发的时刻，`ready_idle_ns` 累加已可发却未发出的时间，扣除中途新增的反压。不要把整段排队或重新使能费用回填到前述 Δ。
- 物理间隙和发布间隙按两端时间误差给出保守区间。本地独占量另按活动片段和反压片段各两个边界、最晚前驱与端口合并的一个边界累计误差上限，再受本地总时长和发布间隙约束。`groups` 按端点及前后指令条数分组，取每端点去掉 `discard_per_endpoint` 次过渡后的样本，`median_twice` 除以 2 得中位数，P95 取升序第 ⌈0.95n⌉ 项。按手册建议每个固定点先预热 10 次，再取至少 100 次有效过渡，检查每项 `samples`。全无有效本地标记的指标为 `null`。
- `synthetic` 与 `unverified_capture`、`characterization` 与 `holdout` 不得混入同一输入。`capture_sha256` 绑定原始文件字节，`--check` 从该文件重算并逐字节比较报告。标签与散列不证明物理来源或留出独立性，须另存采集链和分组依据。`fit_eligible` 与 `hardware_verified` 恒为假。

### Linux 复核

```sh
python3 -B tests/simulator/ack_samples_test.py
d=$(mktemp -d)
python3 -B tests/simulator/ack_samples.py --example "$d/sample.json"
python3 -B tests/simulator/ack_samples.py --input "$d/sample.json" --output "$d/report.json"
python3 -B tests/simulator/ack_samples.py --input "$d/sample.json" --check "$d/report.json"
```

示例与报告均只写新文件。两端点的线间隙同为 100 µs，发布同为 60 µs。端点 0 暴露的本地处理为 60 µs，后续主控派发 40 µs。端点 1 的 60 µs 本地处理全与其他前驱、端口或反压重合，另有 10 µs 主控排队、20 µs 派发和 10 µs 可发空闲。排队的 10 µs 恰好由端点 0 服务覆盖，同时仍有反压，只计一次。

合成输入 3,236 B，SHA-256 为 `c3dc90ecef0e8f64d0e90d3382e61e481ca1a5b4a223c82e8e6b240017b3b69f`。报告 4,225 B，SHA-256 为 `8c8db4f6c098529375b16fc636679240fc7ed4d5f1a2919bd06e13bcdf2eb8e2`。普通及 `-O` 模式各通过 11 项测试，含 250 条短时间线逐纳秒复算、10 次预热后 100 次合成过渡、DWT 回绕与相位、16 条指令、重复反压、零间隙、部分证据、共享服务冲突、报文与文件篡改。未执行新的模型长测。

## 启动失败轨迹和截止时刻

修正前，Tiny 和外部 decoder 的探测超时只导出批次摘要，丢失实际已经开始的 CPU 与命令口服务。P1、P2 则把仍在进行的服务写到未来的预定终点。修正后，P1 至 P5 都只计到停止时刻。原始 `events.jsonl` 的服务开始记录保留 `scheduled_end_ns` 与 `incomplete=true`，`end_ns` 为观察到的终点。Chrome 只给正时长的区间，同刻刚获得服务的零时长事件保留在原始日志。CPU 预定周期与帧长保留原值，只有确实执行完的指令才记入 `instructions`。`response_hex` 只在验收完成后可用。

探测或 RESET 失败只归档失败的那一笔，从本笔起点算，不把前面成功的握手混入工作负荷。批号与序号均为 0，没有模型位置、KV 或逻辑批次提交。若外部 decoder 的 `submitted_batches` 为 1 而 `batch_count` 为 0，前者是实际已开始的握手，后者是模型计划批数。成功运行仍排除所有握手。以下为无重试的合成探测，不是实板计时。

|截止 ns|正在进行的服务|CPU 已用 ns|UART 已用 ns|控制口已用 ns|请求、应答、已完成指令|
|---:|---|---:|---:|---:|---|
|1|请求发出中|0|1|0|1、0、0|
|173334|刚开始 REPORT 派发|0|173334|0|1、0、0|
|173400|REPORT 派发中|66|173334|0|1、0、0|
|173434|刚开始发送应答|100|173334|0|1、1、1|
|200000|应答未到齐|100|199900|0|1、1、1|
|400000|仅本例将 `control.setup_ns` 改到 450000，Fabric 的首个请求发出中|0|0|400000|1、0、0|

Linux GCC 11.4 Release 定向复核 7 项 CTest，另以正式 W8A8 映像只跑启动失败，未执行任何模型位置。P1、P2 和 Tiny Dense 单位置 `prompt_ids=[2]`、无强制前缀与采样的三种模式共 9 套成功输出，去掉 `wall_time_ns` 后与修正前一致，虚拟耗时依次为 346830、1140673、48947243 ns。复核命令在已建好的 Release 目录对应源码根执行。

```sh
b=build/release
ctest --test-dir "$b" --output-on-failure -R '^(p1\.(fill|replay)|p2\.gemv|p3\.interruption|p4\.language_(zero|invalid)|p5\.decoder_config)$'
python3 -B tests/simulator/decoder.py "$b/bin/siant-sim" configs/experiments \
    out/models/93efa2f097d5 Decoder.handshake
```

## 外部 decoder 流的完整性与超时上界

曾在 `timeout_ns=18446744073709551615` 时复现配置错误。首批以外的计时器从请求首位开始，首位时刻加超时预算超出 64 位范围，原生进程在写出模型头后报错。原来的 `validation.json` 此时只含 `{"steps":[`。修复后，批次、轨迹和校验报告先在本次输出目录下的私有临时子目录中流式写入。只有原生尾记录、退出状态和文件写入都完成后，才逐文件发布，`result.json` 最后出现。正常终结的 TIMEOUT 仍保留完整失败轨迹。

- 在支持硬链接的 Linux 文件系统上，发布同一目录树中的已关闭文件，无须另复制整份账本。正式路径若已存在则拒绝覆盖。发布是逐文件的，不能把整个目录当作一次原子操作。只有看到完整的结果文件才能读取归档。正常异常退出清理临时子目录，强制杀死进程或掉电仍可能留下 `.decoder-*`，不要把它当成完整实验。
- 输入不合法或模拟时钟溢出保留清单和 `CONFIG` 诊断。缺少原生结尾或截断的 JSON 即使子进程退出 0 也报 `INTERNAL`，不发布半截校验文件。无模型短测试额外覆盖中途抛错及其他写入者先占目标文件，已有内容逐字节不变。

四节点 lab-4、W8A8、paired、Timing、`prompt_ids=[504]`、`forced_ids=[]`、`max_new_tokens=0`、无重传。以 `2^60` ns 正常预算从原始账本实取最后一次命令首位时间 1,504,669,414 ns。该单位置的最大可用预算为 `2^64−1−1504669414=18446744072204882201` ns。正常预算与这个上界均用时 1,505,306,554 ns，共 9,586 批，账本 14,418,343 B，SHA-256 均为 `9ad3a9e3c7a404dc05e1c54d3153e338197e31e86467fce2ec45b505f18d47bf`，与修复前一致。此界仅适用于该计划。

0、2⁶⁴、2⁶⁴−1、上界加 1 均被拒绝。保留上述上界、再输入第二位置 3575 时，第一位置已输出，第二位置才出现溢出，也只留下两份可读取的诊断文件。Linux 复核通过独立配置测试和三项使用已核验映像的短测试，真实模型只执行固定位置 Timing 或启动探测，未运行新的长测。

```sh
b=build/release
ctest --test-dir "$b" --output-on-failure -R '^p5\.decoder_config$'
python3 -B tests/simulator/decoder.py "$b/bin/siant-sim" configs/experiments \
    out/models/93efa2f097d5 Decoder.truncated_native Decoder.timeout_boundary Decoder.handshake
```

### P5 普通取消时回收原生进程和临时数据

在 `5561cfc` 的 Linux 命令行中，只给本次新建的 `siant-sim` 进程发送 SIGTERM，原生写端收到 SIGPIPE 后由测试子收割器回收，`.decoder-*` 留下 165,898 B。该字节数随中断时刻变化。同一 W8A8、paired、单位置 504、Timing、全账本及轨迹的隔离复测中，修复后由 CLI 回收自己的直接子进程，输出目录剩余 0 文件、0 B，父进程观察到的 CLI 返回值仍为 −15。

POSIX 主线程只在默认 SIGTERM 策略下暂时处理本次取消。创建子进程期间先记下请求，拿到 `Popen` 对象后才能中止它。读取期间可直接中断，按已有子进程句柄终止并等待，清理阶段的重复请求不打断回收。最后恢复默认策略并向自身重新递送 SIGTERM。程序不扫描进程、不使用保存的 PID、进程组或其他输出目录。已进入正式文件发布阶段时允许完成本批已关闭文件的发布。继承的忽略或自定义信号策略保持原状。SIGKILL、掉电以及自行修改信号策略的宿主不在此保证内。

`p5.decoder_config` 无需权重。Linux 子进程夹具覆盖启动前、创建中、读取中并再次取消、退出后发布前、正常退出、自定义处理和忽略策略，逐项核对退出状态、子进程回收、临时目录、完整结果和既有文件。`ctest --test-dir build/release -R '^p5\.decoder_config$' --repeat until-fail:3 --output-on-failure` 连续三轮通过。上文同一 W8A8 单位置正常复测的 9,586 批账本与归一化结果摘要均未变。

## P5 真实投影的端点量化观测

`BUILD_TESTING=ON` 时可构建 `siant-quant-probe`。它在软件模拟器中跟踪首位置的两组量化原语，沿用现有 C++ 端点、帧协议、内存有效区和算子。没有接入实板或 M7 固件，也不提供实测耗时。

1. 在原版四节点 `paired`、`stream`、每节点两扇 64 KiB 窗口、`tile_rows=block=128` 的配置下，以 token 504 执行一个完整 SmolLM2-135M Full 位置。事务明细保存在内存，关闭事件日志。探测和复位同时校对新建的另一组端点，重放 DDR 只从执行前的只读对象取得种子，全部可写对象从无效状态开始。
2. 取原计划中从嵌入至第 0 层结束的工作批，验证其编号顺序满足前驱，然后逐批推进同一事件引擎。每批核对完整请求和应答字节，拒绝重传、未排空的事件或窗口。重放仅用于观测数值，批间串行化不代表原并发时序。重放提交的 `q/q_rope/k/v/heads/h/x` 逐位核对原 Full 检查点。
3. 在 QUANTIZE 完成时读取实际激活、I8 码和动态尺度。每张矩阵的四个节点均须执行一次整行量化并得到相同字节。每个 GEMV 完成后、原地 DEQUANTIZE 开始写回前读取 I32，随后另读 F32，按行核对载入权重及尺度和最终 STORE、FLUSH 后的 DDR。W4 路径还核对 UNPACK4 指令和解包缓冲。采样行同时保存压缩或原始存储字节与 GEMV 所用的 I8 字节。
4. `siant-quant-probe-1` 的十六进制串按内存字节顺序，小端，包含全部动态激活和第 0 层两组投影的全部输出行。节点、全局行号和批内指令号从 0 起，工作批号从 1 起。Q 矩阵样本行为 0、112、113、143、144、575，down 矩阵为 0、41、42、125、126、143、144、575。此范围不代表其他层、输入或整个词表均已做原语级交叉验证。

两精度各有 9,586 个工作批，另有 16 个探测和复位帧。各重放首层 304 个工作批，统计均不含握手。每精度共 24 次 GEMV，1,152 个 I32 点积。以下是 Linux GCC 11.4 Release 运行记录，U 列是动态尺度的四个小端原始字节。

| 精度 | 第 0 层 | 每节点分行 | U | I32 最小值 | I32 最大值 |
|---|---|---|---|---:|---:|
| W8A8 | Q | 113+31 | `3e1b873b` | −72,571 | 73,629 |
| W8A8 | down | 42+42+42+18 | `adf2c73c` | −54,172 | 42,430 |
| W4A8 | Q | 113+31 | `3e1b873b` | −4,014 | 4,045 |
| W4A8 | down | 42+42+42+18 | `130afc3c` | −2,658 | 2,157 |

Linux GCC 11.4 Release 和 Debug 加 ASan、UBSan 两套构建中，定向 CTest 各通过 1/1，两套真实映像的输出在两种构建间分别逐字节相同。测试使用 Tiny Dense 和 Tiny Zero 的两种精度，构造每节点 3+3+2 行的小块，覆盖同批双 GEMV、尾块、全零激活、解包与截断文件拒绝。本次未重跑全套 CTest 或 512 位置归档。

以下命令在仓库根运行。CTest 无需权重。后续两条真实样本须先校验映像清单，原生测试程序本身只检查路径和模型长度。命令在管道中传递观测数据，不写新账本。

```bash
set -eo pipefail
b=build/projection-check
cmake -S . -B "$b" -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON
cmake --build "$b" --target siant-quant-probe --parallel 1
ctest --test-dir "$b" --no-tests=error --output-on-failure -R '^p5\.quant_probe$'
models="$(realpath out/models/93efa2f097d5)"
for p in w8a8 w4a8; do
    python3 -IBS -c 'import sys; sys.path.insert(0,"tools/models"); from siant_image import load_manifest; sys.exit(load_manifest(sys.argv[1], verify_image=True)["precision"] != sys.argv[2])' "$models/$p/manifest.json" "$p"
    "$b/bin/siant-quant-probe" smollm2 "$p" "$models/$p/weights.bin" | sha256sum
done
```

整行 JSON 含末尾 LF。W8A8 为 114,471 B，SHA-256 为 `474ac96c2d87b65ea7d26cd9684aa64fa5e1c36e00d3a9f90d1aaa79b6c92c0a`。W4A8 为 98,727 B，SHA-256 为 `b925678df74b3e43d1977a5833b1dd9d308dcd630d0829ee42bdf1f33dd2a332`。

## P5 第 0 层因果注意力的端点观测

`siant-attention-probe` 是单独的 C++ 测试目标。基础 W8A8 和 W4A8 各使用已归档的 512 个输入词元，按精度对应到 `runs/f5277be/timing/sources/canonical-<precision>-paired.json`。归档只提供输入 ID 和身份核对资料，不提供缓存、状态或预期向量。端点从空缓存开始，使用原始量化映像和现有 v0.1 原语。

每个位置用 `plan_step` 生成标准四节点 `paired`、`stream`、双窗口计划，截取从嵌入到第 0 层所有注意力头写回完成的依赖闭合前缀，在输出投影之前停止。八个端点只探测、复位一次。后续位置继承实际提交的序号与窗口代次，重新作废临时区，保留此前已发布的 KV。每步校对 KV 所有者、写入位置、读取范围、FIRST、缩放值与头映射，并由 `run_cluster`、`finish_cluster` 执行图验证、请求应答及排空检查。跳过的帧不计入序号或代次，因此不能直接拿这段连续帧流与完整模型的连续帧流核对。

- 每步保存第 0 层旋转前的 K、已提交到缓存的旋转后 K、V 和该位置的旋转表。对每个实际的注意力工作批，在应答到达且同端点下一批尚未启动时，核对局部 Q、K、V 和旋转表。末块的 ATT_END 只读状态，仍能从内存取到 ATT_STEP 写入的 `[m,s,z]`。
- 零基位置 1、127、128、511 分别覆盖历史长度 2、128、129、512。每个位置额外导出旋转前后 Q、所有块的 9 头在线状态和最终 9 头输出。每个 KV 头服务 3 个连续查询头，头维 64，每块最多 128 行。JSON 中 `first` 为零基历史行，`fresh` 表示 FIRST，`batch` 是本位置一基工作批号，`instruction` 和 `end_instruction` 为批内零基记录号。非末块的结束记录号为空。F32 以小端原始字节的十六进制串表示。
- 两套均实跑 512 个首层片段。四段各 128 个位置，每位置依次为 132、141、150、159 批，合计每精度 74,496 个工作批、11,520 条 ATT_STEP 和 4,608 条 ATT_END。仅选中的四个位置导出 72 个头状态和 36 个头输出。未执行输出投影、后续子层或 logits 采样。本项不能证明全部 30 层、独立生成、整模型时序或实板性能。

Linux GCC 11.4 Release 下两项定向 CTest 均通过，另以 Debug 加 ASan、UBSan 通过 `p5.attention_probe`。无权重测试用 Tiny Dense 和 Tiny Zero 独立核对分半旋转、FP64 直接 Softmax、每块状态和最终归一化，拒绝非法 ID、缺失换行、超长或短输入。只替换位置 5 的词元，位置 0–4 不变。位置 15 的查询和首块状态不变，从覆盖位置 5 的第二块起出现差异并影响输出。重新构建的旧 `siant-quant-probe` 和原 Release ELF 逐字节一致。

### 复验与输出摘要

从仓库根运行下列命令，原生目标从标准输入读取每行一个十进制词元，要求每行以 LF 结束。外层先校验映像和冻结输入。输出仅经管道计算摘要，无须保存全量 JSON。

```bash
set -eo pipefail
b=build/attention-check
cmake -S . -B "$b" -G Ninja -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$b" --parallel 1 --target siant-attention-probe siant-quant-probe
ctest --test-dir "$b" --no-tests=error --output-on-failure -R '^p5\.(attention|quant)_probe$'
models="$(realpath out/models/93efa2f097d5)"
sources=runs/f5277be/timing/sources
for p in w8a8 w4a8; do
    python3 -IBS - "$sources" "$models/$p" "$p" <<'PY' | "$b/bin/siant-attention-probe" smollm2 "$p" "$models/$p/weights.bin" | sha256sum
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, "tools/models")
from siant_image import load_manifest
source, image, precision = sys.argv[1:]
def read(name, expected):
    data = (Path(source) / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(name)
    return json.loads(data)
plan = read("plans.json", "2797ba59470d69fab3128b5a2cb789984bd0b5ec00b663ed1a4c4dac9d323cd6")
key = "canonical-" + precision + "-paired"
case = plan["cases"][key]
host = read(key + ".json", case["vintage_host_sha256"])["host"]
spec = load_manifest(Path(image) / "manifest.json", verify_image=True)
if spec["precision"] != precision or not spec["image"]["sha256"] == case["image_sha256"] == host["image_sha256"]:
    raise ValueError("image mismatch")
for token in host["input_ids"]:
    print(token)
PY
done
```

| 精度 | 原始标准输出字节数，含 LF | SHA-256 |
|---|---:|---|
| W8A8 | 2,775,635 | `9941f389d1d3f2d1a5770666012792b3a860b60a6424629fecfb0724dcaccd3c` |
| W4A8 | 2,775,676 | `4f743de3e3b75020871a7c81a946aebaf22a9bdbe5922ab2c800bfc42b471edf` |

### 第 0 层的全部 512 个查询位置

`siant-attention-all-probe` 将同一个测试源文件编译为第二个独立目标。编译开关只改变输出名称和观测位置的筛选，未改变原生计划、原语、状态读取、参数和词元输入。它使用 `siant-attention-all-probe-1`，按位置 0 到 511 输出完整的 `selections`。输入仍取自上述按精度冻结的真实轨迹。计算范围仍止于第 0 层头输出，不能据此判断第 0 层输出投影、后续层、完整生成、固件或实板表现。

每个精度执行 74,496 个工作批。位置 p 从第 0 块起按时间顺序覆盖第 0 到第 p 行，最后一块长度为 `1 + p % 128`，第 0 块独占 FIRST。全程有 1,280 个查询块，9 个查询头各自保留 66 个 F32 的状态，合计 11,520 份 ATT_STEP 结果。每个位置有 9 份各 64 个 F32 的 ATT_END 结果，合计 4,608 份。逐块核对首行、长度、头到 KV 组和 MCU 的映射、批号及批内记录号，并核对末状态归一化后输出的全部原始字节。

| 精度 | 整份 JSON 含 LF，字节数 | 标准输出 SHA-256 |
|---|---:|---|
| W8A8 | 16,909,919 | `8943acfd9caef4b8fc323c2426569512095feefd43a1e2878cbdffe14d2c0aa7` |
| W4A8 | 16,909,960 | `259b0207297da312d571bfe2ac98ea9071120f2d460c33eaa1418efa80a5217c` |

将 `states_f32le` 按位置、块、查询头顺序解码串联。将 `heads_f32le` 按位置、查询头顺序解码串联。两类摘要分别只覆盖对应的小端原始字节。

| 精度 | ATT_STEP SHA-256 | ATT_END SHA-256 |
|---|---|---|
| W8A8 | `a89973295ea5863e30a9e807c86132ed297fc5257870bb096e90efcebbc98e59` | `adb97ec3762ac5f6b9368048698fab980b2fd4e418fbd7fc1acba7a7a6351f6f` |
| W4A8 | `276050d258e2d6425141eecc7b72cdab4152c7646f53def799407ea0699de021` | `8ef956012716c15dacca31d5709fc4107e16af119145f67402c7496ea2073e6a` |

从完整输出中仅保留位置 1、127、128、511，换回原 schema 后按原字段顺序紧凑序列化并加 LF，两个 SHA-256 分别与上节四点版本一致。Linux GCC 11.4 Release 下重建的原 `siant-attention-probe` 与 `e1db935` 的 ELF 逐字节相同，SHA-256 为 `bb11d67ff6aa6e9d9db5b28f9cccdbc243db216521a84e3d2d8f657539a83a31`。全输出仅通过管道进入内存。

两种精度的 Tiny Dense 与 Tiny Zero 都按所有 16 个位置核对直接 Softmax、旋转结果和每块状态。Tiny Dense 另在位置 0、3、4、7、8、11、12、15 分别替换单个词元。该位置之前的所有已完成查询和缓存值保持不变。后续查询的 Q、K、V 在第 0 层也不变，但同一历史中含该词元的块状态应变化。首块到变更块之前的状态不受影响。以上对照只适用于第 0 层。

Linux Release 与 Debug 加 ASan、UBSan 两套构建中，以下两项 CTest 均通过 2/2。沿用上节的 CMake 配置与映像校核命令，将实际执行的程序名改为 `siant-attention-all-probe` 即可复算两份完整输出的 SHA-256。小测试不需要模型文件。

```bash
b=build/attention-check
cmake --build "$b" --target siant-attention-all-probe --parallel 1
ctest --test-dir "$b" --no-tests=error --output-on-failure -R '^p5\.attention(_all)?_probe$'
```

## P7 标定报告的跨版本装配

原 `fit.py` 对 `configs/calibration/synthetic.json` 生成 9 组共 74 个观测的报告，其中 27 个为留出样本。Python 3.12.13 和 3.13.12 的浮点 `sum` 使 `data`、`op-45-1` 两组留出 MAPE 比 Python 3.10.12 高一个 binary64 末位，因而不能跨版本装配已有证据。拟合系数和逐样本残差没有变化。

现在沿用每个训练组或留出组内按样本 ID 排序的顺序，从正零开始逐一累加绝对误差除以观测值所得的比率，最后除以该集合样本数。分母取记录中的 `observed`，这里的来源为合成样本。三版生成的 `calibration.json` 均与原 3.10 报告逐字节相同，SHA-256 为 `14ff2312d02427124c4617d40119acf6d543169d252b3c9b0dfe6178f2009afe`。Linux Release 的 `p7.calibration` 在三版各通过 1/1。三种生成端与三种装配端交叉组合全部通过，输出的 `hardware.json`、`profile.json` 和 `overlay.json` 也分别与原 3.10 装配结果字节一致。

`attach.py` 仍用原始观测重算并严格比较。仅将上述任一组 MAPE 增加一个末位，三版均拒绝且不发布目录。本例修复前由 3.12 或 3.13 生成的报告也均按原规则拒绝。遇到这类不兼容的旧报告，请保留原件，核验原始观测来源后，用修订后的拟合器从原始观测生成到新目录，再装配到另一个新目录。不要手改旧 JSON 或仅替换散列。

以下命令在仓库根运行，临时目录自动回收。解释器路径可按环境替换。

```bash
python3 -B - python3.10 python3.12 python3.13 <<'PY'
from pathlib import Path
import hashlib, subprocess, sys, tempfile
interpreters = sys.argv[1:]
source = "configs/calibration/synthetic.json"
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for i, py in enumerate(interpreters):
        fit = root / f"fit-{i}"
        subprocess.run([py, "-B", "tools/calibration/fit.py", "--observations", source,
                        "--output", fit], check=True)
        expected = "14ff2312d02427124c4617d40119acf6d543169d252b3c9b0dfe6178f2009afe"
        if hashlib.sha256((fit / "calibration.json").read_bytes()).hexdigest() != expected:
            raise ValueError("unexpected calibration")
        for j, reader in enumerate(interpreters):
            out = root / f"overlay-{i}-{j}"
            subprocess.run([reader, "-B", "tools/calibration/attach.py", "--observations", source,
                            "--base", "configs/hardware/lab-4.json", "--evidence", fit,
                            "--output", out], check=True)
            for name in ("hardware.json", "profile.json", "overlay.json"):
                if (out / name).read_bytes() != (root / "overlay-0-0" / name).read_bytes():
                    raise ValueError(name)
PY
```

### P7 链路纳秒取整与独立留出

`tools/calibration/fit.py` 拟合链路时，连续斜率换算出的带宽可能偏离所有合法的整数解。旧搜索仅检查将连续中心取最接近整数后左右各 4 B/s 的邻域，恰逢半整数时取偶数。下表用纯合成服务时长复现。每组长度按未换向、换向各采一次，启动开销 2,000 ns，换向另加 500 ns。训练和留出都按 `ceil(bytes × 10⁹ / bandwidth_Bps)` 计传输，独立留出长度 65,536 B。误差为预测减观测。

|合成带宽 B/s|训练长度 B|原拟合 B/s|零训练误差带宽个数|修订后 B/s|留出误差变化 ns|
|---:|---|---:|---:|---:|---:|
|64,000,000|32、64、2,048、4,095|63,999,422|1,376|63,999,374|+9 → +10|
|52,000,000|32、64、4,095、8,192|51,999,991|153|52,000,000|0 → 0|
|16,250,000|32、64、4,095、4,097|16,250,013|5|16,250,004|−3 → −1|

三组训练残差平方和均由 2 ns² 降至 0。第一组有两个不相连的可行带宽区间，所选模型的启动开销为 1,999 ns。将留出值换成该模型预测的值，训练选择保持不变。零训练误差不能证明唯一物理带宽，也不保证留出更准确。

补充搜索仅在原解有训练残差或开销越界时执行，保留原有双组各两种不同长度、正斜率和连续中心位于 1 到 2³²−1 B/s 的要求。对每组训练数据，以最短、最长长度 `x₀、x₁` 及其时长求直线截距，检查向下取整及两侧相邻整数。若可精确解释观测，传输取整误差 `eᵢ` 在 [0,1) ns，直线截距减去真实截距等于 `(1+r)e₀−r e₁`，其中 `r=x₀/(x₁−x₀)`。两组均满足 `x₁≥2x₀` 时，这三个整数覆盖所有可行截距。跨度更窄时只补候选，例如 320 MB/s、128/129/136/137 B 的样本仍保留非零残差。

扣去候选截距后的每个正整数时长 `t` 都要求 `(t−1)B < bytes × 10⁹ ≤ tB`，其中 `B` 为带宽。分别求出两组整数带宽交集后，要求未换向截距和两组截距差各为非负 32 位整数。最多 9 对区间，每对考察最接近连续中心的两个整数，训练样本数为 n 时增加 O(n) 运算和常量候选空间。只有合法且训练残差为零的候选可替换旧解，按距连续中心的绝对差、启动开销、换向开销、带宽依次升序选取。没有找到这样的候选就保留原拟合及越界检查。训练候选、排序和决定均看不到留出数据。

`tests/simulator/link_trace.py` 的 `RoundedLinks` 用 `trace_audit.compatible_rates` 逐个枚举带宽独立复核小范围多解，另测不同长度组、单组缺失、1 ns、32 位上限、不可行换向、同长度带噪、窄跨度、留出盲测及分组重叠。可在已构建的 Release 目录运行以下命令。

```bash
python3 -B tests/simulator/link_trace.py "$BUILD/bin/siant-link-trace" RoundedLinks
ctest --test-dir "$BUILD" --output-on-failure -R '^p7\.(calibration|link_trace)$'
```

原标准 74 条合成观测单独复验。Python 3.10、3.12、3.13 从空目录重建，拟合和装配各三份文件均与 `runs/9d2cb89/{calibration,scenario}` 逐字节一致，`calibration.json` 保持前述 SHA-256。独立复算 47 条训练、27 条留出的预测与分组误差，Tiny 的虚拟时长保持 271,881,685 ns。38 个既有合成轨迹场景的 `audit.json` 保持 `cf5343a161e774a02fcfa8ecb046e5ac5c0708fded61d71d3fcd1349634629a6`，数据和 DDR 的读写服务训练与留出最大误差均为 0 ns。这些轨迹仅用于离线核对，不能证明实板性能。若其他历史观测触发了本次修复，旧证据仍由原版本复核，修订版须从原始观测在新目录重新拟合与装配。

### P7 训练整数解和留出预测边界

`tools/calibration/link_ambiguity.py` 只读原始观测和用同一份观测经当前 `fit.py` 生成的 `calibration.json`。先按字节重算报告，拒绝来源不一致或改动过的报告。验证对象限于这两个输入，`attach.py` 仍负责整套装配证据。诊断从标准输出返回 `siant-link-ambiguity-v1` JSON，不写入拟合目录，也不参与模型选择。Python 入口是 `diagnose(observations: bytes, report: bytes)`，将 `tools/calibration` 加入搜索路径后可直接导入。

```bash
python3 -B tools/calibration/link_ambiguity.py --observations configs/calibration/synthetic.json \
    --report runs/9d2cb89/calibration/calibration.json
python3 -B tests/simulator/test_link_ambiguity.py
```

按实际参与拟合的链路分别处理，未提供链路组时输出空 `links`。服务时长只用整数字节、每秒字节数和整数纳秒。数据口与 DDR 按读写方向变化计换向，Host 与 Fabric 控制口按完整请求与应答帧方向变化计换向。训练、留出都沿用观测中的 `change`，同一链路首笔没有换向费用。带宽取 1 到 2³²−1 B/s，启动、换向费用各取 0 到 2³²−1 ns，遵从标定器约束。

- `exact` 表示能枚举所有精确解且至少有一个。对上节两组训练区间求交并检查截距差。给定带宽后两组截距唯一，所以 `ranges` 互不重叠。每段的 `min_Bps`、`max_Bps` 都可取，附带同段的 `setup_ns`、`turnaround_ns`，`count` 汇总段内所有整数速率。
- `no_exact` 表示穷尽训练约束后没有完全匹配的模型，`count=0`。带噪观测仍可正常拟合。
- `incomplete` 表示至少一组训练长度的最长值不足最短值的两倍，`count=null`。后两种情况均输出空 `ranges`，预测边界和最坏误差为 `null`，保留原拟合的预测。两组均须满足原拟合器的尺寸和斜率约束。

先确定所有训练解，再按样本 ID 展示 `holdout`。固定截距时，传输时长随带宽增加而不增。对每段两个端点按原公式取整后求全局最小、最大预测，`min_ns` 与 `max_ns` 均可达，二者之间可能有缺口。每条的 `worst_abs_error_ns` 取观测到两个端点的最远距离，组内同名字段取所有留出样本的最大值。`predicted_ns` 始终是原拟合选点的预测。计算量与样本数成正比，无须逐一枚举数十万种速率。

原 74 条合成样本的 control、data、ddr 分别有 39,063、9,766、244,140 组精确参数。各条 80 B、256 B 留出预测上下界重合，最坏绝对误差均为 6 ns。Python 3.10、3.12、3.13 的诊断输出 SHA-256 均为 `dc3e0e6a113a74485c9f2fd890fba79a734a3d1808b45ea5d1b0cd0a4da155e7`。

上节 64 MB/s 反例的两段可行带宽为 63,998,375 至 63,999,374 B/s 和 64,000,000 至 64,000,375 B/s，启动分别为 1,999 和 2,000 ns，换向均为 500 ns。65,536 B 同向留出预测的两端为 1,025,995 和 1,026,026 ns，区间内 1,026,005 ns 不可达。原选点预测 1,026,010 ns，观测 1,026,000 ns，最坏绝对误差 26 ns。换向时各预测和观测均增加 500 ns。下面的合成复现不依赖归档，临时文件自动清理。

```bash
python3 -B - <<'PY'
from pathlib import Path
import sys, tempfile, subprocess,json
sys.path.insert(0, "tests/simulator")
from test_link_ambiguity import rows, observations
with tempfile.TemporaryDirectory() as tmp:
    raw, out = Path(tmp)/"input.json", Path(tmp)/"fit"
    raw.write_bytes(observations(rows((32,64,2048,4095))+rows((65536,), split="holdout")))
    cli = [sys.executable, "-B"]
    subprocess.run(cli+["tools/calibration/fit.py", "--observations", raw, "--output", out], check=True)
    output = subprocess.check_output(cli+["tools/calibration/link_ambiguity.py", "--observations",
                                         raw, "--report", out/"calibration.json"])
    print(json.loads(output)["links"]["data"])
PY
```

## D5 从词元嵌入到第 0 层末残差

`siant-layer0-probe` 是独立测试程序。它使用与全位置注意力核对相同的两套基础映像和各自的固定 512 词元输入。每个位置调用原 `plan_step`，保留从嵌入到第 0 层最后一次残差 FLUSH 的前缀。检查该 FLUSH 和未执行的第 1 层第一个 PREFETCH 指向同一段 `model.layers.0.x`。只推进已执行批次的端点序号、窗口代次和 KV，检查第 0 层历史已完整提交，第 1 层对应位置尚不可读。

四节点使用 `paired`、`stream` 和每节点双窗口。MCU 0 上的一个工作批顺序执行 SILU、MUL、STORE，批内记录号分别为 0、1、2。SILU 和 MUL 原地写入同一个 X。程序先检查图上的全部前驱与后继，拒绝跨该批仍有独立工作的情形。前后两部分仍由 `run_cluster` 驱动，在中间完整保留该批原有的三条指令，逐事件推进原 `Exchange`。先读出 SILU 完成时的 X，再读取 MUL 的结果，并与 FLUSH 后 DDR 中的 `product` 逐字节比较。其余观测取自已提交的 DDR。分段执行不合并时钟，不提供性能结论。

SmolLM2 每个精度按位置分四段，工作批总数 162,560。批号为本位置一基编号，包含 MCU 与 Fabric，启动帧不计入。

| 零基位置 | 每位置工作批 | SILU 所在批 |
|---|---:|---:|
| 0–127 | 304 | 249 |
| 128–255 | 313 | 258 |
| 256–383 | 322 | 267 |
| 384–511 | 331 | 276 |

`siant-layer0-probe-1` 每个位置输出 11 个小端 F32 原始字节向量。每字段的名称以 `_f32le` 结尾。下表宽度只适用于 SmolLM2-135M。

| 数组 | 字段 | 每向量元素数 |
|---|---|---:|
| `rows` | `heads`、`h`、`x` | 576 |
| `selections` | `embedding`、`o`、`post_norm`、`down` | 576 |
| `selections` | `gate`、`up`、`silu`、`product` | 1,536 |

Linux GCC 11.4 Release 实跑时，每个精度 `heads` 的 1,179,648 个原始字节分别与前次 `siant-attention-all-probe` 的 ATT_END 结果摘要吻合。仿真侧另按 binary32 逐元素校对嵌入与 O 的加法、SiLU 与 up 的乘法、h 与 down 的加法。数值线独立参考对每个精度的 5,210,112 项均得到相同原始位。原始 JSON 经内存管道处理，只记录聚合及边界摘要。下表中的 x 摘要按位置从 0 到 511 直接拼接各位置的 576 个小端 F32 原始值后计算。

| 精度 | 整份 JSON 含 LF，字节数 | 标准输出 SHA-256 | 末残差 x 全位置 SHA-256 |
|---|---:|---|---|
| W8A8 | 41,808,101 | `509364a18092aa9e38b8858afaa45de9f513a6eee35cc0edeea47f1990f3ea24` | `e284c267a97fc75069fb741cfb7de937b06fa62b8bf028ca0abbd2fbbe21bfbd` |
| W4A8 | 41,808,142 | `590cfc5ba8589eefa68bc98ecb6577455bf70009cb69cab2616566874518dcbc` | `e41e112428f4a84943c98b035f11ef68e7276b14a31f23c46c69839482117f0f` |

Tiny Dense 和 Tiny Zero 的两种精度各另用一组全新端点，按连续、无观测切分的第 0 层计划执行同一前缀。每次运行 16 个位置、3,664 个批。按原始批序逐帧核对请求、应答、端点、序号以及每个位置最终可见的 10 个 DDR 向量。正常与负例测试还覆盖第三块首词元替换、末行越界、输入缺失、额外字节、错误模型和短映像。小测试的参考直接 Softmax 和 Python 指数按浮点容差核对，其余后半层投影和逐元素运算按可见输入核对原始位。分别以 Release 通过 4/4、Debug 加 ASan 和 UBSan 通过新用例 1/1。重新构建的两个原注意力探针 ELF 与 `756851f` 的保留件逐字节相同。

```bash
b=build/layer0-check
cmake -S . -B "$b" -G Ninja -DBUILD_TESTING=ON -DCMAKE_BUILD_TYPE=Release
cmake --build "$b" --parallel 1 --target siant-layer0-probe siant-attention-all-probe siant-quant-probe
ctest --test-dir "$b" --no-tests=error --output-on-failure -R '^p5\.(attention(_all)?|quant|layer0)_probe$'
```

复算原生标准输出时，沿用本页「复验与输出摘要」中的映像校验和 `for p in w8a8 w4a8` 循环，将程序名改为 `siant-layer0-probe`。该命令先验证 `plans.json`、原始 paired 轨迹及映像 SHA-256，再把每个十进制 ID 和 LF 送入标准输入。原生程序自身只检查映像路径、长度与布局，不能替代外层身份校验。整合数值线后，可按 `docs/progress/quantized-layer0.md` 的环境要求执行以下逐位核验。

```bash
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 "$SIANT_REFERENCE_PYTHON" -IB \
    tests/integration/check_quantized_layer0.py --models out/models/93efa2f097d5 \
    --timing runs/f5277be/timing --probe "$b/bin/siant-layer0-probe"
```

真实轨迹只提供固定词元序列。该项未执行第 1 层或后续层、最终归一化、选词、固件或实板，不改变既有有序 F32 对原生 Transformers 的判断。

## D5 全程 KV 顺序与逐层残差

`tests/simulator/kv_cross.py` 只读已经封存的输出。两个基础精度均有 512 位置的 Full、宿主 C 的合批与流水两条路径，以及额外的 HAL 软件仿真。各自的核对范围如下。

| 来源 | 归一化参数与调度 | W8A8 | W4A8 |
|---|---|---:|---:|
| `dc076eb/long/full512.json` 与 `3c78dcc/attention/vectors` 对应的原 Full | 常驻、流水 | 512 | 512 |
| `dc076eb/long` 与连续宿主 C 原始分页 | 流式、合批与流水 | 各 512 | 各 512 |
| HAL 软件仿真连续分页 | 流式、合批 | RX0 到零基 255，共 256 | RX2 到零基 511，共 512 |

计数只覆盖本次复核的封存页。脚本不执行模型、固件或时序仿真。原始 CPU 参考从 5 个词元开始，用自身分数选词，生成 508 次，最后一个选择不再反馈。这里核验已保存的反馈链和数值。独立重算见数值线的 `docs/progress/ordered-greedy-512.md`。Timing 不提供数值证明。

1. 检查 `full512.json` 的固定 SHA-256 和层内顺序。原先的 `plans.json` 约束宿主 C 原件，对照每位置的输入、阶段、前两名与原始分数码字、全检查点和 logits 摘要。合批与流水的工作批数不同，按 128 行分块各自核算。每个位置有 333 次读回，合计 588,288 字节。
2. 从 `3c78dcc/attention/summary.json` 逐级核验两份完整的缓存文件。每份为层、KV 头、位置、通道顺序的 `[30,3,512,64]` 小端 F32。对每个位置依次取 30 层，每层按头 0、1、2 各先 K 后 V。将所得的 46,080 字节与连续运行原始检查点直接比较。每 16 个位置另核对前后两份池摘要，按头裁剪未写入的尾部。单独比对 `ba4c83e` 的 wave 试验中按位置记录的 KV 摘要，未把该试验的命令与基线命令混用。
3. 对每个位置复核全量检查点和 logits 摘要，每个封存页核对原始文件摘要、累积检查点摘要及每层 h、x 的连续原始位。最终报告的 `residual_sha256` 每层各取 512 个位置，每位置 576 个小端 F32。单列的 W8 RX0 前缀只与对应的宿主 C 前 256 个位置对照，不参与该精度 512 位置的末态承诺。
4. `kv_sha256` 按位置串联原始 K/V 字节。`kv_steps_sha256` 按同一顺序串联每位置 SHA-256 的原始 32 个字节后再次取摘要。报告只保留位置 0、1、127、128、255、256、383、384、511 的单步 KV 摘要。真实缓存不符时，程序提供位置、层、头、K 或 V、列及元素内字节。

| 精度 | KV 原始顺序转为逐位置后的 SHA-256 | 逐步摘要串联后的 SHA-256 |
|---|---|---|
| W8A8 | `6ad0299a1360e8a4d2f573224ab27200d77da4759902bc80190127d5f8573475` | `9fec76761a6b39145e0f18ecf76645f8615c3d97a2e508a8bfdf3dcf4c1203b9` |
| W4A8 | `10db8325224f1f9f28795a6d2b7360f09c72501df724f1c7885232f6ebbe5cef` | `b0ee3d9bda244b23bcf6aa4030e53fa561205672e12fa4fbc8944c3aacb7ee96` |

本轮四组宿主 C 和两组 HAL 仿真合计 176 页、2,816 个路径位置。复核原始检查点 1,656,619,008 字节，其中 KV 的 129,761,280 个字节全部与 Full 对应位置一致。26 个内存反例全部被拒绝，覆盖 128 / 256 / 384 位置误用前一行、末层换头、K 与 V 互换、尾字节改动、截断、误回送末词元、提前 EOS 和 W4 的四处真实负零丢失。独立 CPU 重算的两套 KV 文件摘要、逐位置摘要、每层 h 和 x 以及全部检查点和 logits 的聚合均匹配。

轻量 CTest `p5.kv_cross` 使用虚拟池和单位置小样本，无需上述归档。Linux Python 3.10 的 CTest 通过 1/1，六组小测试在 3.12、3.13 也通过。以下命令从仓库根运行。完整核查逐页读取，磁盘只需写入新报告。报告包含当前脚本的 SHA-256，复验时应使用原版本。

```bash
python3 -IBS tests/simulator/test_kv_cross.py
rt=runs/accept-0aaad35-20261227/steady-runtime
python3 -IBS tests/simulator/kv_cross.py --runs runs --runtime "$rt" --through 255 --output build/kv-255.json
python3 -IBS tests/simulator/kv_cross.py --runs runs --runtime "$rt" --through 255 --check build/kv-255.json
```

`--output` 只创建新文件，已有路径会被拒绝。省略输出选项时只打印 JSON。`--check` 重新核算并逐字节比较。3.10 生成、3.12 复核的 16,584 字节报告 SHA-256 为 `71c953c4fcbb89d225c13a3c956e0125581ae2d2c93c97dbc3cb2e06808eda15`。

`--through` 只选择 W8 RX0 的末位置，包含该位置，要求它位于一个完整的 16 步页尾。历史 255 固定指向 `steady8x-256.json`，摘要为 `5a07edc24a1230a8bc743b99ca69b4d4351ce086d89fa15766fffdeaa30f709d`。即使后来已有完整 512 位置，复核该前缀时也不读取新的后续页或终态。待独立锁定 `steady8x-complete.json` 后，可在新文件中用 `--through 511 --w8-review-sha256 "$trusted"` 核对完整样本。本节没有将该后续运行计为已通过。

## D5 F32 的两条连续宿主 C 路径与独立 HAL 恢复段

`tests/simulator/kv_f32.py` 只读复核已封存的 `canonical-f32`。它复用原 `kv_cross.py` 的缓存索引、检查点读取、逐层残差和整页校验，锁定该文件的 SHA-256 为 `00d8d993efe2bed18cc141331b5e6d7bcf5bd25521ae887ae86cd0a128dab04a`。上述 W4A8 和 W8A8 的输入、程序和报告均保持原样。

- Full 源为 `runs/dc076eb/long/full512.json` 中的 pipeline、归一化参数常驻记录。K 和 V 取自 `runs/3c78dcc/attention/vectors/canonical-f32`，各按层、KV 头、位置、通道排列。核对时映射到每个位置的 30 层、3 头、每头 K 后 V 的检查点顺序。该核查使用已验证的 Full 索引与原始缓存文件，无需重新执行模型。
- 连续宿主 C 的 `steadyfp` 为 paired，`steadyfl` 为 pipeline，两者都用 stream。各自从 5 个提示词元开始，512 个位置、508 次选择、507 次反馈，末次选择不回送。两条路径分别核对 32 个连续页、零次恢复，每条包含 75,300,864 个 binary32。合计检查 602,406,912 字节的原始读回，其中 47,185,920 字节为 K/V。所有位置的 K/V 字节、检查点和 logits 摘要、各页累计摘要都与对应基准一致。
- HAL 软件仿真仅计入固定 `grid-pre3` 导出的 52 个独立恢复区间。每条路径各有五段，零基起点和长度依次为 (0,1)、(127,2)、(255,2)、(383,2)、(510,2)。paired RX2 另有 32 个独立的 16 步区间。每段单独从 Full 按头截取前缀，重建恢复元数据和末态摘要，与同区间 C 的请求、应答、流量和检查点报告对照，并逐个核对 HAL 原始读回。512 末态没有下一个输入。各段互有重叠，累计核对 548 个位置、322,381,824 字节，其中 K/V 占 25,251,840 字节。没有连续 M7 证据，没有接板或计时。

| HAL 路径 | 外设建模 | 独立区间 | 位置数含重复 |
|---|---|---:|---:|
| paired RX0 | hooks | 5 | 9 |
| paired RX2 | pages | 37 | 521 |
| pipeline RX0 | pages | 5 | 9 |
| pipeline RX2 | pages | 5 | 9 |

`cases["canonical-f32"]` 只在 `sessions` 中列出两条连续 C 路径。HAL 数据单列于顶层 `independent_hal_segments`，每段的摘要都从该段起点重新累计。`continuous_hal` 固定为 false。独立有序 CPU 的 512 位置贪心报告 SHA-256 为 `66a66fb015174cf612641a9a9a882a00a293b6e986c6229f04d323c28bbcecec`。按其数组下标对应本报告显式层号后，30 层 h、x 共 60 份摘要及 K、V、检查点、logits 均相符。此项检验有序 F32 语义，原生框架的浮点差异仍需单列。

| F32 内容 | SHA-256 |
|---|---|
| 512 个位置的 K/V 原始字节顺序串联 | `4920fb8c885f79f2a716b7347e4f9ebaeb2fd3ffc20dd25784ae7a507294b7b2` |
| 512 份单位置 K/V 摘要的 32 字节原值依次串联 | `9b6a5bb351975a544e48a6277f0afc041e6548865f80ad7c45c297371c69ee84` |
| 按层顺序每层 h 后 x 的 60 份摘要原值串联 | `92f0dfd6a4f0e472efdfa5b9d30a71d99573521de4bfa4ab697db62575bc1977` |

Linux 上轻测无需外部数据。完整复核同时需要原始运行目录和指定版本的 `index.json`、同目录 `review.json`。导出索引 SHA-256 固定为 `5195285da34ffaa1df7801d92785639ba9efeeb539058343d8e6c3564c6cd075`，导出本身没有原始检查点。复验应保留此版索引，即使后续复核另有扩充。命令从仓库根执行，`build` 为已有可写目录，`--output` 只创建新文件。

```bash
python3 -IBS tests/simulator/test_kv_f32.py
r=runs/accept-0aaad35-20261227
args=(--runs runs --runtime "$r/steady-runtime" --resume "$r/resume-runtime"
      --index "$r/review/grid-pre3/export/index.json")
python3 -IBS tests/simulator/kv_f32.py "${args[@]}" --output build/kv-f32.json
python3 -IBS tests/simulator/kv_f32.py "${args[@]}" --check build/kv-f32.json
```

7 组轻测在 Python 3.10、3.12、3.13 均通过，覆盖错段、伪连续标记、误反馈、恢复帧缺失、不同应答、层序和尾部破坏。原有 CTest `p5.kv_cross` 通过 1/1。真实输入另在内存中验证 9 个错位、换头、替换、翻位和截断反例。Python 3.10 生成的 29,569 字节报告 SHA-256 为 `ec2dc900fea59650c15c6953f6e0e07e1cc7fbbb49d36197a08dda834c4e2c74`，3.12 和 3.13 的 `--check` 逐字节复核通过。工具只保存小报告。
