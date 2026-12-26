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
