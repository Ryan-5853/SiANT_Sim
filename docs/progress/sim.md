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

同一 `bin/` 目录保留 `siant-sim`、`siant-sim-engine` 和 `siant_profile.py`。默认档见 [p3-w8a8](../../configs/experiments/p3-w8a8.json) 和 [lab-4](../../configs/hardware/lab-4.json)。固定数据按[仿真手册 §3.2](../SIMULATION.md#32-四节点-4096--4096-w8a8-gemv) 生成。允许 `rows` 取 4096 或 4099，K 固定为 4096。硬件支持 1、2、4 或 8 节点，每个节点有独立 UART 和单个半双工数据口，整个集群共享一条控制链路和一个 DDR 服务。Host 调度成本为 0。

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
- 每位置都保存独立的层检查点并读取一次完整 logits。Host 读取计入共享 DDR 载荷与换向，采样成本合成设为 0。计时从首个工作请求开始，不含模型准备、探测、RESET 或 tokenizer。名字为 `ttft_ns` 的指标仅覆盖该已加载设备路径。无采样时不计算首个输出时间，不足两次输出时不计算稳态速率。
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
