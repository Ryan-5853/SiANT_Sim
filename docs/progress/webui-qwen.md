# Qwen3.5 单目录贪心记录复核

管理台沿用 `--simulation`。在仓库根目录选择一个精度的目录或该目录的
`result.json`，启动后进入 `/#/simulation`。切换精度需要以另一目录重新启动。

```sh
Q=runs/7fe1345/qwen-greedy-512
node apps/manager/server.mjs --simulation "$Q/w8a8"
```

## 页面读法

- 超过 32 个位置的单组贪心记录每页 16 行。输入从零计数的位置，按 Enter 定位。
  在位置框中用 Home / End 到首末行，Page Up / Page Down 移动 16 行，↑ 加一、↓ 减一。
  “展开全部 ID”可在各个只读框里选取并复制完整提示、输入、生成或 Top-1 序列。
- 示例提示占 5 个输入位置。0–3 只预填，4 的 Top-1 成为 5 的输入。
  两种精度各提交 512 个位置，选词 508 次，其中 507 次反馈。511 的末词保留在
  生成序列中，没有对应的第 513 个输入。只预填的报告没有选词。
- 单目录仍读取 `manifest.json`、`result.json`、`layout.json`。如果同目录还含
  `reference.json`，管理台要求它符合 `siant-qwen-greedy-1`，上限 1 MiB。
  损坏、混档、缺项或不一致将使导入失败。缺少整个可选文件时仍显示“无独立参考”。
  旧四路对照的 `*.ref.log`、强制输入和短序列展示保持原入口。

“参考档字段一致”表示程序核对了三份运行文件的原文摘要、模型和脚本清单标识、
空间布局、逐行 Top-1、前两名分值的排序、反馈关系、停止条件及 CPU 状态清单格式。
“归档声明差异 0”来自归档。网页不引入外部参考档摘要，不重读权重或 logits，
不验证所有逐行 logits 摘要的原始数据，也不重算数值。接口在
`entries[0].greedy_reference` 单列该证据，保留 `numeric_checked=false`、
`numeric_valid=null`。这些软件记录没有原生执行对照、状态对照、模拟时钟或实板验收结论。

## 独立复验

在包含 7fe1345 检查器的源码树里，可用独立取得的摘要复核正式小档。
这里的两个值只用于指定发布件的复验。管理台不会据此把本地同名文件直接标为可信。

```sh
Q=runs/7fe1345/qwen-greedy-512
python3 -IBS tests/integration/check_qwen_greedy_512.py --precision w8a8 --check "$Q/w8a8" \
  --sha256 16f8893253439b53f4e97d37ed3d57942a05faa599f59014eb3a3a4c73eba533
python3 -IBS tests/integration/check_qwen_greedy_512.py --precision w4a8 --check "$Q/w4a8" \
  --sha256 1023ea88216708ac60db5d5da2044ba7d4ce7c988383611d5039d0384a05f119
SIANT_WEBUI_QWEN_GREEDY="$Q" node --test --test-concurrency=1 --test-name-pattern='^Qwen' \
  tests/webui/qwen.test.mjs tests/webui/browser.test.mjs
```

浏览器测试沿用管理台已有的 Node 和 Chromium 依赖。省略环境变量时只用合成记录。
本轮合成 10 项、指定双精度发布件 11 项通过。1440 与 320 像素宽度逐行核对输入、
Top-1、去向、键盘定位和完整 ID，另覆盖 32 / 33 位置边界、混档及损坏副本。
