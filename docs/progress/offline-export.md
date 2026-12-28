# Linux 离线模型导出与中断恢复

在 Linux 需要用 `SIGTERM` 停止导出时，用[离线入口](../../tools/models/offline_export.py)执行下表命令。沿用[模型手册](models.md#在-linux-复现)中的 Python 环境和路径。仅当确实需要新镜像时才导出。已有输出可以直接按下文核验。

| 参数 | 固定脚本及操作 | 环境 |
|---|---|---|
| `smollm2` | `tools/models/smollm2.py convert` | SmolLM2 转换环境 |
| `channel` | `tools/models/channel_convert.py` | SmolLM2 转换环境 |
| `row` | `tools/models/row_convert.py` | SmolLM2 转换环境 |
| `qwen` | `tools/reference/qwen_attention.py export` | Qwen 参考环境 |
| `qwen-quant` | `tools/reference/qwen_quant.py` | Qwen 参考环境 |

启动器只接受表中五个名字，同一解释器执行仓库原脚本。输出路径和其余参数继续交由原脚本处理。直接运行原入口的行为不变。下载、单独校准、质量实验和任意脚本都不在此入口的范围内。

## 有中断风险的导出

在源码根目录按需选择单条执行。变量沿用模型手册，其中 `v` 和 `q` 分别是两个环境的 Python 解释器，`src` 和 `qsrc` 是本地原始模型目录，`base`、`bal` 和 `fit` 分别是基准、通道和按行拟合目录。`stack` 是 Qwen F32 解码器目录。每次 `--output` 必须指向尚不存在的目录。示例假定相关输入镜像、幂表或行尺度已经就绪。

```sh
entry=tools/models/offline_export.py
"$v" -IB "$entry" smollm2 --source "$src" --precision f32 --output "$base/f32"
"$v" -IB "$entry" channel --base "$base/f32/manifest.json" --precision w8a8 \
    --powers "$bal/search/w8a8.json" --output "$bal/w8a8"
"$v" -IB "$entry" row --base "$base/f32/manifest.json" \
    --steps "$fit/search/steps.f32" --output "$fit/w4a8"
"$q" -IB "$entry" qwen --decoder --source "$qsrc" --output "$stack"
"$q" -IB "$entry" qwen-quant --decoder "$stack" --precision w4a8 --output "$d/qwen-decoder-w4a8-v1"
```

## 收到终止信号后

原转换器在目标父目录中新建私有暂存目录，完成后用目录重命名发布。Python 默认收到 `SIGTERM` 会直接终止。新入口收到普通 `SIGTERM` 时在 Python 主线程抛出退出状态 143，让已进入的 `TemporaryDirectory` 上下文自行清理暂存目录。清理期间重复的 `SIGTERM` 会被忽略。启动器不扫描、不猜测其他进程生成的临时目录，也不会删除既有文件或主动回收历史残留。

1. 等进程退出，先检查指定目标。若尚未发布且输出路径不存在，可在确认输入和空间条件后重试同一条命令。转换不支持从部分镜像续写。
2. 若在目录重命名完成后收到信号，即使退出状态为 143，完整目录也可能已发布。先核验，成功即可复用。重试同一输出目录会被原程序拒绝。失败的核验需要保留原件排查，避免把部分文件当作已完成的镜像。
3. `SIGKILL`、断电、进程崩溃、文件系统异常和清理本身中断无法保证回收。长时间执行原生库函数时，Python 信号处理可能延迟至返回解释器。停止后给进程留出清理时间。这里没有加锁或断电持久性保证，避免并发使用同一目标路径。

SmolLM2 的三类转换结果均可按 `manifest.json` 核对模型内容。Qwen F32 检查 `head` 与 24 层。量化复核命令要求 `images` 指向同时含有 `qwen-decoder-w8a8-v1` 与 `qwen-decoder-w4a8-v1` 的目录，并准备好原始权重。运行这些完整核验会读取相关大文件。

```sh
"$v" -B tools/models/smollm2.py verify "$base/f32/manifest.json"
"$v" -B tools/models/smollm2.py verify "$bal/w8a8/manifest.json"
"$v" -B tools/models/smollm2.py verify "$fit/w4a8/manifest.json"
python3 -IBS tests/integration/check_qwen_assets.py --decoder "$stack"
"$q" -IB tests/integration/check_qwen_quant.py --source "$qsrc" --images "$images"
```

## 轻量验证

```sh
python3 -IBS tests/integration/test_offline_export.py
```

[测试](../../tests/integration/test_offline_export.py)使用私有子进程和几字节的数据替代重型数值写入，经过 SmolLM2 和 Qwen 导出的实际解析、暂存和目录发布流程。覆盖启动、写入、重复终止、普通异常、键盘中断、重命名前后、正常完成及拒绝覆盖。另对五条映射和未知命令做检查。变更验证不涉及重新生成大模型。
