# SmolLM2 基础 F32 的 512 位置有序复算

[历史 Full](models.md#五个提示词元开始的闭环生成)已逐项验证基础 F32 的 75,300,864 个 binary32，差异数为零。`53155b3/greedy/canonical-f32/full/reference-check.json` 的 SHA-256 为 `8c7dc270e495c988652a7867823a4fa7ead9d59fb87702481ec213d04c2dcfd9`，原报告与 Full 索引的输入、生成、映像和验证档摘要一致。本页提供在新机器独立复算同一闭环的入口，省去 890,156,083 字节原始 `validation.json` 及新产生的大张量文件。

**有序 F32 与原生 Transformers 分开验收。** 此处从基础 F32 映像用原有序 NumPy CPU 算术重算，未改变任何精度门槛。[逐词原生对照](native-sequential.md)已有的逐项超差结论保持，首处位于位置 0、第 12 层 x 的通道 116。二者的贪心选择相同仍可出现浮点超差。

## Linux 复验

[新脚本](../../tests/integration/check_ordered_f32_512.py)固定[有序生成函数](../../tests/integration/check_ordered_greedy_512.py)和[CPU 参考](../../tools/reference/smollm2_cpu.py)的 SHA-256。W8A8 与 W4A8 仍使用[原来的命令和报告](ordered-greedy-512.md)。本次环境为 Python 3.10.12、NumPy 1.26.4、glibc 2.35，使用项目 `SIANT_REFERENCE_PYTHON`。轻测只需项目代码与参考环境。

```sh
"$SIANT_REFERENCE_PYTHON" -IB tests/integration/test_ordered_f32_512.py -v
```

`MODELS` 指向 `93efa2f097d5`，其 `f32/` 内为原 `manifest.json`、`tokenizer.json` 和 `weights.bin`。权重共 538,060,032 字节，映像只读映射。程序核对清单、权重、分词器。`RUNS` 仅需下列六份小档，合计 1,747,981 字节。

| RUNS 下相对路径 | 用途 |
|---|---|
| `dc076eb/long/full512.json` | Full 的 pipeline、resident 逐位置检查点及 logits |
| `dc076eb/long/summary.json` | 固定两份宿主记录并绑定 Full |
| `dc076eb/long/canonical-f32-paired.json` | 宿主 C，paired、stream |
| `dc076eb/long/canonical-f32-pipeline.json` | 宿主 C，pipeline、stream |
| `3c78dcc/attention/summary.json` | 绑定 Full 与 KV 元数据 |
| `3c78dcc/attention/vectors/canonical-f32/metadata.json` | K、V 矩阵布局与 SHA-256 |

新机器可先单独验证这六份小档的身份，避免在文件缺失时花费整轮 CPU 时间。该命令只读取归档，随后进程退出。

```sh
"$SIANT_REFERENCE_PYTHON" -IB - "$RUNS" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "tests/integration")
from check_ordered_f32_512 import archives
_, _, _, pins = archives(Path(sys.argv[1]))
print("pinned archive files", len(pins))
PY
```

独立生成命令如下。

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  "$SIANT_REFERENCE_PYTHON" -IB tests/integration/check_ordered_f32_512.py \
  --models "$MODELS" --runs "$RUNS"
```

每 128 步向标准错误报告进度。全部核验通过才向标准输出写一行 JSON。所有历史小档都在 512 步生成之后打开。若需跨程序对照，将这行 JSON 保存到新文件 `CPU_REPORT`。

## 字节顺序与证据

1. 自空缓存顺序执行 30 层。只给输入 `[504,3575,282,4649,314]`，位置 4 至 511 从自身 49,152 项 logits 贪心选词，同分取较小 ID。前 507 次送回下一步，最后一次只采样。冻结轨迹没有 EOS，遇到 0 即拒绝。
2. 每步的 Q、旋转 Q、三个头依次 K 后 V、注意力头输出、h、x 和末尾 logits 按[固件读回顺序](../../tests/integration/replay_reference.py)打包成 588,288 字节。独立从原字节选出前两名。逐位置核对 Full 和两套宿主 C 的输入、阶段、首选和次选 ID、分数码字、全行与全词表 SHA-256，再核对完整序列与累计摘要。总计 301,203,456 字节，含 100,663,296 字节 logits。
3. 由 CPU 的真实缓存重建两张 `[30,3,512,64]` 小端矩阵，分别核对原档的 `keys.bin`、`values.bin` 摘要。另以位置、层、KV 头、K 后 V、通道顺序累计 23,592,960 字节的 `kv_sha256`，将各位置的 512 个原始 32 字节摘要依次拼接计算 `kv_steps_sha256`。基础 F32 没有同款 wave 小档，这两项直接采用模拟器侧从上述原矩阵独立重排得到的固定值。
4. 各层 h 与 x 分别按位置、通道累计 512 × 576 个 F32。按层 0 至 29 依次拼接该层 h、x 的原始 32 字节摘要，再取 SHA-256。固定对照来自四节点双窗的 paired、stream 连续宿主页，归档入口 `accept-0aaad35-20261227/steady-runtime/steadyfp-complete.json`，SHA-256 为 `3f47e04c7837a3548127a20d8f340a23e1a3a3ee2d916c681f0d16e423023a4c`。三项校验值均在本次 CPU 长算前从独立原件取得。

小档复验只读摘要，能定位到来源、位置、字段。逐元素定位仍需对应原始数据。序列生成与字节对照未运行 HAL、真实硬件、原生 Transformers 或时序模拟。

## 额外逐层联查

下列命令将 CPU 保存的 60 个残差摘要逐一对照模拟器侧 `tests/simulator/kv_f32.py` 从归档读出的结果。`SIM_PROOF` 指向模拟器侧独立报告。该联查还检查全行、logits、KV 的两种排列和位置顺序。独立 HAL 分段的范围见模拟器侧记录。

```sh
python3 -IBS - "$CPU_REPORT" "$SIM_PROOF" <<'PY'
import json, sys
from pathlib import Path

cpu, proof = (json.loads(Path(p).read_bytes()) for p in sys.argv[1:])
if cpu["schema"] != "siant-ordered-f32-512-1" or proof["schema"] != "siant-layer-kv-f32-512-1":
    raise ValueError("archive type")
sim = proof["cases"]["canonical-f32"]
for key in ("positions", "image_sha256", "checkpoints_sha256", "logits_sha256",
            "kv_bytes", "keys_sha256", "values_sha256", "kv_sha256", "kv_steps_sha256"):
    if cpu[key] != sim[key]:
        raise ValueError(key)
layers = [dict(layer=i, **r) for i, r in enumerate(cpu["residual_sha256"])]
if len(layers) != 30 or layers != sim["residual_sha256"]:
    raise ValueError("residual_sha256")
if cpu["residuals_sha256"] != sim["residual_pairs_sha256"]:
    raise ValueError("residual pairs")
print("F32 matched all 30 layers, logits and both KV orders")
PY
```

## 本次结果

2026-12-28 UTC 14:04:40 至 14:13:04，Linux 单核 CPU 18、nice 18，墙钟 503.56 秒，峰值 RSS 607,932 KiB。五个提示词起步，512 位置、508 次选择、507 次反馈通过核验。首两次选择为 260、3575，末词 260 未再喂回。全 512 行、每步全词表、K/V 两套字节顺序均与上述档案一致。全程检查点 SHA-256 为 `8a83ae1a75569148a1673a5834dfe99f9e79f868eecd881ef452026391de68a8`，全词表 logits 为 `80410ca81b56c3f5d261ffba25a97e027d69f45368fccae7631af1a70c62cf89`。

* `ordered-greedy-512-f32.json` 共 10,202 字节，含末尾 LF 的 SHA-256 为 `66a66fb015174cf612641a9a9a882a00a293b6e986c6229f04d323c28bbcecec`。生成器未落盘原始张量或逐步大日志。
* 与 `accepted-f32.json` 联查通过，30 层的 h 和 x 摘要逐一相等。该模拟器报告 SHA-256 为 `ec2dc900fea59650c15c6953f6e0e07e1cc7fbbb49d36197a08dda834c4e2c74`。
* 新增六项轻测通过，覆盖宿主记录缺失或矛盾、负零、反馈、末层残差错换、KV 错序和档案错误时无成功输出。原生成器的六项轻测也通过。另实测错误映像清单退出 1 且无标准输出。既有 W8A8、W4A8 报告的 SHA-256 保持[原记录](ordered-greedy-512.md)。
