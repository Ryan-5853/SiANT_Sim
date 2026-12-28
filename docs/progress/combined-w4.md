# 固定 W4 通道幂表与逐行拟合的组合实验

## 运行前固定的比较

延续[单独通道缩放与按行拟合的比较](models.md#在-linux-复现)。本次只考察已冻结的 SmolLM2-135M W4A8 两种离线处理能否叠加。不修改镜像准入、转换程序、模型默认选项或原生数值容差。

在同一原始模型上按下表顺序生成四个候选。通道指数来自 `smollm2-channel-v1/search/w4a8.json`，QKV 系数为 0.8，FFN 系数为 0.6，O 和 down 已关闭。关闭组的指数全部置零。核对原始通道和逐行搜索记录的摘要、48 与 17 组历史试验中的最小 KL 及语料来源，并重新用 24 句校准数据计算原始幂表。

| 候选顺序 | 使用的通道补偿 | 逐行拟合 |
|---|---|---|
| `row` | 无 | 必须复现原始行尺度表和按行拟合镜像 |
| `qkv` | 仅 QKV | 补偿后重算 |
| `ffn` | 仅 FFN | 补偿后重算 |
| `both` | QKV 与 FFN | 补偿后重算 |

每组均用相同 24 句校准集的 306 个位置重采输入二阶矩，沿用按行拟合的四线程历史条件、幂 1、裁剪下限 16/32、三次加权最小二乘更新。另从原始 F32 镜像进行可逆的二次幂补偿，与官方权重比对。检查未量化的校准输出逐位相同。逐行编码后按原有 W4A8 存储布局解包，与官方权重推导出的 4 位编码、行尺度、8 位共享嵌入及归一化权重逐项比对。

[实验程序](../../tests/integration/combined_w4.py)使用原生双线程 Transformers eager 教师，逐句验证无钩子模型的输出，使用原有有序 CPU 参考的 A8 量化、整数点积和逐词缓存。12 句选择集的每个位置均以相同真实前缀独立比较。唯一选型指标是 129 个下一词预测的平均 `KL(教师 ‖ 候选)`，按词元等权，使用 binary64。完全相同时依表中先后顺序。提前核对所有分割的词元序列无整句重复，选择集与留出集无相同完整输入，并记录两者最长共用词元片段。

将预选记录写至全新的 `selection.json`，随后才计算固定集 8 句、留出集 24 句的分数。在两组上均报告 `row`、`both` 与选中者，去重，保留负结果。逐词报告标签、首选、负对数似然、KL 和 logits 摘要，不保存原始大数组。保持原有量化质量与原生 F32 数值验收的边界，不使用留出结果选择候选或修改阈值。

## 预选结果

[预选规则](../../tests/integration/combined_w4_plan.py)与执行程序在提交 `4b6dcbe19064a22d18992d312a989307c0c6e0c3` 中固定。68 个句子的分词序列无重复。选择集和留出集没有完全相同的模型输入，最长相同连续片段为 2 个词元。校准集重新计算出的所有通道指数与原表相同。这里验证了历史搜索档的身份与其中的选择结果，本轮没有重跑此前的 48 和 17 组搜索。

| 选择集 | 平均 KL | PPL | 与教师首选相同数 / 129 |
|---|---:|---:|---:|
| 原生教师 | 0 | 19.6705 | 129 |
| `row` | **0.718243** | 47.3102 | 71 |
| `qkv` | 0.867645 | 58.8996 | 66 |
| `ffn` | 0.961993 | 60.9178 | 78 |
| `both` | 0.951893 | 65.6632 | 65 |

选择集平均 KL 最低的是原按行拟合。仅补偿 FFN 多命中 7 次，但平均 KL 更高。按预选规则，仅对原按行拟合与全组合计算固定集、留出集分数，没有再使用这两组分数选择补偿位置。历史表中的 0.707954 来自批量代理评分。这里的 0.718243 来自对实际打包权重逐词执行有序推理。

| 报告集 | 模型 | 平均 KL | PPL | 与教师首选相同数 |
|---|---|---:|---:|---:|
| 固定集 | 原生教师 | 0 | 24.5842 | 74/74 |
| 固定集 | `row` | 0.865639 | 74.2954 | 43/74 |
| 固定集 | `both` | 1.489648 | 128.9412 | 30/74 |
| 留出集 | 原生教师 | 0 | 20.8924 | 284/284 |
| 留出集 | `row` | 0.744045 | 55.3669 | 173/284 |
| 留出集 | `both` | 0.867587 | 60.9358 | 157/284 |

全组合在这两个报告集上的 KL 和困惑度均升高，首选命中数均降低。原按行拟合仍是四个候选中的预选结果。这个结论限于冻结的幂表与拟合参数，未解决 W4 相对教师的困惑度差距。原生 F32 对照仍为 `numeric_valid=false`。

## 模拟器边界

四个候选各占 82,354,944 B。无补偿组重算出的 155,520 个行尺度与 `smollm2-w4-row-v1/search/steps.f32` 逐字节相同，镜像摘要也与原始 `row4` 一致。新组合分别使用独立实验标识和内容摘要。全组合的行尺度表 SHA-256 为 `2c42264a86f054d918949ff9bf53d1663e88295cc64c616b8c1e416919dfd267`。

| 候选 | 镜像 SHA-256 | 原生模拟器入口 |
|---|---|---|
| `row` | `434b4a81ca10b2a7d13018853d8a252a4d454f20d5334a8e6db5b98634ff5220` | 通过 |
| `qkv` | `d8ca0ff338229e4fb1f2a61710e89cc9be8d29fbcd0f6a29859f3c78f24f6e77` | 拒绝 |
| `ffn` | `d71ad8f421b67e3696825122e20a0554f067324728084012c42a318f43b19e6f` | 拒绝 |
| `both` | `5ea6692e6428ad12a3e2db7f65eed6f41ea48254b5d9c15ec6708e6051863a39` | 拒绝 |

实际使用 `siant-sim` 的 Full 模式输入单个词元 504。原按行拟合镜像首选为 1666，49,152 项 binary32 logits 序列的 SHA-256 为 `e72b3c98bb7788425aec42e57ea9d5a33495725a0d28ab29f2b64b27210c5663`，与原有序参考一致。三个新组合均在启动数值执行前返回 2，原因是 `model: wrong image revision or conversion rule`。因此三者仅有离线有序参考结果，没有模拟器数值输出、硬件测量或新镜像准入。

## Linux 复算

使用[冻结质量资产目录与独立报告](quality-restore.md)以及[既有 CPU 参考环境](quality-audit.md)。从源码根目录运行。`d` 指向本轮归档，`m` 和 `r` 可替换为已核对摘要的其他位置。

```sh
base=/home/ryan/SiANT_Sim
m="$base/out/models"
r="$base/runs/d5-quality/quality.json"
d="$base/runs/accept-0aaad35-20261227/review/numeric-worker/runs/combined-w4"
python3 -IBS tests/integration/test_combined_w4.py
python3 -IBS tests/integration/check_combined_w4.py \
    --models "$m" --baseline "$r" --check "$d" --admission "$d/admission.json"
```

[标准库检查器](../../tests/integration/check_combined_w4.py)从逐位置摘要独立汇总 KL、困惑度和首选命中，验证每句的教师与基线输出均和原报告一致，同时检查 12 份修改过的报告。`--admission` 专用于本次存档的原生入口记录。统计可以从摘要复算，完整 logits 的来源须重跑模型才能验证。

下列命令以新目录重跑，保持相同的外部输入。第一条实验命令只产生 `selection.json` 和 `quality.json`。[可选原生探测](../../tests/integration/test_combined_w4_admission.py)会重新生成实验镜像，逐项核对预选证据，使用原有公开模拟器入口。分开运行两步，可将临时磁盘用量限制在约 315 MiB 加单词元实验输出。运行结束后删除临时镜像。服务器 CPU 编号仅反映本次调度。换一份模拟器构建时，探测结果中的二进制摘要可能改变。

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 MKL_NUM_THREADS=2
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
oracle="$base/build/model-oracle/bin/python"
sim="$base/runs/accept-0aaad35-20261227/joint-5/build/bin/siant-sim"
set -eu
mkdir -p runs
scratch=$(mktemp -d "$PWD/runs/combined-check.XXXXXXXX")
taskset -c 10,22 nice -n 15 "$oracle" -IB tests/integration/combined_w4.py \
    --models "$m" --output "$scratch/results"
python3 -IBS tests/integration/check_combined_w4.py \
    --models "$m" --baseline "$r" --check "$scratch/results"
taskset -c 10,22 nice -n 15 "$oracle" -IB tests/integration/test_combined_w4_admission.py \
    --models "$m" --check "$scratch/results" --simulator "$sim" > "$scratch/admission.json"
```

本次 Linux 主实验耗时约 402 秒，标准库复算连同原生入口归档核验耗时约 0.57 秒。另行重新生成四个镜像并运行模拟器入口耗时约 132 秒，所得入口记录与首次逐字节相同。三个最小归档文件共 290,048 B。

| 文件 | 字节数 | SHA-256 |
|---|---:|---|
| `selection.json` | 114,933 | `8c527ea3dca630cc1b29dbc13eb496de4dbec2bb3d32023a14033f4e7a074f98` |
| `quality.json` | 173,902 | `50ab45aabd9d54fae6ac5ce7a268c3eebf165eae443dac88316ded6c025a45de` |
| `admission.json` | 1,213 | `ae3c9d8aed94ce6be6d3e1ae8f72be51bc66953c17de9a893c8ee2c42d3c010e` |
