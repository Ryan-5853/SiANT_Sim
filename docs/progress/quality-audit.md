# SmolLM2 量化质量复核

**选型结论只适用于这两份冻结语料。** 按 [D5](../../README.md#已确认的决策) 和[算子规范 §8.2](../OPERATORS.md#82-初始验收门槛)，这次单独复核质量。两组样本中 W8A8 通道缩放、W4A8 按行拟合的困惑度均低于各自量化基准，首选相同数也都增加。W4A8 通道缩放在固定集少命中三项，留出集困惑度略有上升。这两处退步保留为回归对照。未设通用质量阈值。

## 相同历史和相同教师

[重算脚本](../../tests/integration/smollm2_quality_audit.py)锁定 SmolLM2-135M 基础版 `93efa2f097d58c2a74874c7e644dbc9b0cee75a2`，使用原始 BF16 权重转 CPU F32。原生 Transformers 4.52.4、PyTorch 2.8.0+cpu eager、NumPy 1.26.4 和 tokenizers 0.21.4。主比较统一为两个算子内线程、一个算子间线程。逐句执行原生无缓存前向，每句的所有 logits 同时与不挂观察钩子、独立加载原权重的原生模型逐字节比较。

[固定集](../../configs/models/smollm2-corpus.json)有 8 句、74 个次词预测。[另一份语料](../../configs/models/channel-balance.json)的 24 句校准集和 12 句选择集分别有 306、129 个预测位置，只用于校准或选择。另留 24 句、284 个次词预测用于复核。68 句按不添加 BOS 的分词序列检查，无整句重复。输入为每句除末项外的 ID，标签为除首项外的 ID。各候选用[有序 CPU 参考](../../tools/reference/smollm2_cpu.py)逐词执行，每句重新建立 KV。长程拼接语料的跨句缓存不适用。

每次预测比较同一前缀下 49,152 个 logits，每个候选合计 17,596,416 个。困惑度为每个标签的负对数似然之和除以预测总数，再取指数。余弦相似度逐预测计算并平均，绝对误差覆盖全部词表分数，首选并列取最小 ID。下表每格依次为困惑度、与教师相同的首选数。最后两列按句比较候选与同精度基准的负对数似然，数值依次为更低和更高的句数，未据此重新调参。

| 方法 | 固定集 PPL、相同数 / 74 | 留出集 PPL、相同数 / 284 | 固定集逐句低 / 高 | 留出集逐句低 / 高 |
|---|---:|---:|---:|---:|
| 原生教师 | 24.584210、74 | 20.892401、284 | — | — |
| 有序 F32 | 24.584273、74 | 20.892380、284 | — | — |
| W8A8 基准 | 108.378982、57 | 106.158578、233 | — | — |
| W8A8 通道缩放 | 24.871478、68 | 22.180509、253 | 8 / 0 | 24 / 0 |
| W4A8 基准 | 240.717212、26 | 97.333391、132 | — | — |
| W4A8 通道缩放 | 208.100819、23 | 97.436749、133 | 6 / 2 | 12 / 12 |
| W4A8 按行拟合 | 74.295364、43 | 55.366855、173 | 8 / 0 | 19 / 5 |

## 旧报告中两套教师

[基准脚本](../../tools/reference/smollm2_quality.py)和[通道缩放脚本](../../tools/reference/channel_quality.py)显式使用两个算子内线程。[按行拟合脚本](../../tools/reference/row_quality.py)调用 [row_search.setup](../../tools/reference/row_search.py)，历史设定是四个算子内线程。为复核这份旧报告，另按四线程重建按行尺度、原生教师及 W4 基准和拟合版的对照统计。线程数和绑定物理执行资源是两个设置。此次 Linux 进程的 CPU 亲和性始终为 10、22。

| 语料 | 两线程教师 PPL | 四线程教师 PPL | 分数编码不同 / 总数 | 最大绝对差 | 首选变化 |
|---|---:|---:|---:|---:|---:|
| 固定集 | 24.584209925688512 | 24.584211125666485 | 477,264 / 3,637,248 | 0.0000429153 | 0 / 74 |
| 留出集 | 20.892401284256422 | 20.89240403280735 | 949,163 / 13,959,168 | 0.0000481606 | 0 / 284 |

四份旧报告按各自的教师设置，都精确复现了全部 15 组质量统计。这些教师差异不影响给定候选自身的困惑度，会改变相对教师的误差、余弦和困惑度增量。例如 W4A8 按行拟合在留出集的平均 logits 余弦，历史四线程为 0.8906258503183261，统一两线程为 0.8906258427786626。统一比较只改变配对教师，沿用同一批有序候选分数。未改写旧报告。

旧报告仅存统计，无法从中找回旧 logits 的逐项编码。本次新增每个预测位置和整句的分数 SHA-256、标签、首选、负对数似然及按句和，另存余弦和误差统计。教师两路之间的逐位计数来自本次实际重算。分数矩阵逐句在内存中处理，不落盘。

## 可核验范围

1. [文件清单](../../tests/integration/quality_audit_assets.py)固定六个映像及其 manifest、两份语料、三份校准表、两份搜索记录和四个历史报告。重算时核对源权重、量化码和尺度，复核两套通道补偿与未量化输出、按行拟合的 155,520 个尺度。沿用已选参数，未重做参数搜索。
2. [标准库检查器](../../tests/integration/check_quality_audit.py)按原分组次序重算逐句损失和总指标，核对标签偏移、分割、原生和有序范围、历史报告的全部质量字段。比较基准报告的三组统计和另外三份报告各两套方案、两份语料的统计，共 15 组。另对统一两线程的六个候选同时报告固定集和留出集，包含历史基准报告未列出的有序 F32 留出集。
3. [小测试](../../tests/integration/test_quality_audit.py)覆盖分组求和、语料重复、标签错位、评分身份、线程兼容、困惑度分母、混合方向、校准表及摘要。8 个小测试通过。检查器对真实报告的内存副本执行 15 项改动，均按预期拒绝。反例包括篡改历史统计、混用两套教师、错误分割和借用其他候选的记录。
4. 这是模型与 CPU 参考上的质量复核，未运行新仿真或设备推理，未验证硬件。候选的整数内核及模拟器逐项正确性另外见[模型记录](models.md)。`source_check` 与原始七位置双线程整段 F32 报告一致，[原生超差](models.md#外部框架对照未全部通过)仍在，`numeric_valid=false`。验真成功的 `archive_valid=true` 只表示归档复核通过。

## Linux 复现

在仓库根目录运行。第一组只需 Python 3.10 以上标准库、当前源码、语料、六份 manifest、四份旧报告、搜索记录和尺度表，无需加载模型。可将 `report` 替换为同摘要副本。`--summary` 可选，写入全新的小文件，包含统一口径、历史四线程兼容口径、首选变化和逐句对比。

```sh
base=/home/ryan/SiANT_Sim
models="$base/out/models"
report="$base/runs/accept-0aaad35-20261227/review/numeric-worker/runs/quality.json"
digest=f6233e7d1a0d7f2c6a354c0919161bc3de49932633a7c634706c4add1ce23d5b
mkdir -p runs
d=$(mktemp -d "$PWD/runs/quality-audit.XXXXXXXX")
python3 -IBS tests/integration/test_quality_audit.py
python3 -IBS tests/integration/check_quality_audit.py \
    --models "$models" --check "$report" --sha256 "$digest" --summary "$d/summary.json"
```

完整重算另需[原始模型、六份权重和框架环境](models.md#环境与模型)。以下命令保留新报告。若只需自动比较并释放临时报告，可在同一环境改用 `test_quality_audit.py --replay --models "$models" --sha256 "$digest"`。仅从摘要和统计不能重新验证所有分数的来源。

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
oracle="$base/build/model-oracle/bin/python"
taskset -c 10,22 nice -n 15 "$oracle" -IB tests/integration/smollm2_quality_audit.py \
    --models "$models" --output "$d/quality.json"
python3 -IBS tests/integration/check_quality_audit.py \
    --models "$models" --check "$d/quality.json" --sha256 "$digest"
```

此次 Linux 单次完整重算约 644 s，标准库复核约 0.33 s。记录为 514,988 B，汇总 SHA-256 为 `ec61ab08e89b19447e124475c1cd89b5ff3088bb57342c205c9c43904a825dd0`。 CPU 号及优先级为当次服务器的负载安排。其他环境下若逐位摘要变化，保留原始报告和新报告，分别检查来源、线程、输入以及各项差值。
