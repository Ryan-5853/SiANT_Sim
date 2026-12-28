# 基础 W8A8、W4A8 的 512 位置闭环复算

[早期 Full 记录](models.md#五个提示词元开始的闭环生成)已经由独立有序 CPU 逐项核过。每个映像的 75,300,864 项 binary32 和 508 次选词均无差异。[连续宿主 C](acceptance.md#宿主-c-固件连续生成到-512-位置)的两种调度通过读回字节摘要关联到 Full。本页提供新机的小档复算入口，免去恢复两份共 1,777,884,147 字节的 `validation.json`。

[独立复算程序](../../tests/integration/check_ordered_greedy_512.py)使用原有序 CPU 的 `Sequence.step` 运行完整模型。只给前五个输入 `[504,3575,282,4649,314]`。从位置 4 起使用自身 logits 做 `argmax`，同分取 ID 较小者。位置 4 到 510 的 507 个选择送回下一步，位置 511 的选择保留为最后一词。基准轨迹没有 EOS，出现 0 即报告该位置失败。归档读取放在计算全部 512 步之后，生成函数没有参考答案入口。

## Linux 复验

使用 `SIANT_REFERENCE_PYTHON` 对应的项目 Python 环境，本次为 Python 3.10.12、NumPy 1.26.4、glibc 2.35。保留原有序实现的 `libm.so.6`、逐步舍入和整型点积要求。轻测无需归档或权重。

```sh
"$SIANT_REFERENCE_PYTHON" -IB tests/integration/test_ordered_greedy_512.py -v
```

完整复验设置 `MODELS` 指向基础映像目录 `93efa2f097d5`，每种精度下保留 `manifest.json`、`tokenizer.json`、`weights.bin`。脚本验证模型清单、分词器、权重和有序 CPU 源码身份。另将 `RUNS` 指向按以下相对路径恢复的只读目录。两个精度合计需要 11 份 JSON，共 3,918,761 字节。表中 P 分别取 `w8a8`、`w4a8`，S 分别取 `paired`、`pipeline`。

| 相对路径 | 份数 | 核验内容 |
|---|---:|---|
| `dc076eb/long/full512.json` | 1 | 原 Full 的 pipeline、resident 轨迹与每步数值摘要 |
| `dc076eb/long/summary.json` | 1 | 宿主 C 两调度原件 SHA-256 与 Full 索引绑定 |
| `dc076eb/long/canonical-P-S.json` | 4 | 宿主 C 使用 stream 的实际输入、每步读回、选词和完整检查点 |
| `3c78dcc/attention/summary.json` | 1 | Full 索引与两套 KV 元数据绑定 |
| `3c78dcc/attention/vectors/canonical-P/metadata.json` | 2 | 原 Full 提取的整张 K 表和 V 表字节摘要 |
| `ba4c83e/P/52000000.json` | 2 | 额外 wave 实验的每步输入、首选、检查点、logits 和 KV 摘要 |

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
for p in w8a8 w4a8
do
  "$SIANT_REFERENCE_PYTHON" -IB tests/integration/check_ordered_greedy_512.py \
    --precision "$p" --models "$MODELS" --runs "$RUNS" || exit 1
done
```

程序只读资产，每 128 个位置向标准错误报告一次进度。每种精度核验全部通过后标准输出一行 JSON。若需留档，按精度分别保存为 `ordered-greedy-512-P.json`。失败没有成功摘要。脚本不重新启动模拟器、计算时序或写出原始张量。

## 对照口径

* 每位置按[固件次序](../../tests/integration/replay_reference.py)依次打包 30 层的 Q、旋转后的 Q、三头各自的 K 后 V、注意力输出、h 和 x，随后是 49,152 项 logits。每层 13,056 字节，每位置 588,288 字节，均为小端 binary32。每步分别算全行及全词表 SHA-256，独立从原字节取前两名和码字。全程合计 301,203,456 字节，其中 logits 为 100,663,296 字节。核对每个位置、输入 ID、采样轨迹、负零坐标及各档已记录的总摘要。
* KV 按位置、层、头、K 后 V、通道排列，每步 46,080 字节。`kv_sha256` 覆盖全部 23,592,960 字节。`kv_steps_sha256` 覆盖 512 个依序拼接的 32 字节 KV 摘要。额外 wave 使用 paired、stream 和 52,000,000 B/s，仅读取其数值字段交叉核销。它的计划及耗时不能替代基准记录。
* 从有序 CPU 保留的真实历史分别重排 `[30,3,512,64]` 的 K 和 V，和 Full 元数据中两个矩阵摘要比较。`residual_sha256` 按层 0 到 29 排列，每层分别按位置、通道累计两次残差 h 和 x。另留 0、4、5、127、128、255、256、383、384、511 的行摘要与前两名便于复查。
* 小档复核通过每步摘要对照全部字节，能把不一致定位到来源、位置和摘要字段。恢复单个错误元素仍需对应的原始数据。这里没有重新逐项读取历史 Full，没有覆盖 F32 或量化变体，也不判定原生 Transformers 容差、模型质量、硬件或实时性能。

## 本次结果与额外逐层对照

2026-12-28 在 Linux 离线运行，CPU 12 和 18 各一进程，nice 19。两种精度从 13:40:56 UTC 开始，均通过上述全部核验。每种精度均选词 508 次，反馈 507 次。W4A8 重现了四个负零，位置和该行 F32 下标分别为 `(10,69472)`、`(58,14145)`、`(135,43562)`、`(349,40007)`。W8A8 无负零。耗时是复验进程墙钟。

| 精度 | 完成时间 UTC | 用时 | 峰值 RSS | 最后一词 | 摘要字节数 |
|---|---|---:|---:|---:|---:|
| W8A8 | 13:45:30 | 273.23 s | 323,664 KiB | 30 | 10,105 |
| W4A8 | 13:45:29 | 272.75 s | 375,828 KiB | 1798 | 10,153 |

两份标准输出含末尾 LF 的 SHA-256 依次为 `077b7e0e183feffed30b5337be6b69073a1e6f7a81e439fef22611b7e6371c68`、`6652365642302c74fef9af8a1daebae91fd3697fe95163f6fd1d5572965e753b`。六项轻测通过，含同分与负零、末层 x 的 1 ULP 变化、K/V 及头顺序、提前 EOS、形状和来源反例。缺少清单、错误精度的命令另行验证，分别返回 1、2，均无标准输出和生成物。

另与[第 0 层真实观测](quantized-layer0.md)的 h、x 摘要核对，两种精度均一致。下列命令把两份 CPU 报告与模拟器侧独立从归档提取的逐层残差及 KV 摘要关联。设置 `CPU_REPORTS` 为上文两份 JSON 所在目录，`SIM_PROOF` 指向模拟器侧证据。本次对照使用 `accepted-255.json`，SHA-256 为 `71c953c4fcbb89d225c13a3c956e0125581ae2d2c93c97dbc3cb2e06808eda15`。两精度的 30 层各自 h、x 和两种 KV 顺序全部一致。这里核对的是完整 512 位置的数值摘要，不能由此推断每条 HAL 路线均有全程覆盖。

```sh
python3 -IBS - "$CPU_REPORTS" "$SIM_PROOF" <<'PY'
import json, sys
from pathlib import Path

path = Path(sys.argv[1])
proof = json.loads(Path(sys.argv[2]).read_bytes())
for p in ("w8a8", "w4a8"):
    cpu = json.loads((path/f"ordered-greedy-512-{p}.json").read_bytes())
    sim = proof["cases"]["canonical-"+p]
    for field in ("positions", "image_sha256", "checkpoints_sha256", "logits_sha256",
                  "kv_bytes", "keys_sha256", "values_sha256", "kv_sha256", "kv_steps_sha256"):
        if cpu[field] != sim[field]:
            raise ValueError((p, field))
    layers = [dict(layer=i, **r) for i, r in enumerate(cpu["residual_sha256"])]
    if len(layers) != 30 or layers != sim["residual_sha256"]:
        raise ValueError((p, "residual_sha256"))
    print(p, "matched 30 layers and both KV orders")
PY
```
