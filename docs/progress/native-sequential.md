# SmolLM2-135M 首词起逐位置原生 F32 对照

**四组原生比较都未通过逐项门槛。** 这次补测覆盖 [D5](../../README.md#已确认的决策) 的原生计算路径。固定基础版权重 `93efa2f097d58c2a74874c7e644dbc9b0cee75a2`、有序 binary32 参考和既定阈值。原生值和有序值先转为 binary64，逐项判断绝对差是否大于 `0.0001 + 0.001 × abs(有序值)`。未修改模拟器、参考、库内算术、输入语料或阈值。

## 实验条件

[原生前向驱动](../../tests/integration/sequential_native.py)在 Linux 上读取原始 BF16 权重，使用 Transformers 4.52.4、PyTorch 2.8.0+cpu、NumPy 1.26.4 和 eager F32。算子内、算子间各用一个线程。每条路径从空缓存开始。位置、层、坐标和词元 ID 均从 0 起算。

- **逐词**指每次传入形状 `[1, 1]` 的 `input_ids`，从位置 0 起即如此。每次 `forward` 设置 `use_cache=True`，传入上一调用的 KV。逐层检查缓存长度达到当前位置加一。长度 512 时调用 512 次，逐次保留全词表 49,152 个 logits。全部输入位置都参与比较，包括前四行 logits。
- **无缓存**只用于长强制输入。一次传入形状 `[1, 512]` 的相同 512 个 ID，设置 `use_cache=False`。两种调用形状可能改变线性归约和其他算子舍入。两路差异不能单独归因于 KV 缓存。
- 短强制输入为 `504 3575 282 4649 314 7042 30`。长强制沿用 [512 个位置的循环语料](models.md#512-个位置与上界)。这两条逐词路径的前七步输入、两侧逐位置摘要和排名均相同。
- 贪心路径只从前五个提示 ID 出发，在读取有序贪心历史前独立完成前向。从位置 4 开始按原始 logits 取最大项，并列取较小 ID，508 个选择中前 507 个反馈为实际输入，最后一个只采样。没有提前 EOS。贪心与强制逐词路径的前五步相同，位置 5、6 的贪心输入为 260、3575。驱动要求实际历史与有序档案一致。分叉或提前终止时中止同历史比较。

每组先跑一次完全不挂钩的前向，再从头运行带观察器的前向。两轮都请求原生隐藏状态，按字节摘要比较全部 logits、31 组返回的隐藏状态、缓存路径的最终 30 层 K/V，并直接比较输入和采样 ID。观察器复制实际旋转函数的输入和输出及模型块数据，返回原生结果，结束后移除。四组均通过这项对照。未挂钩的前向不公开每个内部检查点。

## 结果

逐位置按层核对 `q、q_rope、k、v、heads、h、x` 共 97,920 项和全词表 49,152 项。每位置共 147,072 项。首选列包含提示位置，强制输入的首选不回填。

| 归档字段 | 路径 | 超差 / 总项数 | 含超差的位置数 | logits 超差 | 首选相同 / 位置数 |
|---|---|---:|---:|---:|---:|
| `short` | 短强制逐词 | 26 / 1,029,504 | 2 | 16 | 7 / 7 |
| `greedy` | 贪心逐词 | 318 / 75,300,864 | 50 | 20 | 512 / 512 |
| `forced` | 长强制逐词 | 85 / 75,300,864 | 54 | 16 | 512 / 512 |
| `forced_uncached` | 长强制无缓存 | 90 / 75,300,864 | 56 | 17 | 512 / 512 |

长程按 **0–127、128–255、256–383、384–511** 分段，贪心超差依次为 221、36、33、28 项。长强制逐词为 36、14、14、21 项，无缓存为 46、12、15、17 项。两条长强制路径按位置、层、字段和下标取交集，共有 54 个相同的超差坐标。贪心 508 次选词均与有序参考相同，其中 507 次回填到下一位置，原生最小前两名间距约 0.05174446，出现在位置 10。

四组首差均为位置 0、第 12 层前馈残差 `x[116]`。逐词路径原生值约 −0.04499474168，有序值约 −0.04514696449，绝对差约 0.000152223，允许约 0.000145147。层级的 `layer_producer_batch` 指该层最终提交，不能直接当作任意内部字段的生产批次。

若分别在有序值和原生值周围按同一公式取容许区间，两区间的间隔可用有理数精确复算。以下各组的最大正间隔均大于零，表示该坐标没有一个数能同时落入这两个区间。此诊断不改变以有序值为参考的原始判据。

| 路径 | 位置 | 层及坐标 | 绝对差 | 允许差 | 两区间正间隔 |
|---|---:|---|---:|---:|---:|
| 短强制逐词 | 0 | 29 层 x[240] | 0.000267982 | 0.000125991 | 0.000016268 |
| 贪心逐词 | 37 | 28 层 h[199] | 0.000982493 | 0.000229087 | 0.000523337 |
| 长强制逐词 | 511 | 29 层 x[271] | 0.000251170 | 0.000116990 | 0.000017442 |
| 长强制无缓存 | 288 | 29 层 x[17] | 0.000915527 | 0.000299829 | 0.000316785 |

[原始七位置双线程整段比较](models.md#外部框架对照未全部通过)仍有 20 项超差。[长程原生比较](sim.md#d5-长序列有序-f32-与原生框架对照)的单线程七位置整段比较有 23 项超差，贪心历史无缓存有 255 项，有缓存的 `generate` 从五词提示开始，有 250 项且缺前四行 logits。各次的调用形状和覆盖项数须分开报告。替换计算函数后的[有序干预](models.md#在-transformers-中逐类对齐运算)只用于解释差异。此次没有精度修复或真机测量。

## 复核和重跑

在本仓库的 Linux 根目录执行。原始报告为 1,029,059 B，以下路径可替换为相同 SHA-256 的归档副本。报告保留全部超差坐标、两侧数值与允许差，逐步摘要、首两名及其 F32 编码，各字段极值，每 128 个位置的统计，以及模型、来源和驱动程序摘要。报告不含全部激活。

```sh
base=/home/ryan/SiANT_Sim
report="$base/runs/accept-0aaad35-20261227/review/numeric-worker/runs/experiment.json"
digest=3eadc8d5a80125450fe7b7085412517f45c01ae9c7b715924c34118a27dbc5d8
python3 -IBS tests/integration/test_sequential_native.py
python3 -IBS tests/integration/check_sequential_native.py --check "$report" --sha256 "$digest"
```

[独立检查器](../../tests/integration/check_sequential_native.py)只依赖 Python 3.10 以上标准库和当前仓库源码。实测 [7 个小测试](../../tests/integration/test_sequential_native.py)通过。报告验真同时对内存副本逐项改动门槛、输入来源、形状、观察结果、边界、极值或排名等，16 个反例均因预期原因被拒绝。成功返回表示归档与校验一致，输出保留 `archive_valid=true` 和 `numeric_valid=false`。要逐值复算所有未超差项，还须用原始模型和档案重跑。

重跑使用[既有离线框架环境](models.md#环境与模型)和 `runs` 下三份有序档案。每份都读取摘要已锁定的 `reference-check.json` 与 `validation.json`，分别来自 `d4273f8/canonical/f32-forced/run`、`53155b3/greedy/canonical-f32/full` 和 `d4273f8/contexts/canonical-f32/full`。同一有序长强制档案供两条路径共用。新建输出路径，保留旧报告。

```sh
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
mkdir -p runs
d=$(mktemp -d "$PWD/runs/sequential.XXXXXXXX")
taskset -c 22 nice -n 14 "$base/build/model-oracle/bin/python" -IB \
    tests/integration/sequential_native.py \
    --source "$base/out/models/sources/smollm2-135m-93efa2f097d5" \
    --runs "$base/runs" --output "$d/experiment.json"
python3 -IBS tests/integration/check_sequential_native.py \
    --check "$d/experiment.json" --sha256 "$digest"
```

CPU 22 和 nice 14 是本次服务器的负载安排。其他主机的指令集、数学库和线程配置可能影响逐位结果。摘要改变时保留新旧证据并检查差异。
