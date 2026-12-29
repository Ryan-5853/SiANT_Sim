# Qwen3.5 文本扩展的独立贪心复验

[旧的 512 位置实验](models.md#512-个位置的量化文本对照)在两种精度上都重复同一段八词输入，`max_new_tokens=0`。此前同一提示的[贪心对照](sim.md#qwen35-独立-token-生成与投影分组)覆盖了 8 个输入位置。[原检查器](../../tests/simulator/qwen_greedy_reference.py)按执行器报告的输入历史做整段因果前向，能核对每一步产生反馈的首选。此次对照从五个提示 ID 独立维护两条历史，检查长程生成的实际回填和停止边界。

## 比较范围

- 固定 Qwen3.5-0.8B 的 `2fc06364715b967f1860aea9cf38778875588b17` 文本分支，提示为 `The capital of France is`，显式输入 `[760,6511,314,9338,369]`，无自动 BOS。投影模式 `group`，列宽 32，单节点双窗口。使用默认 EOS 248044，首次预测在零基位置 4。拒绝非有限分数，最大项并列时选最小 ID。采样得到 EOS 或者达到上限就停止，最后一次选择保留且不再输入模型。
- [逐词 CPU 参考](../../tests/integration/qwen_feedback_cpu.py)经 `qwen_budget.audit` 核对原始文件摘要、配置、形状、类型和范围，从 safetensors 读出 320 个文本张量。284 个 BF16 逐块扩展为 F32。18 个线性注意力层的 `norm.weight` 和 `A_log` 共 36 个张量直接使用源 F32。量化矩阵按行从原值重算，沿用 [量化参考](../../tools/reference/qwen_quant.py)的尺度和正中取偶规则，两种精度的共享嵌入与输出头均为 I8。CPU 路径无需 F32 导出栈，也不读量化快照中的权重或预存激活。
- 每次只计算一个输入。18 个线性注意力层各有三个历史卷积样本和独立的递推状态，6 个全注意力层各有两个 KV 头。部分旋转使用当前位置，每组四个查询头共享一个 KV 头。I8 点积由 NumPy `einsum` 显式按 I32 计算，最大宽度 3,584。即使每项绝对值都达到 128²，部分和绝对值上界也仅为 58,720,256。反量化依次转 F32、乘行尺度、乘激活尺度。F32 归约保持有序。
- [比较入口](../../tests/integration/qwen_greedy_512.py)逐位置按词表下标比较全部 248,320 个小端 F32 原字节，连正负零也要一致。发生差异即报告首个不同位置、ID、两侧四字节与该行差异数。比较函数不向参考返回输入。参考结束后才读取模拟器的 ID、停止原因和摘要，再核对逐位结果、历史、提交次数和内存账本。原始 `result.json` 保持 `numeric_checked=false`、`numeric_valid=null`，独立 `reference.json` 单列对照结论。

本项只确认同精度、有序计算的量化文本输出。`cpu_only_state` 保存参考端各层最终卷积和递推状态或有效 K、V 的摘要，执行器没有为此导出内部状态。`state_comparison=false`、`native_comparison=false`。没有对原生 Transformers 做长程误差或质量验收，未改 D5。P6 扩展保持 `v01_loadable=false`、`measured_hardware=false`、`sim_time_ns=null`，不含图像、MTP、ARM 部署、板测或硬件性能结论。

## 结果与归档

Linux Release 来自 `95d46a26f0764c4c4346a357aeb7d786e4ce325b`，核对 `siant-qwen-generate` 及 `siant-qwen-prefix-engine` 构建摘要后运行。独立参考与检查入口为 `7fe13451cd1d889306ba81d1efa92ef2c81028ba`，NumPy 1.26.4。对照使用执行器提交后的仿真输出。分别重读 `d4273f8` 的 `group` 实档，并用新构建重跑 8 个位置。每套 1,986,560 个 logits 逐位一致，新旧短程参考报告仅 `build` 和 `run_sha256` 不同。

每套独立选择 508 次，前 507 次回填。两套均未提前采到 EOS，停止原因为 `max_new_tokens`，未启用 `--no-eos`。

| 精度 | 输入位置 | 末词 ID | 不同的 F32 / 核对项数 | 分配 DDR B | 请求数 |
|---|---:|---:|---:|---:|---:|
| W8A8 | 512 | 760 | 0 / 127,139,840 | 810,733,184 | 40,919,045 |
| W4A8 | 512 | 6511 | 0 / 127,139,840 | 561,925,760 | 35,125,253 |

从首个生成 ID 起，W8 的 508 次选择重复 `[11751,13,198,760,6511,314,9338,369]`，W4 重复 `[279,6511,314,9338,13,198,760,6511,314,9338,369]`，末尾截断到生成上限。两套档案各自的 512 个逐行 logits 摘要均不同。 选词循环与分数变化可以同时出现，这份对照不评价提示回答能力。

每套归档仅保存 `manifest.json`、`result.json`、`layout.json` 和 `reference.json`。最后一份含原始文件与源码身份、独立生成与实际输入、每位置 logits 摘要、首两名 ID 与其 F32 小端码、参考最终状态摘要和另外三份小档摘要。

| 精度 | 全量 logits SHA-256 | 本次 reference.json SHA-256 | 四文件总计 B |
|---|---|---|---:|
| W8A8 | `f704d8f9dc1ba2ee51575d18cf3c3a817e3bed21d2c670fbe8449d9c41b9b9d8` | `16f8893253439b53f4e97d37ed3d57942a05faa599f59014eb3a3a4c73eba533` | 188,923 |
| W4A8 | `f855871a0321dedbd139404c89ec812beb22466f7c16ff6b1ae8b699ec258feb` | `1023ea88216708ac60db5d5da2044ba7d4ce7c988383611d5039d0384a05f119` | 188,521 |

2026-12-28 在 Linux 上按单核低优先级运行。W8A8 的生成器用时 931 秒，独立 CPU 重算和小档回读用时 358 秒。W4A8 两段分别为 1,299 和 337 秒。首验分别绑定 CPU 22 和 CPU 9，均使用 nice 18。这里的宿主墙钟时间只供安排复验。原始 logits 逐套比较后回收，两套四文件合计 377,444 B。

## 离线复现

从源码根目录运行，示例采用 Linux 上已有的模型根和 NumPy 参考环境。`BUILD` 指向含 `bin/siant-qwen-generate` 的构建目录，`OUT` 设为已有的可写父目录，各输出子目录必须不存在。以下亲和性供本次主机复验，其他主机可改为可用单核。两套按顺序运行即可，无需外网或器件。

```sh
base=/home/ryan/SiANT_Sim
models="$base/out/models"
source_dir="$models/sources/qwen35-2fc06364715b"
py="$base/build/model-oracle/bin/python"
export PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
"$py" -IBO tests/integration/test_qwen_greedy_512.py
for p in w8a8 w4a8
do
  taskset -c 9 nice -n 18 "$py" -IBO tests/integration/qwen_greedy_512.py \
    --generator "$BUILD/bin/siant-qwen-generate" --stack "$models/qwen-decoder-$p-v1" \
    --source "$source_dir" --precision "$p" --output "$OUT/$p"
done
```

`--generator` 模式在输出父目录下使用一份私有临时目录，长程按精确 DDR 预算运行，暂存一份 508,559,360 B 的 `logits.bin`。不生成线缆帧日志。验证成功后通过 Linux 的 `renameat2(RENAME_NOREPLACE)` 独占发布四个文件，退出时回收私有临时目录。原有对象或并发创建的同名对象均不覆盖。沿用 `decoder_suite.compact_session` 的普通取消处理，阻塞的原生调用可能延迟响应，断电或 SIGKILL 仍可能有残留。

已有完整的同配置 `group` 原始输出时，可把 `--generator` 与 `--stack` 换成 `--run 原始目录`，保留该目录和 `logits.bin`。长程首验由两个离线任务先执行固定生成器、再用此入口直接逐行核对，成功后由本次任务自行回收原始文件。复用旧 8 位置实档时，另加 `--short`，目录为 `$base/runs/d4273f8/qwen/$p-group`。显式的 `--no-eos` 固定长度对照须另存，并用相同选项检查，不能当作默认 EOS 记录。

### 只读小档

[标准库检查器](../../tests/integration/check_qwen_greedy_512.py)要求提供归档接收方已知的 `reference.json` 摘要。正式归档使用 `runs/7fe1345/qwen-greedy-512/{w8a8,w4a8}`，分发时同时保留每个子目录的四份文件。以下 SHA 限本次归档，更新构建版本可能改变构建标识和清单摘要。

```sh
ARCHIVE="$base/runs/7fe1345/qwen-greedy-512"
python3 -IBSO tests/integration/check_qwen_greedy_512.py --precision w8a8 \
  --check "$ARCHIVE/w8a8" --sha256 16f8893253439b53f4e97d37ed3d57942a05faa599f59014eb3a3a4c73eba533
python3 -IBSO tests/integration/check_qwen_greedy_512.py --precision w4a8 \
  --check "$ARCHIVE/w4a8" --sha256 1023ea88216708ac60db5d5da2044ba7d4ce7c988383611d5039d0384a05f119
```

小档可核实验收版本、已记录的全部步骤与反馈、停止边界、配置、物理池布局、读写量、归档 SHA 和历史短档锚点。返回 `archive_valid=true` 时仍有 `recomputed=false`、`raw_logits_checked=false`。重验原始字节需执行上方完整命令。

9 项轻测在 Python 优化模式下通过。合成增量路径与整段前向逐位一致，覆盖卷积、递推、RoPE、GQA、I32 边界、并列取较小 ID、提前 EOS、末次选择、错误历史、单个最低位差异、正负零差异、错配清单、已有输出及子进程失败回收。

## 用当前构建重跑并核对旧档

[跨构建复验](../../tests/integration/replay_qwen_greedy_512.py)按给定摘要先核验旧档，再启动指定构建的 `siant-qwen-generate`，并从原始权重执行上面的逐词 CPU 参考。它固定默认 EOS 和 `group`，要求完成全部位置，没有传入已有原始分数代替重算的选项。下面沿用上文的 `models`、`py`、`source_dir`、`BUILD` 与 `ARCHIVE`。每种精度是独立的长程任务，依次运行时仅需在系统临时目录中容纳一份 508,559,360 B 的原始分数及少量元数据。可通过 `TMPDIR` 选择具有足够余量的可写目录。退出时自动清理的限制同上。

```sh
python3 -IBSO tests/integration/test_replay_qwen_greedy_512.py
for p in w8a8 w4a8
do
  case "$p" in
    w8a8) pin=16f8893253439b53f4e97d37ed3d57942a05faa599f59014eb3a3a4c73eba533 ;;
    w4a8) pin=1023ea88216708ac60db5d5da2044ba7d4ce7c988383611d5039d0384a05f119 ;;
  esac
  "$py" -IBO tests/integration/replay_qwen_greedy_512.py \
    --precision "$p" --source "$source_dir" --stack "$models/qwen-decoder-$p-v1" \
    --generator "$BUILD/bin/siant-qwen-generate" --archive "$ARCHIVE/$p" --sha256 "$pin"
done
```

`result.json` 和 `layout.json` 须逐字节相同。检查器用本次实测的 `build` 替换旧清单中的同名对象，按原始格式编码，要求与新清单逐字节相同。再对旧 `reference.json` 仅更新 `build` 和 `run_sha256["manifest.json"]`，要求与本次按固定格式生成的记录完全相同。这也覆盖每行首两名及分数、全部反馈 ID、每层 CPU 状态摘要、依赖版本和其余文件摘要。生成器的构建信息须匹配同目录 `siant_qwen.py` 中的 `BUILD` 常量。工具同时核对运行前后生成器、原生引擎及三个配套模块的文件摘要。

成功时标准输出仅一行 `siant-qwen-greedy-replay-1` JSON。它保留原件及重算报告的摘要、两次构建标识、本次程序文件摘要、历史长度、停止、采样与末词、核对项数、逐位差异数和全部 logits 的 SHA-256，省略时间戳、墙钟耗时和绝对路径。这里的 `recomputed=true`、`raw_logits_checked=true` 表示本次执行了原始字节对照。若失败，入口以非零状态退出，诊断走标准错误。

[7 项标准库轻测](../../tests/integration/test_replay_qwen_greedy_512.py)通过。另用 `95d46a26f076` 与 `3139df4575bd` 的两套 512 位置档案做双向交验。在每个精度的内存副本里分别改变第 511 行分数摘要、末层参考 K 摘要、清单附加字段、布局或结果字节，重算内部文件摘要后仍全部拒绝，共十个反例。此处只读取已有长档。

完整命令另加 `--short` 时仅允许 8 位置独立短档及相应可信摘要。用 `d4273f8` 的两份旧短档作为基准，在 `3139df4575bd` 上分别实际重跑并通过，每种精度核对 1,986,560 个 F32、采样 4 次、回填 3 次。两条命令各只输出一行 JSON，均未遗留原始 logits。短档结果不能替代 512 位置的完整重算。
