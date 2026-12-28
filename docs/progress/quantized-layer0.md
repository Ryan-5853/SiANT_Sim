# SmolLM2 第 0 层输出到第 1 层入口

本项接续[全查询因果注意力复核](quantized-attention-all.md)。基础 W8A8、W4A8 分别使用已归档的 512 个真实输入 ID，核对第 0 层的输出投影、两次残差、前馈归一化和 SwiGLU。末次残差 x 是第 1 层的输入。执行到此结束，未运行第 1 层内部运算及后续层，未重新采样、复核原生 Transformers 容差或测量硬件表现。

## Linux 复验

使用项目 `SIANT_REFERENCE_PYTHON` 指向的 Python 环境，本次为 Python 3.10、NumPy 1.26.4、glibc。轻量测试无需模型或模拟器。真实复验使用开启测试的构建目录 `BUILD`、含基础 `w8a8` 和 `w4a8` 的 `MODELS` 目录 `93efa2f097d5`，以及 `TIMING` 目录 `f5277be/timing`。只读文件与[全查询检查](quantized-attention-all.md)一致。清单、权重、分词器和两份轨迹均核对冻结身份。

```sh
"$SIANT_REFERENCE_PYTHON" -IB tests/integration/test_quantized_layer0.py
cmake --build "$BUILD" --target siant-layer0-probe
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  "$SIANT_REFERENCE_PYTHON" -IB tests/integration/check_quantized_layer0.py \
  --models "$MODELS" --timing "$TIMING" --probe "$BUILD/bin/siant-layer0-probe"
```

每种精度调用一次端点探针。标准输入为 512 个十进制 ID，各自以 LF 结束。原始中间向量只经管道和内存传递，程序不写文件。两种精度通过后标准输出产生一份小 JSON，标准错误单独打印各组 UTC 时间和摘要。

## 独立重算

1. 参考从原权重独立取得 Q、K、V 及旋转表。使用已有 `smollm2_cpu.attend` 按顺序计算每个位置的可见前缀，再按位置、头、通道拼接 512 份小端 F32 结果，核对上一轮已逐位检查的 ATT_END 摘要。九个边界位置再用原始标量在线公式交叉核对。参考路径没有把模拟器的 heads 作为算术输入。
2. 从原始镜像逐行读取 O、gate、up 和 Down。沿用[标量投影参考](quantized-projection.md)解包权重、处理激活的动态尺度和最近偶数取整。仅后半段整数点积使用 NumPy 的 I32 矩阵向量乘。输入码均限制在 −127 到 127，任一部分和的绝对值至多为 `1536 × 127² = 24,774,144`，不会溢出 I32。九个位置的四个矩阵还逐行使用 Python 整数求和，每种精度复核 38,016 个点积。
3. 将整数和转为 F32，依序乘行尺度与激活尺度，每步单独舍入。O 加 embedding 得 h。对 h 做 RMSNorm，分别计算 gate 和 up。使用 glibc `expf` 计算稳定的 SiLU，再与 up 逐项相乘。Down 的输入是完整乘积，最终输出为 h 加 Down。标量参考和系统算子使用同类数学库，本次没有独立检验 `expf` 的实数逼近误差。

| 每位置核对内容 | 向量宽度 | 比较方式 |
|---|---:|---|
| embedding、heads、O、h、post_norm、Down、x | 各 576 | 原始小端 F32 逐位，含正负零 |
| gate、up、SiLU、乘积 | 各 1,536 | 原始小端 F32 逐位，含正负零 |

每个位置核对 10,176 项。检查位置顺序、工作批数以及 SiLU 所在批。位置 0 的 Down 还绑定原投影测试的摘要。每个张量保留按位置连接的原始字节 SHA-256。位置 0、1、127、128、255、256、383、384、511 另记录 11 个向量各自的 SHA-256 和首末元素小端字节。摘要中的 `reference_only_integer_checks` 是参考端独立交叉核对的尺度、激活码摘要和整数和诊断，不能据此声称端点内部整数已逐项读回。

## 结果与边界

2026 年 12 月 28 日 Linux UTC 13:25:40 开始，W8A8 于 13:26:12 完成，W4A8 于 13:26:48 完成。CPU 12、18，nice 19，墙钟 68.507 秒。两种精度各执行 162,560 个工作批，分别核对 5,210,112 个 F32 值，合计 10,420,224 项逐位相等。每位置工作批数为 `304 + 9 × ⌊p/128⌋`，其中 SiLU 所在批号为 `249 + 9 × ⌊p/128⌋`。批号从 1 计，仅适用于这个四节点 paired、stream 计划。参考交叉检查的九处位置还使用原有 CPU Image 单独核对了两个精度各 91,584 项，全部一致。

| 精度 | 上一轮 ATT_END 与本次 heads 的共同 SHA-256 |
|---|---|
| W8A8 | `adb97ec3762ac5f6b9368048698fab980b2fd4e418fbd7fc1acba7a7a6351f6f` |
| W4A8 | `8ef956012716c15dacca31d5709fc4107e16af119145f67402c7496ea2073e6a` |

| 精度 | 第 1 层输入 x 的 SHA-256 |
|---|---|
| W8A8 | `e284c267a97fc75069fb741cfb7de937b06fa62b8bf028ca0abbd2fbbe21bfbd` |
| W4A8 | `e41e112428f4a84943c98b035f11ef68e7276b14a31f23c46c69839482117f0f` |

九项轻量测试通过，含两通道已知结果、I32 点积 24,774,017 先精确累加再转 F32、错误整数和、激活尺度、SiLU 被乘积覆盖、非抽样位置正负零位差、轨迹和批次错位、第二种精度失败时无成功输出。本次探针原始输出 SHA-256 均与模拟器侧的独立运行一致。两份观测共约 83.6 MB，仅保留 48,956 字节联合摘要。没有更改既有精度门槛或参考实现。
