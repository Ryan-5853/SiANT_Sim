# 在新 Linux 环境恢复 SmolLM2 质量验收

在检出的代码根目录操作。清单检查用 CPython 3.10 及以上版本的标准库读取已有文件，不联网、不生成模型、不需要板卡。模型权重、Python 环境和运行报告由外部提供。用同一版代码及原始字节恢复，JSON 重排、换行变化也会改变摘要。

## 先确定两个入口

- `SIANT_QUALITY_MODELS` 是质量复核的独立根目录，包含原始 SmolLM2-135M、六个镜像、四份历史报告和五份搜索或校准文件。直接指定它，不能从单个镜像的 `MODEL_DIR` 推断。
- `SIANT_QUALITY_REPORT` 指向[独立复核报告](quality-audit.md)的实际文件。大小为 514,988 B，文件名可变。`quality-01.json` 是旧基准报告，大小为 13,627 B，两份都要保留。

[只读检查器](../../tests/integration/check_quality_restore.py)复用[冻结登记表](../../tests/integration/quality_audit_assets.py)和[模型文件规则](../../tools/models/siant_image.py)。没有任何外部文件也可以先列出完整清单，逐项给出作用域、相对路径、字节数、SHA-256 和用途。

```sh
python3 -IBS tests/integration/check_quality_restore.py --list
```

表中的 `models` 相对质量根目录，`repository` 相对源码根目录，`report/quality.json` 表示单独指定的重算报告。受检的 33 个 `models` 文件共 1,341,655,590 B，另有仓库自带的 `configs/models/smollm2-corpus.json` 与 `configs/models/channel-balance.json`。文件总大小按路径计数，多个名称可能共用同一物理文件。

## 从模型手册的工作目录恢复

已有完整目录时直接使用它，跳过映射。以下为已有 Linux 环境的两个入口，新机可替换为自己的绝对路径。

```sh
SIANT_QUALITY_MODELS=/home/ryan/SiANT_Sim/out/models
SIANT_QUALITY_REPORT=/home/ryan/SiANT_Sim/runs/d5-quality/quality.json
```

若按[模型手册](models.md#在-linux-复现)生成了 `$d`，则按下表对照。每个镜像目录都要有 `manifest.json`、`weights.bin`、`tokenizer.json` 三个普通文件。

| 手册中的来源 | 相对 `SIANT_QUALITY_MODELS` 的位置 | 内容 |
|---|---|---|
| `$src` | `sources/smollm2-135m-93efa2f097d5/` | 原始模型的六个文件，含 `model.safetensors` 和分词器 |
| `$d/canonical` | `93efa2f097d5/` | `f32/`、`w8a8/`、`w4a8/` |
| `$d/quality.json` | `quality-01.json` | 原始基准对照报告 |
| `$d/balanced` | `smollm2-channel-v1/` | `w8a8/`、`w4a8/`、对应的 `w8a8-quality.json`、`w4a8-quality.json`，以及 `search/` 中的 `search.json`、`w8a8.json`、`w4a8.json` |
| `$d/fitted` | `smollm2-w4-row-v1/` | `w4a8/`、`w4a8-quality.json` 和 `search/` 中的 `search.json`、`steps.f32` |

下面的例子沿用手册中的绝对路径变量 `d` 和 `src`，并要求这两个目录长期保留。它在 `$d` 内新建空目录，目录级链接复用权重，小报告用同一文件系统上的硬链接。文件本身须为普通文件，不能用文件级软链接。若旧报告只读存放在另一文件系统，可将最后一个 `ln` 换成 `cp -n`，仅复制这份小报告。

```sh
set -eu
: "${d:?set d to the absolute manual output directory}" "${src:?set src to the absolute source directory}"
SIANT_QUALITY_MODELS=$(mktemp -d "$d/quality-inputs.XXXXXXXX")
mkdir "$SIANT_QUALITY_MODELS/sources"
ln -s "$src" "$SIANT_QUALITY_MODELS/sources/smollm2-135m-93efa2f097d5"
ln -s "$d/canonical" "$SIANT_QUALITY_MODELS/93efa2f097d5"
ln -s "$d/balanced" "$SIANT_QUALITY_MODELS/smollm2-channel-v1"
ln -s "$d/fitted" "$SIANT_QUALITY_MODELS/smollm2-w4-row-v1"
ln "$d/quality.json" "$SIANT_QUALITY_MODELS/quality-01.json"
```

从头重建时也可直接让手册的 `base`、`bal`、`fit` 对应上表目标目录，`smollm2_quality.py` 的输出指向新根下的 `quality-01.json`。手册中该命令在记录环境返回 4，仍写出报告，须单独记录并核实原生数值差异。搜索、归约或环境变化可能产生另一份有效实验数据，摘要不一致时须分开保留，不能替换冻结档。

## 检查与复算

```sh
python3 -IBS tests/integration/test_quality_restore.py
python3 -IBS tests/integration/check_quality_restore.py \
  --models "$SIANT_QUALITY_MODELS" --report "$SIANT_QUALITY_REPORT"
```

尚未取得独立重算报告时，可省略 `--report`，仍会检查全部 35 个输入文件。检查器先核对文件类型和大小，再按 1 MiB 分块核验内容。逐项输出缺失、类型、大小或摘要错误，发现问题返回 1。`--json` 将完整清单与结果写到标准输出。`--list --json` 中 `verified` 为 `null`，表示只列清单。36 项均通过仅表明文件与冻结档一致。

以下真实目录测试需在可写的工作目录执行。它临时建立上表的映射，校验全部文件，再只改动临时副本中旧报告末尾的一个字节，确认恰好报告 `quality-01.json` 摘要错误。退出时清理临时目录。

```sh
python3 -IBS tests/integration/test_quality_restore.py \
  --models "$SIANT_QUALITY_MODELS" --report "$SIANT_QUALITY_REPORT"
```

再运行[原有统计复核](../../tests/integration/check_quality_audit.py)，校验报告中绑定的源码、分割、量化选择、逐句结果和反例。

```sh
digest=f6233e7d1a0d7f2c6a354c0919161bc3de49932633a7c634706c4add1ce23d5b
python3 -IBS tests/integration/check_quality_audit.py \
  --models "$SIANT_QUALITY_MODELS" --check "$SIANT_QUALITY_REPORT" --sha256 "$digest"
```

需要重建独立报告或验证原始分数时，按[质量复核步骤](quality-audit.md)在外部准备 Linux x86_64 CPython 3.10 的 [CPU 参考环境](../../tools/reference/framework-requirements.txt)，包含 PyTorch 2.8.0+cpu、Transformers 4.52.4、NumPy 1.26.4、tokenizers 0.21.4 和 safetensors 0.5.3。将其中的 `models` 设为 `"$SIANT_QUALITY_MODELS"`，输出使用全新路径。主比较统一两线程，历史按行拟合保留四线程兼容口径。保留 `numeric_valid=false` 的原生差异和固定集、留出集的质量结论，硬件实测另行验收。
