# SmolLM2 强制前缀后生成与实验 EOS

[新运行结果校验入口](../../tools/reference/smollm2_run.py)覆盖 SmolLM2 的 Functional 和 Full 数值运行。可先喂入提示及强制输入，再按最后一个固定输入位置的 logits 开始贪心采样。实验可显式指定词表内的 `eos_id`，模型默认仍为 0。Timing 与显式 `replay_ids` 不在本入口的独立采样验收范围。

## 原因与兼容性

[模拟器配置](../../apps/simulator/siant_sim.py)允许 `forced_ids` 与 `max_new_tokens` 同时非空或非零。[执行器](../../src/runtime/session.cpp)依次提交提示、强制输入、实际采样反馈。旧的[有序 CPU 脚本](../../tools/reference/smollm2_cpu.py)在 `decode` 中拒绝混合模式，又在 `run_metadata` 中要求 EOS 为 0。它的 SHA-256 已用于以往多组数值证据，仍保留原文件和历史入口。

新入口先核对旧参考的 SHA-256 `e6f61459d6810e1dc14c7f661f90659e0e21ee8074942874662174bb14ea79e9`，直接使用其中的 `Image`、`Sequence`、`Validation` 和 `checkpoint_report`。有序算术、精度、权重、逐层检查和比较门槛保持不变。新增逻辑仅负责运行档案和采样协议。

- 固定输入长度为 `len(prompt_ids) + len(forced_ids)`。有生成时首采样位置为固定输入长度减一。达到 EOS 或输出上限时，末次选择只记为输出，不再提交 KV。停止条件优先检查所采样的 EOS，提示和强制输入中的同值词元不触发终止。
- 先核对运行状态、镜像身份及校准标识、实际输入、三段阶段、KV 区间、停止原因和采样时间，再逐位置核对原始记录与摘要、提交批次。后续参考输入来自参考自己计算的首选。模拟器采样 ID 还必须等于它实际 logits 的首选。若有生成且发生数值失配，报告只保留到首差，避免跨不同前缀比较。
- 每份报告沿用 `schema_version=1` 和有序 NumPy 参考标识。新增 `run_adapter` 记录独立运行器名称、运行器与原参考的 SHA-256、实验 EOS、首采样位置和模拟器停止原因。只跑前缀时首采样位置为 null。四份输入文件的摘要均取自实际运行目录。
- 成功返回 0，实验或数据绑定错误返回 2，数值不符写入报告并返回 4。输出必须为新文件。此结果不替代[原生 Transformers 对照](native-sequential.md)，不含实板证据。

## Linux 实测

使用冻结的 W8A8 基准、四节点 Full、pipeline、每节点两窗、摘要账本。联合构建 `joint-5` 的 `siant-sim-engine` SHA-256 为 `0f3d591a8cc85a1f83dc92f4f3fd47b91009dccee75387561189cc3ff4eb1ecd`。单词元样例的提示为 `[504]`，其他三组均为 `[504,3575,282,4649,314]`。下表的“上限”为允许采样的词元数。

| 实验 | 强制输入 | EOS | 上限 | 首采样位置 | 实际输出 | 已提交位置 | 停止原因 | 旧入口退出码 |
|---|---|---:|---:|---:|---|---:|---|---:|
| control | 空 | 0 | 1 | 0 | [6515] | 1 | max_new_tokens | 0 |
| combined | [260] | 0 | 1 | 5 | [3575] | 6 | max_new_tokens | 2 |
| custom-eos | 空 | 260 | 4 | 4 | [260] | 5 | eos | 2 |
| forced-eos | [260] | 260 | 2 | 5 | [3575,282] | 7 | max_new_tokens | 2 |

四组新入口都返回 0，共 19 个位置、2,794,368 项 binary32，逐位差异为零。旧入口在 combined 报 `invalid sampling mode`，两组实验 EOS 报 `expected a numeric greedy decoder run`。control 去掉新增的 `run_adapter` 后所有字段与原入口报告一致。

另用新入口重算 [d4273f8 短程档案](models.md#tiny-与-smollm2)。六份镜像各一组强制和一组贪心，共 12 份、13,236,480 项，均逐位相同。去除新增来源字段后，所有报告逐字段等于原件。[测试](../../tests/integration/test_smollm2_run.py)另有 7 个轻量用例，覆盖仅跑前缀、最末可用位置、采样 ID 为 0 但 EOS 非零、非法停止、反馈、阶段和模型身份等，全部通过。

## 命令

在 Linux 仓库根目录，使用已安装参考依赖的 Python。单独复查一组运行时把 `run` 指向该次输出目录，默认写入 `reference-check.json`。已有报告时请用 `--output` 另存。下面用已保留的 combined 样例，输出放到新的临时目录。

```sh
base=/home/ryan/SiANT_Sim
images="$base/out/models/93efa2f097d5"
v="$base/build/model-venv/bin/python"
run="$base/runs/accept-0aaad35-20261227/review/numeric-worker/runs/generation/combined"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
mkdir -p runs
out=$(mktemp -d "$PWD/runs/verify.XXXXXXXX")
"$v" -IB tools/reference/smollm2_run.py --model "$images/w8a8/manifest.json" \
    --run "$run" --output "$out/reference-check.json"
```

完整测试先运行原入口并核对预期状态，再验证新入口。默认仅在测试期间保存新生成的向量。指定 `--output` 加全新目录可以保留四组现场。实测约 47 秒。最后一条历史兼容复核只读取原始档案，报告写临时目录，实测约 40 秒。时间是本次 Linux 主机运行开销。

```sh
"$v" -IB tests/integration/test_smollm2_run.py
"$v" -IB tests/integration/test_smollm2_run.py \
    --simulator "$PWD/build/release/bin/siant-sim" --images "$images"
"$v" -IB tests/integration/test_smollm2_run.py \
    --historical "$base/runs/d4273f8" --models "$base/out/models"
```
