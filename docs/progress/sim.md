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

P1 仅运行合成单节点实验，未测量板级性能。下一项是 [ISA §7.2](../ISA.md#72-从-ddr-到-ddr-的最小-gemv) 的六批微型 GEMV，独立验证票据、行锁、WAIT、DDR 提交和各批时间。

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

P2 使用单节点合成资源，不包含板测或真实模型。下一项为 [四节点 W8A8](../SIMULATION.md#32-四节点-4096--4096-w8a8-gemv) 的共享仲裁、尾块与对照实验。
