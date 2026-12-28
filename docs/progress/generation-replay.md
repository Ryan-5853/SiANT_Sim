# SmolLM2 采样归档的迁移复验

`744dd9c` 的四个原配置都把硬件文件指向旧验收工作目录。该路径不随交付包迁移。[原采样测试](../../tests/integration/test_smollm2_run.py)从仓内模板构造实验，[原运行器](smollm2-run.md)可以核验已有实验的完整数值目录。要从历史小档直接重放并逐项核对，使用[迁移入口](../../tests/integration/replay_smollm2_generation.py)。它保持两份旧程序和历史档案原字节。

## 所需输入

使用 Linux 上的 Release 构建和 `SIANT_REFERENCE_PYTHON` 参考环境。本次环境为 Python 3.10.12、NumPy 1.26.4、tokenizers 0.21.4。需要当前仓库的 `configs/hardware/lab-4.json`、基础 W8A8 的 `manifest.json`、`weights.bin`、`tokenizer.json`，以及以下 17 份小档，共 85,924 字节。`RUNS` 为 `744dd9c` 的父目录。四组 NAME 分别为 `control`、`combined`、`custom-eos`、`forced-eos`。

| RUNS 下相对路径 | 份数 |
|---|---:|
| `744dd9c/files.json` | 1 |
| `744dd9c/generation/NAME.json` | 4 |
| `744dd9c/generation/NAME/manifest.json` | 4 |
| `744dd9c/generation/NAME/summary.json` | 4 |
| `744dd9c/generation/NAME/reference-check.json` | 4 |

`IMAGES` 为基础映像目录 `93efa2f097d5`，`BUILD/bin` 应同时有 `siant-sim`、`siant-sim-engine` 和正常的构建产物。首行是独立的标准库轻测。

```sh
python3 -IBSO tests/integration/test_replay_smollm2_generation.py -v
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  "$SIANT_REFERENCE_PYTHON" -IBO tests/integration/replay_smollm2_generation.py \
  --images "$IMAGES" --simulator "$BUILD/bin/siant-sim" --runs "$RUNS"
```

所有输入只读。每一组都在私有临时目录运行，逐组回收，子程序进度送标准错误。四组全部通过后标准输出才有一行 JSON。无需恢复旧工作树、原始数值向量、计划或账本原文。清理复用[精简运行器](../../tools/experiments/decoder_suite.py)的 Linux 进程管理，覆盖普通子程序失败、超时和可捕获的 INT、TERM。断电、SIGKILL 和长期内核阻塞不在回收保证内。

## 核对范围

* 先检查 `files.json` 的 SHA-256 为 `0ad903e264197cef28b282cc68153ce495fd46687c49d12ca8c48db248e9bfa0`，其余 16 个文件逐一核销。旧参考报告必须绑定同一组清单、摘要和验证数据，同时绑定现用采样适配器与有序 CPU 源码。
* 检查仓内硬件配置 SHA-256 为 `6c20fbdc6d26a86b2aa5a3d59bd09a228f8767b53fce49ebc55a755aadd2b6e3`，内容与旧清单逐字段相同。每组复制该文件，给模拟器提供本地 `lab-4.json` 和显式指定的基础映像，绝不解析旧配置里的两个路径。仅改动这两个输入路径，实验的其余内容沿用原配置。
* 对比清单时只接受 `experiment.hardware`、`experiment.model` 两个记录路径和 `build.revision` 变化。模拟器对绝对模型文件路径只记文件名。编译器、版本、构建类型和平台仍须相同。摘要只允许正整数 `wall_time_ns` 变化，它记录本次主机运行时长。仿真时间、逐步生成、停止、批次范围、计数和账本 SHA-256 仍须相同。各次 `result.json` 必须与同次 `summary.json` 字节相同。
* 新生成的 `plan.json`、`validation.json`、`validation-summary.json` 均逐文件匹配旧清单的 SHA-256。原有序参考程序按实际运行目录重新校验。参考报告中的清单和摘要 SHA-256 必须分别对应新原件，其他字段完整核对，包括基准容差、采样位置、词元、文本和每步原始分数比较。
* 输出的 `original` 与 `replay` 分开记录两次配置来源、修订号、主机运行时间和各自报告摘要。`matching_sha256` 记录三份完全相同的数据摘要。实际主机时间和输入路径变化会使新报告的 SHA-256 随之变化，复验按以上字段判断。

## Linux 实测

2026-12-28 在 CPU 18、nice 18、构建 `04fc1c4b79c1` 上，以只含 17 个输入文件的全新目录执行 `-IBO`。确认旧硬件路径不可达。用时 42.12 秒，共 19 个位置、2,794,368 项 binary32，逐位差异为零。合计 270,142 批，账本参与摘要的逻辑字节数为 381,982,535。未产生全量账本文件。

| 组别 | 已提交位置 | 选词 | 停止原因 | 批次 |
|---|---:|---|---|---:|
| control | 1 | 6515 | max_new_tokens | 14,218 |
| combined | 6 | 3575 | max_new_tokens | 85,308 |
| custom-eos | 5 | 260 | eos | 71,090 |
| forced-eos | 7 | 3575、282 | max_new_tokens | 99,526 |

此次联合摘要 `generation-replay-744dd9c.json` 为 8,833 字节，SHA-256 为 `a32600f879eabb4ed0034f542718569c5c2f8c4a06bc7d9fefe4cb565e8ddda7`。五项轻测在普通模式与 `-O` 均通过。另在真实迁移副本上分别改变配置、清单、摘要与参考报告字节，均在启动模拟器前返回 1。一次实测仅对本次启动的重放入口发送 TERM，返回 143。失败时标准输出为空，成功与失败后私有临时目录均无残留。结果仅适用于这四组有序 W8A8 Full 验收。
