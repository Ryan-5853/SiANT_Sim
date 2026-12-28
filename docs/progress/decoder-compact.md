# SmolLM2 短程数值与回放的紧凑验收

[短程工具](../../tools/experiments/decoder_suite.py)的 `--compact` 选项面向只需确认执行、数值和回放一致性的复测。沿用原始五词提示、强制追加两词、独立贪心采样四词及 Timing 回放，选择原有四节点行切分、单窗口和流式归一化。每次运行要求全新的输出目录。

```sh
base=/home/ryan/SiANT_Sim
v="$base/build/model-venv/bin/python"
sim="$base/runs/accept-0aaad35-20261227/joint-5/build/bin/siant-sim"
mkdir -p runs
d=$(mktemp -d "$PWD/runs/decoder-review.XXXXXXXX")
OPENBLAS_NUM_THREADS=1 "$v" -IB tools/experiments/decoder_suite.py \
    --compact --simulator "$sim" --images "$base/out/models/93efa2f097d5" \
    --precisions w8a8 --output "$d/w8a8"
```

`--images` 指向含精度子目录的镜像组。去掉 `--precisions w8a8` 时依次运行三个基准精度。对通道缩放或按行拟合组，请按[模型手册](models.md#验证短序列与容量)选用相应精度。需要原始帧、定位具体批次或重建硬件账本时，使用原有完整模式，预留相应空间。

## 输出的含义

- `suite.json` 保存每次运行的请求条件、镜像与硬件摘要、计划摘要、输入轨迹、生成或回放词元、分位置批次范围与摘要、工作量及模拟时间。归一化的 `workload_sha256` 省去路径、实验 ID、执行模式和重放 ID，加入实际镜像和硬件摘要。运行前后的原始请求及清单仍需一致。Full 贪心与 Timing 要求相同工作负载、输入、采样历史、计划、各位置批摘要、全程批摘要和计数器。
- `ledger=digest` 对原本会写入 `batches.jsonl` 的 UTF-8 与 LF 字节计算 SHA-256。`batches_bytes` 表示原始字节数。未生成逐批大文件，`frame_replayable=false`。Timing 从相同采样历史重新执行，无法根据摘要恢复完整通信帧。
- 两次数值运行分别调用原有[有序 CPU 参考](../../tools/reference/smollm2_cpu.py)。紧凑模式核对清单、摘要、验证摘要、原始读回与参考报告间的文件绑定。`numeric_valid=true` 表示原检查通过，其中逐项容差为 `atol=0.00001`、`rtol=0.0001`。紧凑模式另要求每位置均无 binary32 位差，成功报告为 `ordered_bitwise_equal=true`。容差内的 1 ULP 差异会使紧凑验收失败。原有完整模式仍按原容差验收并记录位差数。
- Timing 不作数值对照，`numeric_checked=false`，`numeric_valid` 与 `ordered_bitwise_equal` 均为 `null`。此套件没有重新执行原生 Transformers 前向，`native_f32_checked=false` 且 `native_f32_valid=null`。[独立原生 F32 验收](f32-witness.md)的 20 项超差没有改变。
- `metrics.csv` 保留原有短程统计列。每个子实验在独立暂存目录内执行，核对后释放验证向量、清单、原始参考报告等中间文件。所有选定精度通过后，一次性发布两个结果文件。输入错误、普通子进程失败或数值不符不会发布成功结果。已有输出目录会被拒绝。突然断电或进程被强制终止时，暂存目录可能残留。

## 实测与反例

Linux 上使用版本标识 `73d8b7f025f0` 的 Release 模拟器和 W8A8 基准进行一组验收，约 131 秒。贪心生成 ID 为 `260, 3575, 282, 260`，最后一个词元不回填。各组逻辑账本共 786,394,478 B，最终两个文件共 16,307 B。这里的秒数为本次主机验证耗时，与模型虚拟时间分开。

| 路径 | 批次 | 逻辑账本字节数 | 有序参考比较项数 | 位差 |
|---|---:|---:|---:|---:|
| 强制 Full | 189,882 | 239,115,300 | 1,029,504 | 0 |
| 贪心 Full | 217,008 | 273,639,589 | 1,176,576 | 0 |
| Timing | 217,008 | 273,639,589 | 未检查 | 未检查 |

贪心和回放的批次摘要均为 `794d2b15a1c43f18c846fd1ee5086c47a338f677018cff47424d77118efb6061`。本次 `suite.json` 的 SHA-256 为 `392ba39f5825e07ed739190cc078a519d77314fdfa3a524f5151d8e7eaa8f917`，`metrics.csv` 为 `73f02245fca42b0b49c1700cf540029f0e3db73346e55854e5f78247fc4d54f9`。改变模拟器构建信息会改变套件摘要。

[标准库测试](../../tests/integration/test_decoder_compact.py)使用微型夹具，覆盖容差内位差、分位置与整组摘要错误、历史错误、错误的参考绑定、输入缺失、中断、已有目录和执行期间出现的新目录。

```sh
python3 -IBS tests/integration/test_decoder_compact.py
```
