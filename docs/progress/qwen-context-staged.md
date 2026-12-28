# Qwen 上下文复测的临时目录与发布

`tools/experiments/qwen_context_staged.py` 供 Linux 上新建 W8A8/W4A8 强制输入档案。它调用 `qwen_context.py` 的原始 `scan`，保留原参数、容量检查、独立有序参考和成功目录格式。原入口及 `tests/simulator/qwen_greedy_reference.py` 与 `89802a2` 一致。

原始流程在写完 `run/logits.bin` 后才执行独立参考。每个位置有 248,320 个 F32，512 个位置共 508,559,360 字节。若参考失败，原入口仍留下该文件，修正参数后不能复用同名目录。新入口在目标的父目录下创建一个私有临时目录，失败时随 Python 上下文退出回收，标准错误保留失败原因。若参考报告了数值差异，额外打印首个坐标、失配计数和 logits 摘要。磁盘仍需容纳一份完整档案。

## 运行和复核

使用[已有 Qwen 资源和 Python 环境](models.md)。设 `q` 为 Qwen 环境的 Python 路径，`BUILD` 为构建目录，`MODELS` 为含 `qwen-decoder-v1` 等目录的模型根，`OUT` 为本次新建的目标目录。示例只运行 1 个位置。正式长度由 `--positions` 指定，范围为 1 到 512，默认 512。

```sh
python3 -IBS tests/integration/test_qwen_context_staged.py
"$q" -IB tools/experiments/qwen_context_staged.py \
  --generator "$BUILD/bin/siant-qwen-generate" --precision w4a8 --positions 1 \
  --stack "$MODELS/qwen-decoder-w4a8-v1" --decoder "$MODELS/qwen-decoder-v1" \
  --output "$OUT"
"$q" -IB tests/simulator/qwen_greedy_reference.py \
  --run "$OUT/run" --decoder "$MODELS/qwen-decoder-v1"
```

轻量测试无需模型或 NumPy。最后一条命令单独重算独立参考，会再次读取 F32 快照。常规发布会自动从临时路径和正式路径分别读取 `context-report.json`、四个相对路径文件的摘要以及原始 logits。二进制分块核验，无需复制。两次核验均通过才输出原流程的标准输出。

## 文件归属和边界

- 拒绝已有文件、空目录和悬空符号链接。用 Linux `renameat2(RENAME_NOREPLACE)` 独占发布，执行期间出现同名目标也会拒绝。系统接口不可用、文件系统不支持或跨设备重命名均报错，保留已有对象。
- 发布前失败只清理本次私有临时目录。原路径本来不存在且仍可用时，可修正参数后直接重试。发布成功后目录归调用者所有。若随后回读失败，进程返回非零并标明目录已保留，请先检查该路径。
- 收到普通 SIGTERM 时，Python 信号处理器触发退出和清理。阻塞的原生调用可能延后处理。SIGKILL、断电和文件系统故障仍可能留下临时目录。该入口不扫描、移动或删除过去的档案。

## 已验证的范围

Linux CPU 单核上执行了 8 项轻量测试，覆盖独立参考失败后同名重试、写入中断、已有及并发新建目标、接口缺失、跨设备拒绝、发布前损坏和发布后回读异常。另用合成子进程在写入部分文件后触发 SIGTERM，返回 143，临时目录已回收。

W4A8 单位置实测中，缺少参考解码器时原入口留下 993,280 字节的 logits，新入口失败后没有目标或临时残留。修正后同路径发布成功，再次运行拒绝覆盖。发布后的独立参考重算与 `reference.json` 逐字节相同。另一次新目录复测的 9 个文件也全部相同。该位置 logits SHA-256 为 `8718194a563983638e45ed1b043ef338655952d8391e48b085c94fcc898ecb1f`。

另对 `89802a2` 的两份 512 位置档案逐项检查，JSON 未含运行目录绝对路径。每份档案中的 `run/manifest.json`、`run/result.json`、`run/layout.json`、`reference.json` 和 logits 摘要均通过回读。旧档只做了只读复核，未重跑 512 位置模型。
