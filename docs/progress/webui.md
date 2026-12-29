# WebUI 开发记录

## 运行与复现

在仓库根目录运行。启动管理服务需要 Linux、Node.js 22.15+、npm 和 ws 8.23.3。模拟更新、外设预览和完整测试还需要 Python 3.10+、仓库中的 `tools/firmware`、`firmware` 源码和 `configs` 样例。运行 `npm test` 需要 Playwright 1.59.1 与匹配的 Chromium。使用已有仿真结果和运行常规网页测试均无需构建模拟器、交叉编译器、探针或实板。

Linux 已验证 Node.js 24.24.0、npm 11.21.3、Chromium 147.0.7727.15。项目依赖固定在 [package-lock.json](../../apps/manager/package-lock.json)。静态网页无需打包或公网 CDN。

```sh
npm ci --prefix apps/manager --offline --ignore-scripts --no-audit --no-fund
npm test --prefix apps/manager
node apps/manager/server.mjs --port 8787
```

上述离线安装使用已有 npm 缓存和 Playwright Chromium。如在空缓存的机器运行，在允许下载依赖时去掉 `--offline`，再运行 `apps/manager/node_modules/.bin/playwright install chromium`。只需启动服务时可对 `npm ci` 加 `--omit=dev`，无需浏览器测试依赖。

本机访问 [模拟管理台](http://127.0.0.1:8787/)。从另一台电脑查看时可用 `ssh -N -L 127.0.0.1:8787:127.0.0.1:8787 user@server`，如本地端口占用就换第一个端口。服务硬编码监听 127.0.0.1，拒绝非本机 Host、非同源写操作及非同源 WebSocket。只适用于可信单用户主机，未提供局域网身份认证。测试每次独立启动随机回环端口，结束时关闭。浏览器截图生成在 `tests/webui/test-results/`，不纳入 Git。

### 离线测试耗时与隔离

`npm test --prefix apps/manager` 同时运行至多两个测试文件。Node 在本机只分配到一两个逻辑 CPU 时，默认一次只运行一个测试文件。改动前单核独立执行 npm 全套 254 项用时 198.10 秒，累计用户和系统 CPU 时间约 111 秒。等待浏览器和 HTTP 响应时，另一个独立文件现在可以继续执行。使用 `browser-harness.mjs` 的测试仅在同一文件内复用 Chromium 进程，每个客户端仍有独立的浏览器上下文。测试结束时关闭它的上下文、附属标签页和回环服务，文件结束时关闭 Chromium。进程异常退出和多客户端专项保留各自的启动流程。

高负载下，五节点 FW3 测试在 HTTP 服务所在的事件循环中同步调用命令行工具。单独诊断时将这段同步阻塞延长至约 11 秒，原夹具复用到期连接时复现 `ECONNRESET`。仅该夹具显式发送 `Connection: close` 后同一诊断通过。没有重试，未调整产品逻辑或验收时限。

在上述锁定环境中以独立副本运行 `cmake -S . -B build/check -DSIANT_TEST_WEBUI=ON -DBUILD_TESTING=ON`，再运行 `taskset -c 5,21 nice -n 15 ctest --test-dir build/check -R '^webui\.offline$'`。该项时限保持 180 秒。下表 CPU 编号仅适用于本次 Linux 主机，5 和 21 分属不同物理核。忙碌时间比例由运行前后的 `/proc/stat` 计算，包含其他任务。

| 源码 | 逻辑 CPU | 已通过项数 | CTest 用时 | 对应 CPU 忙碌比例 |
| --- | --- | ---: | ---: | --- |
| `1c4bcad` | 5、21 | 172 / 254 | 180.28 秒超时 | 54.2%、55.2% |
| 修正后首轮 | 5、21 | 254 / 254 | 116.27 秒 | 85.2%、88.2% |
| 修正后复测 | 5、21 | 254 / 254 | 117.17 秒 | 87.6%、81.8% |
| 修正后单核压力测试 | 21 | 242 / 254 | 180.14 秒超时 | 99.7% |

两轮双核测试均无跳过，测试名称与完整基线一致，保留所有截图断言并生成与基线同名的 88 张 PNG，两轮对应截图尺寸一致。两次超时前均未报告断言失败。单逻辑 CPU 满载时仍可能超时。

另用 6 轮独立检查核对浏览器资源。每轮新建两个上下文、三个标签页，执行本地存储写入和断网。每次清理后上下文归零，原服务停止监听，最终 23 个跟踪过的子进程均未存活，活动 TCP、进程和管道句柄数量回到初值。

### 会话存储和测试库清理

- 终端两端各保留最近 64 帧。同一会话最多接受 1024 个不同消息 ID，重复请求只返回原回执。发送 1024 次双向回显后，从零补读会明确显示缺少第 1 至 1984 帧，保留第 1985 至 2048 帧。重新申请后从空记录开始。默认集群重放范围为 128 个事件，单个 WebSocket 的待发数据预算为 256 KiB。
- 作业预览最多 100 份，面板只显示最近 25 个作业。完整部署、步骤和告警按审计需要持久化，数据库及随之加载的作业历史可随使用增长。路由记录沿用最近 256 条的既有策略。未对用户数据库、归档、输入或既有测试材料执行清理。
- 作业、FW3 和告警的文件型 SQLite 测试使用每例独立的临时目录，可在同一用例内重启和复核。正常结束或断言抛错后，先关闭服务及数据库，再清理本例创建的目录及 SQLite 辅助文件。强制杀死测试进程可能跳过清理钩子，后续测试不扫描或回收旧目录。

在 Linux 临时副本的 SQLite 重启、FW3 超时恢复测试中，于恢复读回后分别注入异常。原版各遗留 53,248 字节的测试库，修改后同样报告两项异常，测试目录为空。另用独立夹具核对清理不影响相邻测试文件。运行 `node --test --test-concurrency=1 tests/webui/{jobs,fw3,alerts,router,events,api,route-audit,activity,report-polls,terminal,state}.test.mjs`，84 项通过，无失败或跳过。此次未重跑全套浏览器测试。

## UI1 / UI4 · 只读 Host 会话

在 Linux 管理服务启动时选择本机稳态运行目录。浏览器打开 `#/host` 或从导航栏选择「Host 会话」。这个入口独立于 `--feedback`、`--simulation` 和 LAB-01 的五颗模拟设备。未传目录时只显示使用提示。界面没有上传、启动、接管或执行命令的功能。

```sh
node apps/manager/server.mjs --port 8787 --host-session "$STEADY_RUNTIME"
node --test --test-concurrency=1 tests/webui/steady-host.test.mjs
SIANT_WEBUI_HOST_SESSION="$STEADY_RUNTIME" node --test --test-concurrency=1 tests/webui/steady-host.test.mjs
```

- `$STEADY_RUNTIME` 指向已有的 `logs/`、`cases/` 及核对摘要的共同父目录。只登记 canonical SmolLM2、stream 归一化的固定会话。宿主 C 配对和流水分别为 W4A8 的 `steady4c`、`steady4l`，W8A8 的 `steady8p`、`steady8l`，F32 的 `steadyfp`、`steadyfl`。四个 M7 软件实例共用一组稳态记录。W4A8 RX2 用 `steady4x` 对 `steady4c`，W8A8 RX0 用 `steady8x` 对 `steady8p`。只比较相同映像和配对调度，未出现的会话不列入选择器。
- 管理端只读固定文件名，不接受 HTTP 路径或从记录中解析外部路径。每 5 秒按文件身份、字节数、修改时间及元数据变化检查。拒绝符号链接、非普通文件及多硬链接。每路日志上限 192 KiB，来源 32 KiB，单段 64 KiB，关闭报告 512 KiB，单份核对记录 48 KiB。不加载固件、权重、原始回读文件或 KV 内容。
- `GET /api/v1/snapshot` 配置后增加 `host_sessions`。变更通过已有游标推送 `host.observed`，`target_id=null`，按标签、修订号和服务实例重放。记录来源为 `steady_host`，仅返回状态、计数、摘要和来源时间。十分钟未见新位置标记为过期。断线时仅保留上次收到的记录，服务重连后补发或重读，服务停止后清除轮询。模拟设备的状态、占用、告警和写入资格沿用各自来源。
- 进度读取 `logs/<tag>.begin`、`.log` 与 `cases/<tag>/origin.json`，仅计完整换行记录。第 0 至 4 位为提示，第 4 位开始选词，位置 511 的选择不回送。每 16 步的 `through-NNN/report.json` 逐段核对输入、逻辑帧、KV 摘要和四节点计数。端点 0–3 为节点，128–131 为对应控制端点。工作计数排除 16 个启动帧。无快照时节点计数保持未知，错误或缺失的分段会撤下相关计数。
- 512 步、32 段和日志结束标记尚需整程 `report.json` 与所有分段绑定、`.end` 及 `.exit` 正常退出才表示完整关闭。核对记录单独读取根目录的 `<tag>-complete.json` 或 M7 已落盘区间内最新的 `<tag>-<步数>.json`。M7 还要求对应 C 整程、位置日志、快照与 C 核对报告的来源和索引一致。只呈现记录涵盖的步数，缺失或冲突时撤下相应结论。动态目录未登记外部信任摘要，未复读二进制，不能替代正式归档的独立数值核验。时钟只描述文件时效，无硬件连接、时序测量、实板验收或部署资格。
- 无环境变量的测试仅在临时目录构造合成数据，覆盖部分行、过期、元数据缺失、计数冲突、跨路混用、摘要失配、异常退出、断线重放、键盘操作、窄屏与停服。可选真实日志测试要求上述六路 C 已关闭且具备独立核对、`steady4x` 已有完整位置，`steady8x` 可选。Chromium 证据保存在 `tests/webui/test-results/steady-host-{1440,390,c,rx0}.png`，RX0 有记录时才截图。

### 八路已关闭会话的轻量归档

在 Linux 上用 Node.js 22.15+ 单独导出。原始根指向有 `SOURCE`、`SOURCE.sha256`、`BIN.sha256`、`cases/`、`logs/` 和八份 `<tag>-complete.json` 的 `steady-runtime`。输出的父目录须存在，输出目录须在原始根之外且尚未创建。脚本只读固定名称的来源文件，不连接设备，也不调用运行日志中的命令。

```sh
archive_parent=$(mktemp -d)
bundle="$archive_parent/host"
node apps/manager/host-archive.mjs export "$STEADY_RUNTIME" "$bundle"
node apps/manager/host-archive.mjs verify "$bundle" "$STEADY_RUNTIME"
node apps/manager/host-archive.mjs verify "$bundle"
node apps/manager/server.mjs --port 8787 --host-archive "$bundle"
```

导出和校验均复用 `SteadyHost` 的读取与审阅逻辑。八条会话须各有 512 步、32 份快照、508 个选词、完整结束事件、前后有序的 UTC 记录和零退出码。缺少关闭报告、仍在写入、只有分段审阅或 M7 与指定配对 C 不一致均拒绝导出。另复算每个运行文件清单及配置摘要，关联规划器、权重、初始 KV、C 动态库或 HAL ELF 的登记摘要。八份审阅须使用同一 Full 索引。相同精度下两种 C 调度逐步核对数值与选词，批次数按各自记录验证。

- 每路保留 `origin.json`、32 份分段 `report.json`、整程 `report.json`、完整审阅、`.begin`、`.end`、`.exit` 和 `.log`，共 312 个文件。日志只保留已验证的 JSON 事件，去掉含机器路径的 GNU time 尾部。其余文件按原字节保留。输出目录另有 `manifest.json`，记录相对路径、大小、SHA-256、会话身份、开始与结束时间、审阅关系、原日志摘要和来源清单摘要。归档不含权重、原始回读、KV、MMIO 状态、可执行文件、命令脚本或源工程，不能用作计算恢复点。
- `export` 会自动重读新目录并对照原件。`verify` 只给归档目录时检查固定文件集合、内部摘要与语义，拒绝多余文件、链接、损坏和矛盾记录。加原始根时再对照来源清单与全部原件，包括已去掉的日志尾。成功时打印 JSON 的 `manifest_sha256` 和 `compared_to_original`。发布时在可信渠道单独登记前者，接收端应比较该摘要。归档内部一致性无法证明来源可信或防止整套资料被一起替换。打开管理台前应先校验归档，动态浏览本身不会校验外部登记值。
- 这里没有重新读取二进制或执行数值计算。每路 75,300,864 个 binary32 值的核对结论来自配套审阅。没有测量真实硬件或授予任何部署权限。

`node --test --test-concurrency=1 tests/webui/host-archive.test.mjs` 在临时目录生成合成八路夹具，覆盖离开原始目录后的读取、只改原日志尾、元数据与快照损坏、缺件、配对与索引不符、额外状态、路径和覆盖拒绝。

2026-12-28 在 Linux 的独立副本中固定单核、低优先级复测。`webui.offline` 首次在 180 秒达到原有时限，当时 200 项通过。只把临时构建目录生成的该项 CTest 时限放宽至 420 秒后，245 项通过，0 失败、0 跳过，用时 296.53 秒。仓库时限未改。最后把缺少关闭标记和已有输出目录的拒绝检查提前，再带 `SIANT_WEBUI_HOST_SESSION` 运行 `host-archive.test.mjs` 与 `steady-host.test.mjs`，含 Chromium 和真实日志共 12 项通过，0 失败、0 跳过。真实六条 C 和 W4A8 RX2 完整关闭，W8A8 RX0 仍在生成，实档导出按预期拒绝，未创建输出。八路完整导出与原件比对在本轮只用合成数据验证。

### 导出中断与只读浏览的存储复核

`host-archive.mjs export` 在读取、写入和最终核对之间处理普通取消。同步操作尚未结束时，取消可能延后到当前阶段结束。捕获 `SIGINT` 或 `SIGTERM` 后分别以 130 或 143 退出，不输出成功清单。取消或校验失败时，按创建记录反向清理仍属本次导出且未被改写的文件，只移除本次创建的空目录。其他文件可能使目录保留。已经交付的归档不参与清理。`SIGKILL`、断电或文件系统异常仍可能留下未完成的内容，不能把残留目录视为已交付的归档。

Linux 上用合成八路会话分别复核取消、导出中来源变动、并发同名导出和其他文件保留。定向命令 `env -u SIANT_WEBUI_HOST_SESSION node --test --test-concurrency=1 tests/webui/host-archive.test.mjs tests/webui/steady-host.test.mjs` 通过 14 项。额外回环检查使用自己的临时 SQLite 文件，关闭模拟后台轮询后，静态和动态 Host 共启动四次、切换 64 次、读取 192 次，三张表均保持零行，主文件保持 36,864 字节。另用模拟时钟推进 144 次正常后台探测，通路审计按既有上限保留 256 行，内存事件保留 128 条。第 72 次与第 144 次的主文件均为 126,976 字节。文件大小为本次观察值，持久化任务和告警的保留规则不变。

### 固定八路归档的只读入口

启动前选择一种读取方式。持续生成中的目录用 `--host-session`，该模式沿用原有轮询与单路读取。对已经导出的八路记录，用 `--host-archive` 在启动时核对整包。若已有单独登记的清单 SHA-256，可同时提供 64 位小写十六进制摘要。将 `HOST_ARCHIVE_SHA256` 设为可信发布记录中的值。

```sh
node apps/manager/server.mjs --port 8787 --host-archive "$bundle" \
  --host-archive-sha256 "$HOST_ARCHIVE_SHA256"
```

- 两种输入互斥，单给摘要也会被拒绝。可以同时载入其他只读来源。与 `--feedback` 同用时还有下文的联合核对。静态入口要求文件集合、内部摘要、来源与审阅完整。若给出预期值，还核对 `manifest.json` 的原字节。启动校验失败不打开命令行的模拟任务库。
- 通过后只保留这次读取已核对的八路摘要和状态，不再轮询或重读目录。服务停止前移动、覆盖目录不会改变页面。需要切换归档时重启服务。界面在“来源与边界”显示 SmolLM2-135M、清单 SHA-256 和是否匹配指定摘要。未提供预期值时仅能确认内部一致。显示的归档截止时间取自关闭记录，避免把解包时间当作原运行时间。
- `GET /api/v1/snapshot` 的 `host_sessions` 沿用原字段。仅静态模式增加 `host_archive`，包含清单摘要、文件计数、体积和 `expected_matched`。`compared_to_original` 固定为假，服务启动时没有访问原始运行目录。静态会话不产生 `host.observed` 更新，不产生设备、租约或部署资格。八条会话都是软件模拟。
- Linux 单核执行 `SIANT_WEBUI_HOST_SESSION="$STEADY_RUNTIME" node --test --test-concurrency=1 tests/webui/{host-archive,steady-host,state,api}.test.mjs`，24 项通过、0 失败、0 跳过。临时八路夹具覆盖启动拒绝、运行期间移走文件、320 像素显示及跨服务切换。另从命令行在独立副本核对指定摘要、互斥与错误摘要拒绝。实际运行中的目录只用于动态模式复测。

### 联合核对 Host 与 M7 整程连跑

将 `runs` 指向含已登记 HAL 审核索引的生成归档根目录，`bundle` 指向冻结的八路 Host 归档。以下入口需要已登记该审核索引的版本。正式软件档案的复验条件和摘要见本页“在浏览器中核对交付档案”。

```sh
node apps/manager/server.mjs --port 8787 --feedback "$runs" \
  --host-archive "$bundle" --host-archive-sha256 "$HOST_ARCHIVE_SHA256"
```

- 同时指定 `--host-archive` 和 `--feedback` 时，两份档案先分别核验。管理台再从同一次读取的内容核对 `steady4x` 对应的 W4A8 配对 RX2 和 `steady8x` 对应的 W8A8 配对 RX0。两条都必须有 0–511 整程连跑。独立段即使覆盖全部位置，也不能替代连跑。缺索引、缺一条或有任一差异时，启动在打开任务库前失败。只有其一或使用动态 `--host-session` 时沿用各自的核验范围。
- 对照项含 Full 索引、整程报告原文 SHA-256、映像、HAL ELF、外设访问方式、生成批次和 MCU 生成帧。逐一核对 512 步的输入、阶段、读回和 logits 摘要、前两名及分值位串、字节数和批次，再核对累计读回与 508 次选词。沿用 HAL 审核索引的独立登记摘要。Host 清单未指定预期摘要时，联合核对仅能证明两路所列字段与已登记来源一致，不能为八路整包提供独立的发布凭据。未接实板。
- 从 Host「来源与边界」点「查看生成核查中的整程连跑」，直接打开对应模型、配对通路与整程记录。从「记录范围与摘要」选择整程可返回对应会话，选择恢复段不会出现回跳。链接在浏览器片段中携带会话名及两份归档的 SHA-256，切换档案后旧链接会提示不匹配。两页均可对照 Host 清单、HAL 审核索引和整程报告摘要。
- 联合模式下，`GET /api/v1/snapshot` 和 `GET /api/v1/feedback` 的 `host_archive` 提供相同的 `continuous` 和 `hal_review_sha256`。对应两份 `segments` 响应也包含该摘要对象，`hal_review.records[key].sha256` 仍覆盖实际响应。审核文件原文摘要 `hal_review.review_sha256` 不随管理台响应改变。

2026-12-28 在 Linux 单核的临时副本运行 `env -u SIANT_WEBUI_FEEDBACK -u SIANT_WEBUI_HOST_SESSION node --test --test-concurrency=1 tests/webui/{host-archive,steady-host,feedback-hal,feedback-browser,feedback}.test.mjs`。首次合跑时旧测试按单例关闭 Chromium，第二次创建上下文失败。改为按文件共享浏览器后，23 项通过、0 失败、0 跳过。两路联合正例和 1440 / 320 像素互跳使用合成夹具，覆盖换档、混入别档响应和选中恢复段。另以 0aaad35 旧归档核实单独加载成功，与冻结 Host 同用时因缺 HAL 审核索引在打开任务库前拒绝。

已审核的 217 条中间索引仅通过独立校验函数复核，未设为发布凭据。W4A8 整程报告 `63884134b2b68ea717ebe1c515aa260a753437096cb5f319cd19a4f4031bf3ca` 与闭合会话吻合。仅更换该报告摘要并重新计算测试索引摘要时，独立索引校验可通过，联合核对拒绝。中间索引缺 W8A8 配对 RX0 整程。正式复验采用下文的 218 条归档。

### 交付时独立核对两份归档

在 Linux 用 Node.js 22.15+ 调用 [verify-evidence.mjs](../../apps/manager/verify-evidence.mjs)。它直接复用管理台的两套读取器，无需安装 npm 依赖、开启服务、访问网络或创建任务库。四个选项各给一次，摘要取自可信发布记录，使用 64 位小写十六进制。

```sh
node apps/manager/verify-evidence.mjs \
  --feedback "$runs" --host-archive "$bundle" \
  --host-archive-sha256 "$HOST_ARCHIVE_SHA256" \
  --hal-review-sha256 "$HAL_REVIEW_SHA256"
```

- HAL 索引必须先通过管理台内置的正式摘要校验，命令行的预期值再与之核对。核对 6 个模型的流水与配对两种调度、RX0 与 RX2 共 24 路独立段，要求 216 条独立段、两条整程、八路闭合且具备对应回执。整程不能用来补缺失的独立通路。可选材料的齐套性由发布清单另外核对。
- 成功时退出码为 0，标准输出只有一行 schema 为 `siant-evidence-check-v1` 的 JSON。`manifest_sha256`、`review_sha256`、`full_sha256` 分别对应 Host 清单、HAL 审核文件和 Full 参考。`attention_format` 可为 `original` 或 `shared`。`records`、`routes`、`segments`、`sessions` 分别为 218、24、216、8。`continuous` 按 `steady4x`、`steady8x` 排列，包含模型及通路、512 步、508 次选词、整程报告和核对回执摘要。`receipt_sha256` 即 Host 清单中该会话的 `review_sha256`。失败时退出码非零，原因写到标准错误。核对范围限于软件模拟，不能据此认定可部署或实板通过。
- 2026-12-28 在 Linux 独立副本运行 `node --test tests/webui/verify-evidence.test.mjs`，两项通过。合成反例覆盖缺少整程、总数不变但独立通路缺失、错绑报告、回执和步数不一致、扩大硬件结论、缺失或重复参数。另在无 `node_modules` 的临时副本中将合成八路导出与 218 条合成 HAL 联合核对，逐项验证 312 个载荷路径和两路回执摘要。合成数据只进入独立测试。下文的正式浏览器验收也会执行同一独立核对函数。

### 在浏览器中核对交付档案

另用 [verify-delivery.mjs](../../tests/webui/verify-delivery.mjs) 做离线交付验收。命令沿用上述四个参数，使用管理台已安装的 ws、Playwright 和本机 Chromium 缓存。仅显式执行，常规 `*.test.mjs` 不会加入这项真实档案测试。

```sh
node tests/webui/verify-delivery.mjs \
  --feedback "$runs" --host-archive "$bundle" \
  --host-archive-sha256 "$HOST_ARCHIVE_SHA256" \
  --hal-review-sha256 "$HAL_REVIEW_SHA256"
```

- 先执行独立核对，再以同一组输入启动只监听本机回环的管理服务。对照清单、原始审核索引和服务接口后，在浏览器中切换八个 Host 会话，并逐一选择六组模型、24 条通路的全部 218 条记录。两条整程均在 1440 和 320 像素宽度核对详情及对应的 Host 记录，检查双向跳转。
- 独立段按模型、调度和 RX 分开计算。完整覆盖的通路为配对 F32 RX2、W4A8 RX2、W8A8 RX0，各含 37 条独立段，覆盖 512 个位置。其余 21 路各有五条独立段，覆盖九个位置。每条通路内部去重后总计 1,725 个位置，重叠 27 次。两条整程单独计数。核对位置 511 的默认选择、各边界和最后三个位置的筛选结果，避免把整程、同段和相邻段混为一条记录。
- 成功时输出原核对结果加 `browser` 字段的一行 JSON。退出时关闭 Chromium、回环服务和内存数据库。不产生截图或持久任务库。2026-12-28 单核临时验证中，合成的八路 Host 和 218 条记录通过浏览器检查，另用独立校验函数载入真实 217 条中间记录并逐项复查页面，两轮分别约 12 秒、11 秒，数据库写入均为零。另以合成接口核对全部 218 条记录，更改一条 MCU 帧数后按预期拒绝。两轮浏览器测试只核实页面行为，未替代完整交付命令的正式验收。正式入口没有阶段预览或自选信任摘要的选项。

2026-12-29 在已锁定 HAL 审核摘要的 Linux 整合副本中，使用正式软件归档通过上述浏览器验收。原始目录布局对应的参数如下。在输入前与独立交付记录核对摘要，不要直接从待查目录生成预期值。

```sh
runs=runs
bundle="$runs/c4996aa/host"
HOST_ARCHIVE_SHA256=e714d9c7aa1ddd0d5502e1c743a9cccb6bfdd5565a18fd8da20aae73f53665e4
HAL_REVIEW_SHA256=fd61761189e89640a785849ca34ba0b3b509ddfb211a31bd886c1a894103e0be
node tests/webui/verify-delivery.mjs --feedback "$runs" --host-archive "$bundle" \
  --host-archive-sha256 "$HOST_ARCHIVE_SHA256" --hal-review-sha256 "$HAL_REVIEW_SHA256"
```

实际返回 `attention_format=original`、218 条记录、216 个独立段、24 路、八个 Host 会话。两条整程各 512 步、508 次选词。Chromium 在 1440 和 320 像素视口核对了整程明细和两次往返，独立段按通路去重为 1725 个位置，重叠 27 次。内存库写入和设备调用均为零。该次验收只涵盖原始目录，压缩交付中的 `shared` 注意力资料需要随对应交付包另验。两种格式均为软件档案，不能证明真机计时、硬件验收或可部署性。

## UI1 · 四板五节点

- 集群 LAB-01 全部为合成观测。B01 有两个槽位，另三板各一颗。按整板和节点合并选中集合，基于稳定目标 ID 去重。支持搜索、状态筛选、版本差异、单颗详情、按需刷新和原始字段查询。MCU 03 仅保留历史 REPORT，串口用途未知，禁止自动探测。MCU 04 显示模拟故障。温度、缺失的运行版本如实留空。
- `GET /api/v1/snapshot` 返回一致的清单与游标。`GET /api/v1/targets/{id}` 返回详情，`POST /api/v1/targets/{id}/refresh` 需要同源 JSON、`mode=mock` 和 `inventory_revision`。管理时间为 Unix 毫秒。MCU 无同步时钟，页面按管理服务接收时刻计龄，来源与有效期逐字段记录。两秒一次的模拟 Host 更新不代表目标系统推理时长。
- `WebSocket /api/v1/events?service_id=…&cursor=…` 在当前服务实例内按十进制游标补发，最近 128 条事件之外发出 `gap`。浏览器保留断线前数据。游标缺失或实例变化时重新请求快照，重复与旧修订不覆盖新值。
- [ISA 解码器](../../apps/manager/isa.mjs) 仅解释 v0.1 单条成功 REPORT。`decodeReport(bytes, expectedEndpoint)` 读取 52 B 应答，校验 CRC、帧头、结果、两池容量和运行代，返回 `state`、`current_epoch`、`next_seq`、`axi_bytes` 和 `dtcm_bytes`。REPORT 不提供身份、固件版本或空闲容量。固定向量由 Python struct 与 zlib 独立计算。
- Linux 首轮 `npm test` 10 项通过、0 失败、0 跳过。含 Chromium 桌面 1440×960、手机 390×844、320 px 宽度检查、短断线补发及服务变更重取快照，截图为 `desktop.png` 和 `mobile.png`。

UI1 的一次独立集成复测在浏览器阶段停滞。随后改为先关闭 Chromium，再关闭管理服务及未完成的预连接，限制启动、单例测试和清理时间。Linux 连续三轮均为 10/10，各约 5.2 秒。

## UI2 · MockRouter 共享串口

| 目标 | 观测与调试能力 | 验证入口 |
|---|---|---|
| MCU 00 · sim-a | Host 模拟运行任务，另有独立控制台 | 观察 GEMV 进度。其他 MCU 持有调试通道时仍应更新 |
| MCU 01 · sim-b | Host 模拟就绪，独立控制台回显 | 点“通信终端”并申请独占。输入文本或 HEX，选择行尾，查看 TX / RX。另一页无法发送、释放或查看第一页面的日志 |
| MCU 02 · sim-c | 已登记的只读 SiANT 命令口 | 释放前一会话，选择此 MCU 并重新申请。只开放 REPORT，显示帧、CRC、epoch、序号和容量。空闲时每 6 秒由服务轮询，超过 18 秒即标为过期 |
| MCU 03 · sim-d | 历史 REPORT，串口角色未知 | 检查过期时间、未知运行固件和禁止探测原因 |
| MCU 04 · sim-e | Host 报告 HAZARD 并持有命令口 | 可查询 Host 状态，禁止控制台写入和独立分配命令序号 |

- 单进程内一个共享路由组，模拟适配器仅支持 UART。选路、回读、UID 与板型核对、收发和释放都经同一仲裁器。选路超时、无回读、错误目标、外部切换、映射改变或断开失败时隔离整组。故障注入和恢复仅在离线测试中执行，网页没有强制抢占入口。
- `GET /api/v1/routers` 和快照返回占用与轮询状态。`POST /api/v1/sessions` 传入 `mode=mock`、清单版本 `inventory_revision`、`target_id`、`role` 和 `queue=false`，已占用时返回 409。仅本次申请获得随机持有者凭据，后续操作通过 Bearer 请求头和请求体中的 `session_id`、`target_id`、`generation`、模式与清单版本核对。
- `POST /api/v1/sessions/{id}/messages` 还须包含唯一 `client_message_id`、`format`、`length`。独立控制台接受 `text` 或 `hex` 格式的 1–512 B 数据，原始字节统一以 `hex` 字段传递。只读探测用 `format=report`、`length=52`，帧由服务构造。相同消息与 ID 只发送一次，复用 ID 改变字节会被拒绝。单会话至多 1,024 个消息 ID。
- `POST /api/v1/sessions/{id}/renew` 续租，`DELETE /api/v1/sessions/{id}` 释放。标签页不保存凭据。关闭终端时主动释放，整页刷新或浏览器消失后旧会话至多保留约 20 秒。重新打开需主动申请。短暂断线时原页面核对服务实例和租约后可续订，未确认发送永不自动重发。
- 在已连接的事件 WebSocket 内发送 `action=subscribe`、持有者 `token`、会话 ID、目标 ID、代次和最后确认帧号 `after`，只向授权订阅者发送对应日志。最近 64 帧存在会话内存，缓冲覆盖时报告缺失范围。调试字节不进入公共事件流。用户可在当前页面主动导出本次日志。未发送草稿按目标隔离，离开页面后不保留。
- 所有串口数据均来自同步模拟回显或模拟 REPORT。终端没有打开设备文件、执行主机命令、连接探针或加载真实下载器。服务无跨进程硬件锁，不可直接作为真实硬件后端。

Linux 第一次终端浏览器测试未能创建第二个标签页，改用显式的 Playwright 上下文后通过。UI2 最终 `npm test` 共 23 项通过、0 失败、0 跳过。覆盖两个客户端同时申请、三页共享一次轮询、断线补发不重发、旧代次与异步尾帧隔离、过期禁写、身份与路由异常、消息去重、日志缺口和导出。另生成 `terminal.png`、`terminal-mobile.png` 两张实际视口截图。

## UI3 · 仅模拟的批量更新

延用本页启动命令。任务使用 Node 内置 SQLite、Linux 本地 Python 3.10+ 和当前仓库的固件 CLI，无需 ARM 工具链。管理服务固定执行 `siant-fw check --target configs/targets/node0.json` 和 `siant-fw mock-stage`。前者提供 FW1 合成 H723 样例能力，后者严格通过 JSON 标准输入返回不可编程的文本制品和每阶段证据。浏览器不能指定工具、路径、任意参数或真实驱动。预检保留 `planned`、`deployable=false` 和 `hardware_verified=false`。

1. 勾选一块板或几颗 MCU，点“模拟更新”。未勾选时预选当前查看的 MCU。面板可以修改集合，默认正常演示，也能模拟第二颗身份不符、写入超时或自检失败。只有版本、镜像摘要、输入摘要和成功自检均新鲜且相符，目标又不在维护中，才允许跳过。提交时重核冻结状态，过期或变化要求重新预检。
2. 生成预检后核对槽位、UID、当前版本、目标制品、影响扇区、计划和每颗制品的 SHA-256。确认后才创建作业。页面刷新或关闭不取消任务。点总览下方任务记录查看步骤，导出整批和逐颗 JSON。
3. “安全停止”把未开始的目标标为未执行。尚未写入时可停在写前，已写入时保持独占到本颗安全结束。身份不符、结果未知会隔离共享组。读完原始记录后可明确要求复核，服务再次检查模拟身份和制品，保留原失败证据。复核本身不会写入。只有失败或未执行的指定目标能重新预检、另建关联任务。
4. 服务默认使用 `apps/manager/runs/mock-jobs.sqlite`。数据库独占，阻止两个服务实例共用同一份作业记录。各阶段写入事务后再发布事件。重启发现选路到自检之间存在未完成操作，会把对应任务标成需复查，阻止继续切路。未知写入不会显示为零写入。失败自检不计为可用。作业和诊断历史保留，原始终端字节与凭据不写库。测试使用内存库或独立临时库。

| 接口 | 用途 |
|---|---|
| `GET /api/v1/artifacts` | 读取固定 FW1 配置与资源 |
| `POST /api/v1/deployments/preview` | 传 `profile=command`、`target_ids` 或 `board_ids`，可选 `scenario=normal/wrong_uid/write_timeout/self_test_failure` 和 `retry_of`。按清单顺序展开去重。预检最多保留 100 份，10 分钟内有效，未提交的预检不跨重启 |
| `POST /api/v1/deployments` | 传 `preview_id`、`plan_digest` 和 `idempotency_key`。相同键与内容返回已有任务，同键异计划拒绝 |
| `GET /api/v1/jobs/{id}` | 完整步骤、错误、模拟校验和自检证据。快照显示最近 25 批摘要，事件为 `job.changed` |
| `POST /api/v1/jobs/{id}/cancel` | 安全停止当前批次后续目标 |
| `POST /api/v1/jobs/{id}/review` | 传 `confirmed=true`、`plan_digest`，网页另传本次 `service_id` 和任务 `revision`。只读复核模拟目标与制品 |
| `POST /api/v1/jobs/{id}/retry` | 先指定 `retry_of` 重新预检，按提交接口传三项引用，建立关联任务 |

所有 POST 仍要求与页面同源，带 `mode=mock` 和 `inventory_revision`。一个队列串行独占一组模拟调试资源。演示默认每 400 ms 调度下一阶段，用于观察交互行为，不代表目标耗时。队列替身首轮 29 项测试通过。合入 FW3 后 Linux `npm test` 34 项通过、0 失败、0 跳过。新增实际 CLI 与 HTTP 的五目标更新、幂等、非正常自检、取消和 SQLite 重启隔离，浏览器验证刷新恢复、UID 故障、重试选择与单目标报告下载。截图为 `preview.png`、`jobs.png`、`jobs-mobile.png`。

独立运行 Linux 构建和 CTest 的相关两项，均已通过。

```sh
cmake --preset offline -B tests/webui/build
cmake --build tests/webui/build --parallel 4
ctest --test-dir tests/webui/build -R 'webui.offline|integration.report' --output-on-failure
```

随后补充了预检到提交之间的有效期和摘要变化回归。Linux 35 项测试通过。即使两个运行版本号相同，镜像或输入摘要不同也不能当成已通过的目标。

## FW4 · 原生外设配置预览

从总览“外设预览”打开独立面板。服务固定调用 `python3 -B tools/firmware/siant-fw preview`。`POST /api/v1/firmware/preview` 只接受 `mode=mock`、`inventory_revision`、`settings` 三个字段。仅允许登记样例 `h723-lab` 的节点 0。设置可以为空对象，默认值和可选值由固件配置器给出。

| 参数 | 功能 |
|---|---|
| `tx_pin`、`rx_pin` | USART3 发送、接收引脚 |
| `tx_stream`、`rx_stream` | DMA1 两个方向分别选择 Stream |
| `uart_source`、`baud`、`timeout_ms` | 串口内核时钟、目标波特率与帧超时 |

点击“检查配置”查看 GPIO、时钟、串口分频与误差、DMA 流、IRQ、缓冲区、内存池和应用分区。改变任一设置后立即撤下旧结果，重新检查通过后才允许导出。导出的完整 JSON 保留 `resolved`、`resources`、`capabilities`、`hardware`、`input_sha256`、设置与资源差异。检查操作不会改写样例、生成工程或创建模拟任务。配置冲突返回 HTTP 422，展示与 CLI 相同的字段、冲突对象和候选项。

验收可把接收 Stream 改为 7，发送引脚改为 PB10。应出现 2 处设置变化、9 处资源差异，接收中断号为 47。收发同时使用 Stream 1 时应提示冲突。115200 波特率配 20 ms 超时会被拒绝，改成 50 ms 后可重新验证。

原生面板接入后，Linux `npm test` 共 39 项通过、0 失败、0 跳过。HTTP 返回的 JSON 已逐字段比对命令行输出，另测不受支持的输入、冲突、低波特率、恢复样例、配置下载和任务隔离。`firmware.preview` 与 `integration.report` 两项 CTest 均通过。浏览器截图为 `configuration.png` 和 `configuration-mobile.png`。

## FW4 · H723ZE 资源复核

从「外设配置预览 → Linux CubeMX 证据 → 资源复核」进入。需要 Linux、本机管理服务及已登记摘要的资源包，不需要启动 CubeMX、编译器、探针或设备。页面只读，不改变原生配置、工程重建、模拟更新计划或路由归属。

```sh
# 单独加载资源包
node apps/manager/server.mjs --port 8787 --cubemx-resources "$RESOURCES"
# 同时对照 8 工程的原始套件
node apps/manager/server.mjs --port 8787 --cubemx-report "$SUITE" --cubemx-resources "$RESOURCES"
# 合成边界及旧版兼容测试
node --test --test-concurrency=1 tests/webui/resource-review.test.mjs
# 真实资料与浏览器联调，SIANT_WEBUI_SUITE 选填
SIANT_WEBUI_CUBE_RESOURCES="$RESOURCES" SIANT_WEBUI_SUITE="$SUITE" node --test --test-concurrency=1 tests/webui/resource-review.test.mjs
```

- `$RESOURCES` 为本机的 `siant.h723.resources.v1` 目录。服务仅在启动时读取 `index.json`、`routes/{summary,snapshots,exact}.json` 和 `memory/{summary,evidence}.json`。索引完整摘要由发布审核登记在 [resource-review.mjs](../../apps/manager/resource-review.mjs) 中。未登记、损坏、缺件、符号链接、多重硬链接、非普通文件、摘要错配或显式指定了不匹配套件时拒绝载入。浏览器不能提交路径或更改信任摘要。更换本机资料后需重启服务。
- 省略 `--cubemx-resources` 时，原有单工程、启动包与 Linux 套件的界面和 API 保持兼容。启用后 `GET /api/v1/firmware/cubemx-report` 提供资源索引摘要，`GET /api/v1/firmware/cubemx-resources` 返回已核对的只读摘要视图。服务断线、换代或响应不属于同一索引时清除旧视图。搭配 `--cubemx-report` 时，`$SUITE` 必须是同一份完整 Linux 套件，8 组 BIN、ELF、HEX 和 MAP 摘要分别相符。
- 引脚页可按针脚、脚号或信号查找 58 个 LQFP144 物理引脚上的 67 条 USART3 与 OCTOSPIM 复用候选。PB10 的 AF7 与 AF9 不能同时生效。按映像切换可区分归档已选、未选择该复用、未采集端口。12 个映像共 36 份软件 MMIO 快照，原生和 HAL 命令、自检各有 RX0 与 RX2，含启动后、发送中、DMA 完成、串口完成。基础板与 OSPI 各两份只记录启动后。请求编号按 8 位读取，未使能流仍须核对，不能由请求分配推断数据传输。
- 布局页覆盖 10 份 ELF 的 116 节，显示运行地址、加载地址、对齐、Flash 尾部、DTCM 堆栈预留与对齐占位、AXI 与 DMA 分区尾部。未划分的区域不外推为零或全部可用。两个临时 `auto` 映像在 main 中插入测试调用，Flash 可用尾部另扣 4 B 返回槽，链接器单字节越界案例以物理区域限额计算。栈峰值未知。
- 两组只共享 8 个 BIN 身份。另 4 个原生映像没有本包中的 ELF 预算，2 个临时启动映像没有本包中的 UART/DMA 快照。该页不重新读取 ELF，也不向设备读取寄存器，不据此判断 PCB、实物连通性或带宽，不赋予部署或交还 Host 的资格。真实包 UI 测试在 `tests/webui/test-results/fw4-resource-*.png` 记录桌面及手机证据。

## UI3 · 队列接管与写入复核

- 每颗 MCU 的预检用 `observed_job_id` 绑定最近已通过、完成隔离复核或失败后留在维护的任务。以 SQLite 作业插入顺序和唯一任务号为准，时间相同、两次写入结果都未知或两次 UID 相同也能区分。原任务的写入代次保持不变，身份复核步骤及事件使用复核当次的路由代次。
- 提交时核对冻结计划，选路前再检查所有剩余目标。复核仅恢复共享路由。旧授权涉及已变更的目标时，在该目标记录 `PLAN_CHANGED`，停止这批未执行项。无目标交集的独立批次可继续。唯一允许的无写入例外是输入、镜像和运行版本完全相符且自检仍新鲜，此时直接跳过。历史无绑定的待执行项如已有同目标记录，采用相同保护。
- 在“任务记录”选中原任务，勾选失败或未执行目标，重新预检、确认后才会创建关联任务。重复确认或重复幂等请求不会再次写入。可用 `node --test --test-concurrency=1 tests/webui/{jobs,fw3}.test.mjs` 验证同目标重叠、复核后再次重启、同毫秒连续失败、异目标执行、写入前同版证据过期及单独重试。

### 真实进程中断与键盘接管

运行 `node --test tests/webui/lifecycle.test.mjs`。整个用例只使用一个临时 SQLite 目录、同一回环端口、独立 Node 管理进程和 Linux Chromium。中断控制只存在于测试子进程，管理服务没有对应 HTTP 操作。测试结束关闭浏览器与管理进程并清理临时数据库。

1. 先提交 A、B、C 和另一批 B、D。FW3 模拟执行器返回 B 写入完成的测试回执时，在管理服务保存回执前终止进程。旧桌面页重连、新开 320 × 720 页接管。服务均只知道 B 写入结果未知，禁止换路和再次提交新计划。
2. 首次重启时只在测试子进程中改变 B 的路由回读 UID。旧桌面与窄屏页分别确认原故障，窄屏页执行只读复核。新故障 `READBACK_FAILED` 只追加到 B，保留原 `RESTART_UNKNOWN`、原选择代次、A 的成功记录及 C 的未执行状态。核对告警及路由审计。桌面页收到新修订后，在详细记录加载完成前就应清除确认并禁止旧报告下载。刷新后导出整批和单板 JSON，与服务端记录逐字段对照。
3. 再次终止进程，恢复正常模拟器。重启后保留失败记录，拒绝上一进程的确认。窄屏用键盘重新确认只读复核，对照页面、逐步记录、目标事件和持久路由中的新代次。复核成功落盘、旧批次还未出队时再次终止进程。重启后验证 B 留在维护、旧计划失效、D 未执行。
4. 用 Tab、空格、Home、End 和 Enter 选任务、去掉 C、重新预检并只重试 B。在模拟 Host 接纳后申请 B 的独立控制台，再释放。正常退出和重启后核对原审计、旧批次以及重试回执，幂等重放不创建新写入。截图位于 `tests/webui/test-results/lifecycle-*.png`。

每次有效复核若失败，在原目标的 `steps` 中追加 `phase=review` 记录。`code` 保留操作错误，`evidence.stage` 标明预检、维护、恢复通路、选路、身份或释放阶段。仅当本次重新选路时，才记录新 `generation` 和对应的 `evidence.route_fault`。成功另记 `IDENTITY_RECHECKED`，原部署结果与先前失败仍可查。页面显示失败次数和最近一次详情，全部记录可在整批或单板报告中查看。

为兼容原有本机调用，未传 `service_id` 和 `revision` 时沿用原计划确认约定。网页始终成对传递。只传一项、任一值不符、确认无效或计划摘要不一致时拒绝操作，不新增复核记录。可用 `node --test --test-concurrency=1 tests/webui/jobs.test.mjs tests/webui/fw3.test.mjs tests/webui/lifecycle.test.mjs` 复查。

## UI3 · 维护隔离回归

修正取消重试时错误解除原有维护隔离的问题。自检失败或写入结果未知的目标即使再次进入队列，写前取消也要保留维护状态，直到新的自检通过。

在 Linux 执行 `ctest --test-dir tests/webui/build -R '^(firmware.preview|firmware.mock|integration.report|webui.offline)$' --output-on-failure -V`，四项全部通过。其中 `webui.offline` 包含 40 个 Node 测试，40 通过、0 失败、0 跳过，含 11 项 Chromium 交互。测试使用独立临时回环端口，未在后台保留管理进程。

## P1–P3 · 只读仿真结果

“仿真结果”从独立入口查看一份已有的 siant-sim v0.1 报告。构建并生成结果的步骤见[仿真进度](sim.md)。可先生成四节点样例，再启动管理服务，已有结果目录可直接用于最后一行。

```sh
cmake --preset offline -B tests/webui/build
cmake --build tests/webui/build --parallel 4
mkdir -p tests/webui/build/simulations
RUN=$(mktemp -d "$PWD/tests/webui/build/simulations/p3.XXXXXX")
tests/webui/build/bin/siant-sim --experiment configs/experiments/p3-w8a8.json --output "$RUN"
node apps/manager/server.mjs --simulation "$RUN"
```

打开[仿真结果](http://127.0.0.1:8787/#/simulation)。也可选择 P1 的 `p1-fill.json` 或 P2 的 `p2-gemv.json`，每次运行指定新的空目录。未指定 `--simulation` 时仍可使用演示管理台，报告页展示离线启动方法。若显式指定空目录、非法结果或不相符的一对文件，服务拒绝启动。

- 进入报告页会停止订阅演示设备事件。此页仅读取 `GET /api/v1/simulation` 及其按需加载的子报告，没有终端、固件更新或设备勾选操作。仿真节点不会加入 LAB-01 清单。返回集群总览重新取快照。已提交的模拟更新仍由服务独立处理。
- 已载入的总览与各项详情都带有本次管理服务的 `service_id`。同一端口重启后，实验名称和耗时可能仍然相同。旧页面再选实验、轮次、时间线或位置时会核对这个标识。若来源变化或详情已撤下，页面清空旧报告并提示“重读摘要”，重新读取后才能查看新资料。离线报告页不持续探测服务是否在线。
- 顶部给出来源、模式、虚拟耗时和运行状态。Full 与 Functional 按报告的数值校验字段显示结果。Timing 固定显示“仅时序”，不返回数值结论。P3 展示流量、窗口、吞吐、CPU 与 DMA 占用、等待及重叠时间，展开节点可看分配行、指令和内存峰值。缺失项显示未知。多轮默认展示末次执行，可由选择器逐次检查。时间和带宽基于合成参数。
- 无目录时接口返回 `{"available":false}`。有目录时返回 `available=true`、`source=siant-sim`、`measured_hardware=false`、工作负载和选定摘要。数值沿用结果字段名和单位。数据缺失时指标为 `null`，无分节点数据时 `nodes=[]`，节点总数取清单。Timing 的 `numeric_checked=false`、`numeric_valid=null`。原始帧、向量、日志、主机路径和任意扩展字段不进入响应。
- 仅支持 Linux 本地目录，启动时固定读取 `manifest.json` 和 `result.json`，分别限 256 KiB 和 16 MiB。开启跟踪时也可读取受限的 `trace.json`。校验普通文件、目录与文件链接、UTF-8、重复键、嵌套层数、合成来源、实验标识、模式、单位和节点编号。摘要只接受非负安全整数计数和有限的有效比率。浏览器不能指定路径、运行仿真或读取其他文件。重读只取服务启动时载入的报告，切换目录需重启。

浏览器测试默认使用临时数据，不要求已构建模拟器。如需生成真实四节点截图，停止上面的服务后在同一命令行运行以下测试，或把 `RUN` 设为已有四节点 Full 结果目录的绝对路径。

```sh
SIANT_WEBUI_P3="$RUN" npm test --prefix apps/manager
```

Linux 已核对 P1、P2、P3 Full，P3 Timing、超时结果与无参数启动。四节点 Full 样例的虚拟耗时为 104,242,505 ns，乘加 16,777,216 次，数值校验通过。真实报告参与的 48 个 Node 测试全部通过，包含 13 项 Chromium 交互。首次返回总览测试过早检查节点数量，已改为等待设备行可见再断言。桌面 1440×960 和手机 390×844 截图位于 `tests/webui/test-results/simulation.png`、`simulation-mobile.png`，对应全页截图名带 `-full` 后缀。另在 320 px 宽度检查展开节点后无横向溢出。

## P3 · W8A8 八组对照

管理服务的 `--simulation` 也接受 `tools/experiments/compare_w8a8.py` 的输出目录或目录内的 `comparison.json`。

```sh
SWEEP=$(mktemp -d "$PWD/tests/webui/build/sweep.XXXXXX")
python3 tools/experiments/compare_w8a8.py --simulator tests/webui/build/bin/siant-sim --output "$SWEEP"
node apps/manager/server.mjs --simulation "$SWEEP"
```

同一个[仿真结果入口](http://127.0.0.1:8787/#/simulation)显示 1、2、4、8 节点的串行与流水线两种调度。选择条形图中的某次实验，下方可看详细报告。可切换耗时、加速比、并行效率、CPU、DMA、DDR、窗口占用率、等待和节点内存峰值。每种调度以自己的单节点耗时计算加速比。总节点时间为虚拟耗时乘以节点数。功耗与货币成本未知。

- `GET /api/v1/simulation` 在对照模式返回 `kind=comparison`，含共享与每节点资源参数及 `results`。每项包含可选取的固定 ID 和 `detail_available`。`GET /api/v1/simulation/runs/{id}` 只从内存映射取已载入的 `serial-1` 至 `pipeline-8` 八个登记实验，未知 ID 和路径无效。
- 独立对照文件最多 256 KiB。服务校验八项组合、调度、虚拟耗时、加速比、效率、占用和窗口预算。存在子目录时与其 `run/manifest.json` 和 `run/result.json` 的构建、配置、执行状态、数值检查、计数及内存峰值交叉核对。子目录和文件均不跟随链接。仅有对照文件时可查看图表，无详细报告的实验不宣称数值校验通过。
- 在 Linux 用八组实际结果检查，四节点串行和流水线分别为 126,518,249 ns 与 104,242,505 ns。八节点分别为 65,184,236 ns 与 56,105,814 ns，后者需要 16 个窗口，前者只用 8 个。两者的共享 DDR 上限均为 320 MB/s。切换选项不会触发运行或修改模拟设备。

运行 `SIANT_WEBUI_COMPARISON="$SWEEP" npm test --prefix apps/manager` 可在 `tests/webui/test-results` 生成 `simulation-comparison.png`、`simulation-comparison-mobile.png` 和全页截图。八组对照新增 5 项独立测试，覆盖分离摘要、伪造字段、路径拒绝、浏览器切换和窄屏显示。

## 仿真轮次与时间线

结果包含 `repetitions` 时可逐轮查看，末次需与顶层记录一致。服务最多接受 64 轮，根摘要的 `rounds` 只列轮次、执行状态、虚拟耗时和数值检查标记。`GET /api/v1/simulation/rounds/{n}` 按已登记序号读取该轮的完整摘要。

- 具有有效 `trace.json` 的 P3 显示“资源时间线”。可筛选单个节点、所有轨道或共享窗口，缩放到 256 倍并平移。点击色块或使用左右方向键查看起止和持续纳秒、节点、批次、指令、窗口、字节与等待原因。每个节点视图都包含所有节点共用的控制口和 DDR。右侧占比按整轮统计，独立轨道可以重叠。
- 只保留批次时刻的 P2 和 P3 显示“端点批次时间线”。端点区间包含帧、等待及执行，只用于观测批次，不能拆分成 CPU 或 DMA 忙时。无时间区间的报告不显示时间线。
- 按需展开时分别读取 `GET /api/v1/simulation/timeline`、`GET /api/v1/simulation/rounds/{n}/timeline` 或 `GET /api/v1/simulation/runs/{id}/timeline`。服务从跟踪文件的整数纳秒字段构造区间，核对微秒导出、各轨道互斥、资源忙时和等待总量。跟踪文件上限 16 MiB、65,536 条事件。批次视图每轮最多 16,384 项。响应只有选定字段，不包含轨迹元数据、向量或命令帧。

在 Linux 生成可复现的三轮报告。测试会选取第 1 轮，逐段检查、缩放后再切换节点和轮次。

```sh
ROUNDS=$(mktemp -d "$PWD/tests/webui/build/rounds.XXXXXX")
python3 - "$ROUNDS" <<'PY'
import json, sys
from pathlib import Path
p = Path('configs/experiments/p3-w8a8.json')
ex = json.loads(p.read_text())
ex.update(hardware=str((p.parent / ex['hardware']).resolve()), repetitions=3, trace=True)
(Path(sys.argv[1]) / 'experiment.json').write_text(json.dumps(ex))
PY
tests/webui/build/bin/siant-sim --experiment "$ROUNDS/experiment.json" --output "$ROUNDS/run"
SIANT_WEBUI_ROUNDS="$ROUNDS/run" npm test --prefix apps/manager
```

Linux 的 `integration.simulation_view` 和 `webui.offline` 均通过，后者共 57 项通过、0 失败、0 跳过。三轮四节点 Full 各有 30 条轨道、2,948 个区间。另核对超时、尾块、串行和 Timing 等实际报告。桌面及手机截图为 `simulation-timeline.png`、`simulation-timeline-mobile.png`，均位于 `tests/webui/test-results`。

### 启动探测与复位超时

打开标准仿真结果时，启动失败摘要保留探测或复位阶段、已完成指令数以及有记录的批次和序号。P3 和单轮 Tiny 的资源时间线允许失败的启动事务使用批次 0，尚未生成模型位置。选择截断段可查看观测截止和实际持续时间，极短的截断段以短标记显示。若轨迹未记录计划结束时间，页面不推算。仅有汇总或端点批次的 P1、P2、P5 会提示缺少逐段观测。P5 仍只使用既有摘要入口，不读取原始事件或向量文件。

读取器核对启动状态、可见收据、超时时限、请求次数及有记录的资源忙时。重试从实际获得发送机会时起计时。回归覆盖伪装成功、批次与序号不符、错误时限、截断结束越界、发到一半的应答及 CPU 已占用但尚未完成指令。旧版空轨迹仍保留失败摘要。

在 Linux 仓库根目录执行下列 Bash 命令。可选设置 `SIANT_WEBUI_STARTUP` 为八组离线仿真样例的父目录，子目录名及预期数值见 `timeline.test.mjs`。

```sh
node --test --test-concurrency=1 tests/webui/{reference,model,simulation,timeline,metrics,comparison,design}.test.mjs
node --test --test-concurrency=1 --test-name-pattern='^startup timeout|^resource timeline' tests/webui/browser.test.mjs
```

带样例执行时，报告检查 41 项和 Chromium 定向检查 4 项均通过。另对 P1 至 P5 共八份启动超时报告逐份做 390 × 844 视口检查，含 UART TX 1 ns、CPU 66 ns、UART RX 半帧和共享控制口。仅使用离线仿真数据。

## FW4 · .ioc 导入与原生工程导出

“外设预览”中的“导入 .ioc”提供登记样例和本地文件两种来源。选择本地文件后需主动点击“分析文件”，仅传输文本。Linux 管理服务将内容传入 `siant-fw import-ioc` 的标准输入，不会打开用户路径或调用 CubeMX。可核对映射行、未映射的键名与行号、沿用样例的项以及资源冲突。未映射值不回显。

1. 用“载入登记样例”预览 `h723-lab.ioc`，确认 PB11 / PB10、DMA1 Stream 2 / 3、921600 baud。选择或分析另一文件会撤下先前结果。候选设置只读，可导出附带映射的 JSON。
2. 点击“采用候选并复核原生配置”。只将七项受支持参数交给原生检查器，比对输入 SHA-256。之后才能下载原生源码工程。未映射的外设不会随之导入。使用前需单独核对板型和沿用的配置。
3. “下载工程 ZIP”由 `siant-fw preview-project` 导出。生成器通过 `expected_input_sha256` 在生成前锁定预览摘要。管理服务在下载前独立核对归档大小、常规文件、单层 `project/` 路径、扩展名、CRC、目标和清单构建标识。只下载源码与配置，禁止二进制、用户 .ioc 原文和外部路径。ZIP 不加入模拟更新队列。

`POST /api/v1/firmware/import-ioc` 需要 `mode=mock`、`inventory_revision` 和 `sample=h723-lab` 或 `ioc` 文本二选一。限 UTF-8 128 KiB，JSON 请求体上限 256 KiB。`POST /api/v1/firmware/preview-project` 需要相同模式与清单版本、完整 `settings` 和已复核的 `input_sha256`。成功返回 `application/zip`，配置过期为 HTTP 409。两项操作均禁用额外字段、查询参数和自定义命令。

Linux 已验证 CLI 与浏览器下载的原生 ZIP 字节一致，真实 Linux 生成的 9,500 B .ioc 也通过 Chromium 导入、复核和下载。可设置测试变量 `SIANT_WEBUI_IOC` 为同类兼容文件的绝对路径，再运行 `npm test --prefix apps/manager`。不设置时使用仓库样例。截图为 `tests/webui/test-results/ioc-generated.png`、`ioc-generated-mobile.png` 或样例的 `ioc-sample.png`、`ioc-sample-mobile.png`。测试不记录源文件路径。

## P4 · Tiny 模型报告

`node apps/manager/server.mjs --simulation "$MODEL_RUN"` 载入 `tiny-zero` 或 `tiny-dense` 的目录。`GET /api/v1/simulation` 返回 `kind=model`、推理计时、KV 流量与容量、ID、输入位置和验证摘要。`GET /api/v1/simulation/validation/{position}` 按登记位置提供层号、最大绝对误差、生产批次和校验状态。

- 服务只读取 `manifest.json`、`summary.json` 和 `validation-summary.json` 三份摘要。若有单轮 Tiny 轨迹，沿用时间线大小与事件限制，保留阶段、位置、层号和 KV 头索引。不会打开模型映像、执行计划、原始向量、`validation.json` 或 `result.json`。
- 摘要和验证摘要分别限制 512 KiB 和 4 MiB，最多 512 个输入位置、64 层、16,384 条位置与层的组合。跨文件检查身份、精度、位置、时刻和校验状态，另核对首个 token 的时刻及首尾 token 间的平均速率。
- 前缀验证没有生成输出，隐藏生成速率。Timing 仅显示回放 ID 和回放速率，隐藏数值结论。每位置可查看已提交长度与 Host 读取时长，失败位置保留尚未提交的状态。时钟从模型已加载时开始，包含共享 DDR 和模拟 Host 读取，采样成本设为零，不含分词。

在已构建支持 Tiny 的模拟器后可复现桌面和手机检查。

```sh
MODEL_RUN=$(mktemp -d "$PWD/tests/webui/build/model.XXXXXX")/run
tests/webui/build/bin/siant-sim --experiment configs/experiments/tiny-dense.json --output "$MODEL_RUN"
SIANT_WEBUI_MODEL="$MODEL_RUN" npm test --prefix apps/manager
```

已用两套 Tiny 模型、F32/W8A8/W4A8、Full/Timing 共 12 项真实仿真目录，以及两套带轨迹的 Full 和一个超时样例检查。可选环境变量 `SIANT_WEBUI_MATRIX` 指向含 `tiny-{zero,dense}-{f32,w8a8,w4a8}-{full,timing}` 子目录的矩阵，`SIANT_WEBUI_TIMEOUT` 指向初始位置超时的样例。实测 68 项 WebUI 测试通过，覆盖延迟响应、窄屏生产批次可见性与异常输入。截图见 `tests/webui/test-results/simulation-model.png`、`simulation-model-mobile.png`、`simulation-model-replay-mobile.png`。

## P5 · 解码器与独立参考

`--simulation` 接受 SmolLM2-135M 的 `decoder` 目录。只载入三份摘要，以及可选的 `reference-check.json`（上限 4 MiB）。报告保留模型修订、映像摘要、映像大小、批次数、权重流量、CPU 忙时比和各层的生产批次。不读取映像、分词文件、批次明细、轨迹、计划或向量，不返回生成文本和输入路径。

1. 无独立检查记录时，完整执行标为“已执行数值运算、未独立验证”。探测超时和 Timing 模式均不显示独立校验结论。
2. 附独立检查记录时，核对 `manifest.json`、`summary.json`、`validation-summary.json` 三份原始字节的 SHA-256，以及实验、精度、模型修订、映像、输入和生成 ID。检查逐位置计数、最大误差和首差。内容不匹配时拒绝加载。管理服务不会重新运行参考计算，也不会读取完整 `validation.json` 验证向量。运行目录来自操作者信任的本地来源。
3. `GET /api/v1/simulation` 的 `executed_numeric` 标明执行与否，`validation.independent=true` 表明具有匹配的独立参考记录。位置接口 `GET /api/v1/simulation/validation/{position}` 的 `reference` 含八个字段各自的最大绝对误差、binary32 差异数、最高分 ID 与参考 ID。自由生成发生首差时仅标注已经比较的位置。层记录只展示生产批次。

已用 F32、W8A8、W4A8 各一套固定前缀、贪心生成和 Timing 回放目录联调，另读初始探测失败样例。六份独立检查报告均匹配。固定前缀每次比较 1,029,504 项，贪心生成每次比较 1,176,576 项。最大批次数为 468,216，浏览器每次仅取一个位置的 30 层记录。

运行 `npm test --prefix apps/manager` 可复现测试。可选环境变量 `SIANT_WEBUI_DECODER` 指向未附独立检查的 Full 成功目录，`SIANT_WEBUI_PROBE` 指向首个探测超时目录，`SIANT_WEBUI_REFERENCE` 指向附有独立检查的 Full 成功目录。实际截图为 `tests/webui/test-results/simulation-decoder.png`、`simulation-reference-overview.png`、`simulation-reference.png` 和 `simulation-reference-mobile.png`。

### 固定词元之后的自由生成

`--simulation` 按 `prompt_ids` 和 `forced_ids` 的先后顺序读取固定输入。开始生成时，首个选词位置的零基下标为两段长度之和减一。每次选词的时间须等于对应位置的结束时刻，最后一次选词不再反馈。词表内的任意 ID 都可作为 `eos_id`，旧清单缺省为 0。固定输入中的同名词元不会使生成停止。选中 EOS 且同时达到输出上限时，记录为 EOS。

兼容原有 `siant-numpy-ordered-binary32-v1` 报告。若报告含 `run_adapter`，额外检查名称 `siant-smollm2-run-v1`、首个选词下标（仅固定输入时为 `null`）、EOS、停止原因和两项工具摘要的格式。管理台不会读取工具源码，摘要的真实性仍依赖外部校验。生成报告在首差处截止，若首差早于首个选词位置，已对照的生成 ID 必须为空。

Linux 上使用四份 W8A8 离线仿真结果与独立参考联调。下表的 ID 均为模型输出，四份记录的 binary32 差异数均为 0。

| 目录 | 首次选词下标 | 生成 ID | 停止原因 | 比较项数 |
| --- | ---: | --- | --- | ---: |
| `control` | 0 | 6515 | 达到输出上限 | 147072 |
| `combined` | 5 | 3575 | 达到输出上限 | 882432 |
| `custom-eos` | 4 | 260 | 遇到 EOS | 735360 |
| `forced-eos` | 5 | 3575、282 | 达到输出上限 | 1029504 |

将 `SIANT_WEBUI_GENERATION` 设为包含以上四个目录的父目录后，运行 `node --test --test-concurrency=1 tests/webui/{reference,model,design}.test.mjs`。本轮 22 项通过，未设置变量时使用合成夹具检查同类边界。另以 Chromium 核对后三组的输入、生成 ID、停止原因和页面宽度，3 项通过。未重复运行全套 CTest，未接入实体设备。

## UI4 · 模拟通路审计与重启隔离

点击总览的“MockRouter · 审计”，查看独占状态、模拟回读能力、当前目标、选择代次与最近记录。未实现实板驱动。`uart` 和 `mock_update` 只表示模拟会话用途。测试可以注入断开失败、超时、UID 变化、过期回读和模拟适配器离线，管理 API 不接受故障注入或驱动路径。

- `GET /api/v1/routers/mock-01/audit` 提供最近 32 条记录、服务和清单标识、当前通路状态。CLI 服务在原 SQLite 数据库中独占保存最后 256 条状态。日志包含代次、用途、时间、目标、模拟身份、任务关联和错误码，不记录会话凭据、路由键或终端数据。
- 选路前确认适配器支持所需模拟通道并且已空闲。模拟选路与断开各有 1 秒截止时间。每次交换核对选择、操作、通道和身份，250 ms 定时检查活跃终端，模拟更新则由作业逐步核对。断开后还需独立回读。状态未知时隔离整个共享组。
- 未能确认断开的会话在服务重启后失效，并保留上次选择代次。终端和轮询的隔离只能由操作者确认后复核。`POST /api/v1/routers/mock-01/recover` 要求 `mode=mock`、`inventory_revision`、`service_id`、`revision`、`generation`、`target_id` 和 `confirmed=true` 与最新隔离记录一致。该动作只检查并断开模拟通路，不重放请求。若涉及更新，则仅允许从原任务的 `review` 入口复核，普通恢复返回 `REVIEW_REQUIRED`。
- 读取日志不会轮询设备。连接中断、通路变化或服务重启后需重读，旧确认失效。关闭管理服务时主动结束终端。部署中断则保留未决记录，包括刚获得通路、尚未写入身份检查点的时刻。

`node --test tests/webui/route-audit.test.mjs tests/webui/jobs.test.mjs tests/webui/router.test.mjs` 覆盖单独进程异常退出、旧会话拒绝、错误恢复对象、超时和外部切换、主动断开、作业复核与日志上限。Linux 实测 79 项网页测试和 7 项相关 CTest 通过。桌面和手机证据为 `tests/webui/test-results/audit.png` 与 `audit-mobile.png`。

## P6 · 调度与窗口

模型页支持 `serial` 串行、`row-sharded` 按行分片、`batched` 同步合帧和 `pipeline` 异步合帧。前两项只允许每节点一个窗口，后两项支持一个或两个。清单和摘要中的调度、窗口数必须一致。兼容没有显式调度选项的早期单窗口报告。

展开“调度开销、权重流量与 CPU 负载”查看提交批次、MCU 与控制请求帧、指令数，以及累计重叠与等待时间。多节点累计忙时可能超过虚拟耗时。节点详情还包含 UART 忙时、DMA 排队、最长 DMA 和结束时刻。缺失值保留为未知。

已检查 16 个实际运行目录，包含 1/2/4/8 节点、三种精度及 Full 和 Timing。双窗口 W8A8 单位置样例提交 14,218 批次，包括 6,192 个 MCU 请求帧与 8,026 个控制请求帧。`SIANT_WEBUI_PIPELINE` 指定已有的双窗口异步合帧目录后，`npm test --prefix apps/manager` 会写出 `tests/webui/test-results/simulation-pipeline.png` 与 `simulation-pipeline-mobile.png`。

## UI4 · 模拟 Host 交接

`MockHost` 是服务内部的离线适配器，目标详情的 `host` 对象提供派发状态、独立代次、累计命令发出数和应答数。计数以十进制字符串保存。模拟心跳不会增加命令计数。演示中主动运行 GEMV 的节点在空闲时每轮同步完成一个模拟指令。共享命令口仍由 Host 持有，网页不能另行分配 ISA 序号。

- 更新任务先阻止新的模拟派发。命令应答、DMA、窗口和同步依赖必须全部排空，才能进入已移交的维护状态。每个完成回调绑定服务、目标、Host 代次和操作。重复、迟到或来源不同的回调无效。无待处理操作时可直接移交。排空证据保存在原任务步骤中。
- `draining` 阶段可取消，尚在途的回调仍可安全完成。管理服务等待上限为 15 秒。若模拟 Host 不可用或超时则暂停该目标，任务停止且不选路。若已经选路后失去维护状态，则隔离调试组，等 Host 就绪后从原任务复核。自检失败或写入结果不明时不允许自动重新参与派发。
- 模拟命令回调和掉线注入只供进程内测试使用，不提供网页入口。该流程没有覆盖真实 Host 调度器、多节点耦合推理作业、实体串口或用户路由板。

`node --test --test-name-pattern='host|drain|maintenance' tests/webui/jobs.test.mjs tests/webui/browser.test.mjs` 覆盖转交、取消、超时、选路后掉线和桌面与手机状态。Linux 已验证 85 项 WebUI 测试与 7 项相关 CTest。截图为 `tests/webui/test-results/host-drain.png`、`host-drain-mobile.png`。

## P6 · 解码方案比较

`node apps/manager/server.mjs --simulation "$DESIGN"` 接受 `design.json` 或包含它的目录。服务只读取 `decoder-design-v1` 的固定索引与每个 `<key>/run` 中的 `manifest.json`、`summary.json`、`validation-summary.json` 和 `reference-check.json`。每份文件上限 128 KiB，最多 64 个方案。禁止链接、越界名称和同名方案。

- 首次加载检查模型修订、独立参考报告的三项摘要绑定，以及索引中的清单、运行摘要和参考文件 SHA-256。全部实验必须为 Full、5 个共同输入 ID、贪心生成 4 个 token、8 个位置和相同模型修订。仅接受数值检查通过的完整实验。索引的 `ledger_sha256` 用于展示，服务不会打开或验证原始批次日志。
- `GET /api/v1/simulation` 返回 `kind=design`、`baseline` 和 `results`。`GET /api/v1/simulation/runs/{key}` 返回具体报告，`GET /api/v1/simulation/runs/{key}/validation/{n}` 只返回该实验所选位置。HTTP 不接收文件名或查询参数。
- 支持按分组查看方案，比较总耗时加速比、生成速率、首个 token 时刻、总耗时、批次数、CPU、DMA、DDR、控制通道及窗口占用和内存峰值。总耗时加速比为基线耗时除以当前耗时。默认选择该值最高的方案，展开参数差异可核对主频、命令口、数据口、共享带宽、分块和窗口等假设。合成时钟和带宽仅用于分析，未确认硬件可用性。各自数值校验成功的不同精度方案可能输出不同 ID，页面会另外标注。

Linux 已核对 2 组小样和 43 组完整对照的 344 个位置。网页 89 项测试和 7 项相关 CTest 通过。`SIANT_WEBUI_DESIGN="$DESIGN" node --test --test-name-pattern=design tests/webui/browser.test.mjs tests/webui/design.test.mjs` 可重跑。证据为 `tests/webui/test-results/simulation-design.png`、`simulation-design-mobile.png` 和 `simulation-design-precision-mobile.png`。

## P7 · 批次保留与归一化权重

模型页显示 `ledger=digest` 或 `full`、计划日志字节数、全程及单位置批次编号和 SHA-256，以及归一化权重的流送、驻留或分布策略与读写成本。管理服务检查模式、声明的可回放标记、文件名、逐位置连续范围与总字节数。不会打开 `batches.jsonl`，也不声称已经重算原始批次摘要。若方案索引和运行摘要都声明此项，两者必须一致。

计划批次不计启动探测。失败或取消后保留的计划行可能尚未提交，页面另列已提交批次。Linux 已核对同一运行的两种保留模式，合计均为 39,853,750 B，声明摘要相同。91 项网页测试与 7 项相关 CTest 通过。可用 `SIANT_WEBUI_LEDGER="$DIGEST" SIANT_WEBUI_LEDGER_FULL="$FULL" node --test --test-name-pattern=ledger tests/webui/reference.test.mjs tests/webui/browser.test.mjs` 重跑，手机截图为 `tests/webui/test-results/simulation-ledger-mobile.png`。

## UI4 · 长连接与断线恢复

- `/api/v1/events` 仅收当前服务标识与十进制游标。每 3 秒发送一次传输层 ping 和包含原有数据游标、服务端时间的 `heartbeat`。上次 ping 未收到对应 pong 时只关闭该连接。心跳不更新设备观测、不分配指令序号，也不续约终端。浏览器在 9 秒无消息时断开重试。
- 实时事件、历史补发、独占会话帧、订阅应答和心跳共用每连接 256 KiB 的发送缓冲上限。积压时服务以 1013 关闭连接，原作业继续。浏览器恢复时重取快照。未确认的串口发送不会自动重试。
- 无法补发时 `gap.reason` 标明 `service_changed`、`invalid_cursor`、`cursor_ahead` 或 `history_lost`。只有当前服务的历史被淘汰时，`missing` 才包含闭区间的两端。游标保留十进制字符串，浏览器按整数比较。公开事件与终端的帧缺口独立处理。

`node --test tests/webui/events.test.mjs tests/webui/api.test.mjs tests/webui/state.test.mjs` 验证缺失和过期 pong、有界发送、游标跨越 2⁵³、会话独占和断线重播。`node --test --test-name-pattern='idle browser|browser keeps old|terminal' tests/webui/browser.test.mjs` 用 Chromium 检查空闲超时、过期观测、日志缺失、服务实例变化和终端重订阅。

## P7 · 512 步长上下文

单次报告的 `manifest.json` 上限 256 KiB，`summary.json` 上限 512 KiB，`validation-summary.json` 与可选 `reference-check.json` 各限 4 MiB。保持最多 512 个输入位置和 16,384 条逐层记录的限制。服务在启动时校验摘要，浏览器按页选取标量，无需载入完整向量或执行计划。

超过 16 个位置时，`GET /api/v1/simulation` 的 `position_index` 给出总数、每页 16 条、初始页、每页均值、最慢位置及其虚拟耗时。`positions` 只含初始页，若有首差则直接定位该页。`GET /api/v1/simulation/positions/{page}` 读取从 0 开始的页，`GET /api/v1/simulation/validation/{n}` 读取对应的全局位置。`read_id` 绑定当前运行的摘要文件集合。若翻页期间同名实验的内容改变，页面要求重读。

已在 64 MiB 的 Node 老生代上限下核对 512 个位置、每位置 30 层的 W8A8 示例。独立参考检查覆盖 75,300,864 项，逐位差异为 0。首页 API 响应约 11 KiB。Linux 99 项网页测试与 7 项相关 CTest 通过。

- `SIANT_WEBUI_CONTEXT="$FULL" node --max-old-space-size=64 --test tests/webui/context.test.mjs`
- `SIANT_WEBUI_CONTEXT="$FULL" node --test --test-name-pattern='long context' tests/webui/browser.test.mjs`

实际浏览器截图为 `tests/webui/test-results/simulation-context.png` 和 `simulation-context-mobile.png`。

## P7 · 外部 CPU 周期档

对 `hardware.cost.profile=external-v0.1` 的仿真清单，管理服务只读取清单内嵌的 `cost_profile`、`cost_defaults` 与 `source`。不打开引用的成本文件，不展示来源说明中的任意文本、文件名或目录。

`GET /api/v1/simulation` 的 `timing_sources` 标明 CPU 与各链路的参数来源。CPU 可以来自外部合成档或拟合档。命令、数据、控制通道和 DDR 仍须标记为合成参数，且 `measured_hardware=false`。页面列出派发周期、AXI 和 DTCM 的每字节周期、自定义算术倍率及额外周期。自定义项与继承的合成基准项必须无重叠并覆盖全部 22 个可调算子与格式组合。覆盖项数与实际执行次数无关。

已用外部合成档的五位置 Tiny 实验验证 GEMV 和 RMSNORM 参数，另有 20 项沿用默认值。Linux 103 项网页测试和 7 项相关 CTest 通过。`SIANT_WEBUI_COST="$COST" node --test --test-name-pattern='CPU|external parameters' tests/webui/cost.test.mjs tests/webui/browser.test.mjs` 可复核。截图为 `tests/webui/test-results/simulation-cost.png` 和 `simulation-cost-mobile.png`。

## P6 · 成对并行

`schedule=paired` 用于 2 或 4 节点的 Tiny 与解码器实验，要求每个节点具有两个窗口。成对计算 K / V 和门控 / 上投影时，两个等大的节点组分别承担一组投影。模型页显示组大小、窗口数与同一运行内的耗时和验证状态。

已核对 2 / 4 节点的 F32、W8A8、W4A8 Tiny 实验及 4 节点 W8A8 解码器共 7 套样例。Linux 105 项网页测试和 7 项相关 CTest 通过。`SIANT_WEBUI_PAIRED="$PREFIX" node --test --test-name-pattern=paired tests/webui/reference.test.mjs tests/webui/browser.test.mjs` 中的可选前缀指向 `-tiny-{2,4}-{f32,w8a8,w4a8}` 与 `-smol-4-w8a8` 前面的目录名部分。

## H723 · Linux CubeMX 离线证据

`node apps/manager/server.mjs --cubemx-report "$BUNDLE"` 在启动时读取已归档的 Linux CubeMX 报告。外设配置预览的“Linux CubeMX 证据”页显示这份静态记录。可与 `--simulation` 同时使用。未指定报告时原生预览、`.ioc` 导入和工程导出仍然可用。

- 指定单一目录时只读 `cubemx-evidence.json`（最多 256 KiB）与可选 `command-report.json`（最多 64 KiB）。也可指定前者的文件名。核对 H723ZET6、封装、复用引脚、目标时钟、DMA 资源、HAL 时基源码检查与警告。只有 `.ioc` 字节数、SHA-256 和七项配置均匹配时，才把当前候选与归档关联。原生设置相同不能证明 `.ioc` 相同。此操作保持候选报告原本的 `generator_verified=false`。
- 链接报告须绑定资源报告原始字节的 SHA-256。核对命令功能集、软件包、时基、DMA 和 UART 向量、构建标识和地址。旧文件缺少绑定时标为未绑定。若只有生成结果，不推断 ELF 或启动状态。
- 指定包含 `runtime_boot.json`（最多 32 KiB）的总目录或该文件时，服务只读同级的 `hal-command-rx0` 和 `hal-command-rx2` 两组报告。查验各自的命令报告摘要和 BIN 标识。分别展示资源生成、ELF 链接、模拟外设启动和实板验证。模拟启动报告以 `synthetic_mmio` 为限，含收发回绕、时基及故障检查。仅有六条命令，真实数据口、推理与实物启动均未验证。OCTOSPIM 复用选项仅为芯片候选，标明受限项和未分配状态。
- `GET /api/v1/firmware/cubemx-report` 返回启动时投影的固定字段，拒绝路径参数。只读归档接口不调用 CubeMX、编译器、探针、烧录工具或模拟启动器。服务重算各报告的 SHA-256，镜像和 ELF 摘要来自档案，不另读二进制文件。报告需来自操作者信任的本机目录。

实际 RX0 和 RX2 各完成 87 帧、2 次 RX 环形 DMA 回绕与 20 次模拟时基更新。Linux 110 项网页测试和 7 项相关 CTest 通过。可用 `SIANT_WEBUI_CUBES="$BUNDLE" SIANT_WEBUI_CUBE="$BUNDLE/hal-command-rx0" SIANT_WEBUI_CUBE_IOC="$IOC" node --test --test-name-pattern=CubeMX tests/webui/cubemx.test.mjs tests/webui/browser.test.mjs` 重跑。`IOC` 指向与 RX0 归档匹配的输入文件。截图为 `tests/webui/test-results/cubemx-evidence.png` 和 `cubemx-evidence-mobile.png`。

模拟启动的内核证据单列。只有 `runtime_boot.json` 同时给出 `cpu_model=Cortex-M7`、`cpu_model_verified=true`、`double_probe=vcvt.f64.f32` 和两份镜像的内核编号 10 时，网页才标记 M7 模型已核验。旧归档保留帧数、时基和自检记录并标为内核未核验。标记残缺、编号冲突或探测结果不符的报告会被拒绝。可设置 `SIANT_WEBUI_M7` 与 `SIANT_WEBUI_LEGACY` 分别指向新旧总目录，运行 `node --test --test-name-pattern=CubeMX tests/webui/{cubemx,browser}.test.mjs`。

## UI4 · 目标历史与事件索引

在设备详情点击“目标历史”，可以按模拟 MCU 查找所有持久化部署，或查看近期观测、更新步骤、会话结束和通路状态。打开历史不会轮询或选路。页面显示读取时间，点击“重读记录”刷新，断线时只显示上次记录。总览使用实际占用或预约通路的任务 ID 打开详情，即使它已超出最近 25 项。

- `GET /api/v1/targets/{id}/history` 每页返回最多 8 个部署摘要。`next` 不为空时访问 `GET /api/v1/targets/{id}/history/{next}`。跨目标游标或未知任务会被拒绝。可从任意历史任务打开原任务详情、查看逐板步骤与导出报告。
- 最近观测按接收时间倒序，每目标最多 24 项。只记录当次收到的状态、进度或诊断值，不刷新缓存字段的年龄。每目标另有当前服务最多 32 项事件和最近 16 个持久化通路状态。服务重启后可恢复部署与通路记录，当前服务的活动事件不会伪装成上次启动时的实况。
- `job.step` 只在所属作业落盘后发送，包含阶段、序号、时间、结果及通路代次。`session.ended` 区分主动释放、租约到期、服务关闭和通路隔离。`alert.raised` 标明设备、通路或更新任务来源。公开事件与历史摘要不含会话凭据、终端字节或客户端消息 ID。

`node --test tests/webui/activity.test.mjs tests/webui/jobs.test.mjs tests/webui/router.test.mjs tests/webui/route-audit.test.mjs` 验证隔离、历史翻页、重启恢复、过期观测及超过 25 项的预约队列。`node --test --test-name-pattern='target history' tests/webui/browser.test.mjs` 生成 `tests/webui/test-results/activity.png` 和 `activity-observations-mobile.png`。

## 管理接口 · 输入校验

REST 仅接受固定接口路径和允许的字段。含查询字符串、重复 JSON 键、非有限数值或超深嵌套的请求返回 400。刷新不接受设备字段覆盖，终端操作只用原目标、用途与会话代次。令牌由授权头或私有订阅携带，禁止放进 URL。WebSocket 升级仅接受一次服务 ID 与游标，订阅也拒绝重复键。`node --test tests/webui/api.test.mjs tests/webui/events.test.mjs` 覆盖拒绝后无选路、无数据发送和客户端分离。

## UI4 · 观测时效与计划版本

设备总览的“最久未刷新”可跳转到最早收到运行状态的目标。REPORT 可显示空闲和已停机。运行中的任务名称、进度及故障说明仅使用同一来源且未过期的观测。没有任务进度时不显示进度条。

“固件不一致”筛选版本、镜像或配置摘要不符的目标。“运行待核验”包含诊断过期、仅版本相同和自检失败。只有未过期的模拟诊断同时给出匹配的运行版本、镜像和配置摘要以及通过的命令自检时，才标为模拟验证通过。

“待完成更新”按每个目标的未结束任务筛选。快照的 `pending_update` 给出最早未结束任务、阶段与总数。计划变更通过 `device.planned` 发布，不刷新观测时间。取消、排队、完成和重启恢复均以持久化作业为准。

Linux 120 项网页测试和 7 项相关 CTest 通过。可用 `node --test --test-name-pattern='exact version|old reservation|queued plans|REPORT states' tests/webui/{browser,jobs,state}.test.mjs` 复核。

## P7 · 只读成本校准

`node apps/manager/server.mjs --simulation "$FIT"` 接受 `tools/calibration/fit.py` 导出的目录或其中的 `calibration.json`。浏览器访问 `/#/simulation` 查看成本校准。点击 CPU 或链路分组可比较训练集与留出集，指标可选平均绝对误差、P95 绝对误差、最大绝对误差和平均绝对百分比误差。平均偏差用预测减观测的有符号值，MAPE 由比率转为百分比。周期与纳秒分开绘制。

- 默认启动时只读 `calibration.json`（256 KiB）、`profile.json`（64 KiB）与 `samples.csv`（4 MiB，最多 12000 条）。核对配置与样本表的 SHA-256、来源与分组。按输入特征、系数和整数向上取整规则复算预测，拒绝错误统计及训练和留出共用同一设计点。
- `GET /api/v1/simulation` 返回 `kind=calibration`、各组统计和最大绝对误差对应的留出点，不提供样本表原文。`sample_source` 与 `observations_measured` 仅说明报告对输入的声明，`measured_hardware=false`。未指定原始观测时返回 `observations_verified=false`，页面仍显示“原始观测 · 仅报告声明”。
- 校准结果与设备清单、仿真参数及任务队列隔离。页面不触发命令或写配置。报告来源应为可信本机目录。

Linux 正式合成样例共 9 组、47 条训练及 27 条留出记录。复核命令为 `SIANT_WEBUI_CALIBRATION="$FIT" node --test --test-name-pattern=calibration tests/webui/{browser,calibration}.test.mjs`。截图为 `tests/webui/test-results/simulation-calibration.png`、`simulation-calibration-mobile.png` 与 `simulation-calibration-detail-mobile.png`。

### 链路带宽是否唯一

在“分组误差”中选数据链路、DDR 或控制链路。页内给出原报告最大绝对误差对应的留出传输长度、是否换向，以及能精确解释全部训练点的整数带宽个数。同一组的最坏点并列时沿用样本表中第一条。下限与上限分别是这些解在该留出条件下可达到的最小和最大预测值，中间的时长可能无法达到。留出观测不参与推导，管理台不重选拟合参数、不修改归档，也不作实板性能判定。

`GET /api/v1/simulation` 保留原 `worst_holdout`。仅纳秒组新增同级 `link_ambiguity`，含 `bytes`、`change`、`status`、`count`、`min_ns` 和 `max_ns`。端点为十进制字符串，避免大整数丢失末位。两种方向各自的最长传输须至少是最短传输的两倍。若缺方向或跨度不足，返回 `incomplete`，解数未知。条件充分且没有精确解时返回 `no_exact`，解数为 0。这两种状态的端点均为 `null`。有精确解时返回 `exact` 和实际个数。每种方向只需核对至多三个整数截距，再对全部训练点取合法带宽区间的交集。建立与换向时间各限 0 到 4,294,967,295 ns，带宽限 1 到 4,294,967,295 B/s。

用下文 74 条合成样例启动后，三组的最坏留出点均为 256 B、不换向。数据链路有 9,766 解，DDR 有 244,140 解，控制链路有 39,063 解。各组预测上下限分别重合于 7,020、1,184 和 3,860 ns。另一个 64 MB/s 合成样例有 1,376 解，在 65,536 B、不换向时预测端点为 1,025,995 和 1,026,026 ns。

Linux 运行 `SIANT_WEBUI_CALIBRATION="$FIT" node --test --test-concurrency=1 --test-name-pattern='^calibration' tests/webui/{browser,calibration}.test.mjs` 通过 15 项，覆盖 12,000 行、重复点、相互矛盾的观测、缺方向、整数边界及 Chromium 1440 和 320 像素布局。极值夹具显示 268,435,456,000,000,001 ns。另对 120 组合成训练点逐一核对 10,958 个候选带宽，解数和预测端点均吻合。

### 可选的原始观测核对

可在启动时显式传入 `--calibration-observations`。沿用 `--simulation` 指定拟合目录或其中的 `calibration.json`。在仓库根目录复现合成样例时，`$FIT` 须是尚未创建的输出目录。

```sh
INPUT=configs/calibration/synthetic.json
FIT="$(mktemp -d)/fit"
python3 -B tools/calibration/fit.py --observations "$INPUT" --output "$FIT"
node apps/manager/server.mjs --simulation "$FIT" --calibration-observations "$INPUT"
```

- 原始文件限 8 MiB、12,000 条样本，按 `siant-observations-v1` 读取。服务用同一份字节核验 SHA-256 和 JSON，逐项比对标识、来源、实测声明、来源说明和时钟、板卡、固件、编译器、缓存五项条件。比较使用脱敏前的条件值。原文和 CSV 的顺序可以不同，按唯一 ID 比对分组、训练或留出拆分、单位、观测值、每项输入量以及空列对应的字段缺省情况。
- 错配非校准目录或缺少 `--simulation` 时提示“仅可配合 --simulation 指定校准目录或 calibration.json”。摘要不符时报告 `observations.sha256`。即使重写声明摘要，条件不符、重复编号、样本缺失、拆分错误或输入量差异也会在启动时拒绝。核验先于任务库打开。
- `GET /api/v1/simulation` 仅在原文核验通过后返回 `observations_verified=true`。页面在“输入与校验”显示“原始观测 · 已逐条核对”和已比对数量。服务不提供原文或路径，不自动寻找或监听观测文件。变更输入需要重启。原文与报告一致不能证明来源真实、测量正确或实板通过。管理台未重新拟合，也不更改预测、分组统计或 MAPE 判定。
- 在 Linux 隔离副本中使用 Python 3.10.12 重新生成 74 条正式合成样例，目录和文件两种命令行形式均通过，三个宽度 1440、390、320 像素无横向溢出。移除选项可恢复未核验提示。执行 `SIANT_WEBUI_CALIBRATION="$FIT" node --test --test-concurrency=1 --test-name-pattern='^calibration' tests/webui/{browser,calibration}.test.mjs` 通过 10 项，另有 40 项相关仿真报告测试通过。

## FW4 · 受限 Linux CubeMX 命令工程重建

默认关闭。仅在使用已安装的 Linux x86_64 离线工具和可信目录时启用。`ST_ROOT` 包含 CubeMX 6.18.1、内置 JRE、H7 1.13.1 包及核验资料。服务器还需已有的 ARM GCC、CMake、Ninja、bwrap、Xvfb 和 Python 3。`BUNDLE` 为双流 HAL 命令工程基线，或含完整资源与链接报告的单一目录。

```sh
node apps/manager/server.mjs --cubemx-report "$BUNDLE" --cubemx-root "$ST_ROOT"
```

在“外设预览”中打开“Linux CubeMX 证据”。选择 RX0 或 RX2，若当前设置不同，先点“检查原生样例”核对七项参数，再回到证据页。选中确认框并点击“重建并对比”。可关闭面板后回来查看，重开时会重新检查最近的原生配置。生成过程、此次结果、原有归档和实板核验分别显示。更换服务或确认响应丢失后先重读状态。

- `GET /api/v1/firmware/cubemx-rebuild` 返回启用状态、可重建的 DMA1 RX 流、确认票据及当前或最近的任务。`POST` 仅接受 `mode=mock`、`inventory_revision`、`service_id`、`ticket`、`rx_stream`、`expected_input_sha256`、`confirmed=true`。仅允许 RX0 或 RX2、TX1、PD9 与 PD8、PLL2_Q、3 Mbaud、20 ms 的登记配置。服务重算原生预览摘要后才接受任务。最近一次相同确认可重试，不会重复生成。
- 服务器固定调用 `tools/boards/cubemx_lab.py generate` 和 `tools/boards/cubemx_command.py`。任务只使用登记模板，不接受任意路径、命令或上传文件。CubeMX 仍在原工具的 bwrap 隔离环境中运行。同一工作树仅允许一个任务。生成与链接阶段各限 450 秒，退出管理服务时终止当前阶段。关闭网页不会终止服务端重建。
- 服务器的 `build/webui-cube-<job_id>/` 私有目录保留 `generated/` 原始工程、`command/` 命令工程、报告和阶段日志。重启服务后可通过 `--cubemx-report` 单独查看完成的 `command/`。HTTP 不提供日志、源码或二进制文件。默认保留既有输出，不自动覆盖。
- 服务复算新工程的输入模板、引脚表、命令身份、测试向量及 BIN、HEX、ELF 摘要。用七项设置、时钟、引脚、厂商源码、身份、向量、构建标识与 BIN、HEX 和已归档基线比较。另列可能受路径影响的源码树、资源报告和 ELF 摘要。重建不运行模拟启动器，不参与设备或更新队列。

2026-12-28 补查重建中止时的磁盘占用。服务退出或阶段超时时，工作进程先向本阶段进程组发送 `SIGINT`，给 Python 工具最多 1 秒清理它自己创建的临时目录。随后即使工具已退出，仍对组内残留进程发送 `SIGKILL`，再回收组长。中止仍返回 130，阶段超时返回 124，不进入后续核验。若工具忽略中断、清理超过宽限时间、工作进程被强杀或断电，可能留下临时副本。管理服务不会按目录名猜测归属，也不会删除工程、日志或审计记录。

在 Linux 执行 `python3 -I -B tests/webui/rebuild-cleanup.py -v`。三项合成回归通过，覆盖生成中断、链接工具响应中断并返回成功但写日志的子进程仍活跃、整组忽略中断。另执行 `node --test tests/webui/rebuild.test.mjs` 通过四项。单独用 `cubemx_lab.run()` 的目录复制逻辑和替身生成器、编译器测得，中止后重复副本由 327,680 字节降至 0，原工程及中间文件 327,680 字节保留。本轮未调用真实 CubeMX、编译器或设备。

常规测试只用替身文件验证绑定和拒绝路径。以下三项显式集成检查才会调用真实 Linux 离线工具，分别检查 RX2 工程重建、服务退出时的进程清理和完整网页流程。设置 `SIANT_WEBUI_M7` 为含两组 M7 记录的正式命令归档目录。请逐项运行以免互斥。

```sh
export SIANT_WEBUI_REBUILD="$ST_ROOT" SIANT_WEBUI_M7="$BUNDLE"
node --test tests/webui/rebuild-linux.mjs
node --test tests/webui/rebuild-interrupt.mjs
node --test tests/webui/rebuild-browser.mjs
```

Linux 实测两种 RX 的 BIN、HEX 与正式命令基线一致。终止管理服务时已检查 Python、bwrap、Xvfb 和 Java 后代进程均结束，内核锁已释放。浏览器截图在 `tests/webui/test-results/cubemx-build-{confirm,running,matched,digests,matched-mobile,digests-mobile}.png`。

## UI4 · 共享调试通路的可达性

`Arbiter` 每组只维护一个轮询调度器。启动时从明确声明允许安全 REPORT 的模拟端点建立计划，当前演示清单仅含 MCU 02。每次取一个可用目标，优先处理按目标去重的手动刷新，后台按下次到期时间调度。每次查询均须确认身份、发出探测并确认断开。终端独占、部署预约、维护暂停、排队以及选路或断开异常均不累计目标失败。

- `routers[].poll.targets` 按目标给出最近探测、上次有效回复、实际时间间隔、等待、暂停、累计尝试、连续失败次数及最近的失败原因。模拟默认周期 6000 ms，默认连续 3 次无有效应答才标记通信不可达。测试可在创建 `Arbiter` 时传入 `periodMs` 与 `failureLimit`。
- 失败时保留 MCU 执行状态、容量和来源时间。达到阈值才更新通信字段并告警一次。后续有效回复会恢复通信并清零连续次数。“通路不可达”只筛选仍在有效期内的明确记录。
- 离线测试通过模拟应答器注入无回复与错误校验码，另以两颗声明安全探测能力的模拟端点验证调度。这些测试开关不向 HTTP 和网页提供。

Linux 136 项网页及 7 项 CTest 通过。运行 `node --test tests/webui/report-polls.test.mjs` 和 `node --test --test-name-pattern='REPORT reachability' tests/webui/browser.test.mjs` 可重放关键情形。桌面与手机截图分别为 `tests/webui/test-results/report-offline.png` 和 `report-offline-mobile.png`。

## FW4 · RAM 自检与链接对齐

`--cubemx-report "$RAM_BUNDLE"` 支持 `kind=cubemx-ram-boot` 总报告及其 `hal-ram-rx0`、`hal-ram-rx2` 子目录。两路镜像均需有对应的命令报告摘要、M7 内核核验证据、自检掩码 3、UART 延后启用标志、操作数损坏检查和固定结果。页面展示模拟内存收发、分段、提交、重放以及 9、10 两个 F32 数值和原始位模式。单份已链接报告不会替代模拟启动证据。RAM 变体仅供读取，不能用作网页重建或部署的输入。

在命令工程详情中展开“命令运行时”可查看栈、堆、DTCM 余量及 Flash 和 DTCM 对齐占位。旧档缺少占位字段时标为旧估算。新版核对各固定池、段结束地址、栈堆区间与总量。普通命令工程的 DTCM 余量为 11936 B（已扣 12 B 对齐占位），RAM 自检工程为 11424 B（已扣 4 B）。结果为离线链接检查，不能证明实板可用空间。

`SIANT_WEBUI_RAM="$RAM_BUNDLE" SIANT_WEBUI_ALIGNMENT="$COMMAND_BUNDLE" node --test --test-name-pattern=CubeMX tests/webui/{browser,cubemx,rebuild}.test.mjs` 可核对正式归档。Linux 139 项网页测试和 7 项 CTest 通过。截图为 `tests/webui/test-results/cubemx-ram.png` 与 `cubemx-ram-mobile.png`。

## UI4 · 关键告警归档

在目标详情的“目标历史”中选择“告警归档”。设备进入故障、REPORT 连续失败达到阈值、调试通路进入隔离或更新步骤失败时，管理服务会先尝试把告警写入同一 SQLite 日志，再发布 `alert.raised`。数据库沿用服务启动位置，旧日志会补建表和索引。相同故障的连续观测、仍在隔离中的同一任务再次启动都不会重复产生告警。需要复核的任务在重启后仍需原任务的显式复核。

- `GET /api/v1/targets/{target_id}/alerts` 按接收次序倒排，最多返回 12 条。`next` 非空可用 `GET /api/v1/targets/{target_id}/alerts/{next}` 继续读取。游标为此目标已存在的正整数记录号，始终以字符串传输。并发插入新告警不会挤掉后续页的旧记录。
- 记录保留原服务、清单修订、接收时间、事件游标、故障代码和适用的任务号、步骤及通路代次。网页可跳转到原任务。终端正文、会话凭据、任意诊断文本和底层数据库错误均不写入告警。
- 存储失败时仍执行路由隔离并推送 `archived=false`，网页单列本次服务未归档数量。此计数仅保存在内存中。数据库不可读时接口返回 503。既有最近 32 条事件视图保持独立，无长期留存承诺。

Linux 143 项网页测试和 7 项 CTest 通过。运行 `node --test tests/webui/{alerts,jobs}.test.mjs` 和 `node --test --test-name-pattern='alert archive' tests/webui/browser.test.mjs` 可复现连续重启、超出 JS 安全整数的游标、写入失败、越界及跨目标访问和关联任务跳转。截图在 `tests/webui/test-results/alerts.png` 和 `alerts-mobile.png`。

## 量化模型 · 通道均衡记录

`--simulation` 读取 W8A8、W4A8 实验结果时支持 `siant-channel-pow2-v1`。在“模型推理”或“时序回放”中展开模型名称，查看校准语料、缩放指数和 F32 源映像的 SHA-256。网页只核对归档清单中的字段，以及独立参考报告和清单、运行摘要、校验摘要的绑定。精确制品登记与数值计算由离线工具负责。网页不读取语料、权重或缩放参数，不从当前量化映像的自洽性推断原模型精度。

通道均衡版的独立报告必须与清单的 `converter` 和 `channel_balance` 四个字段完全匹配。未附参考时保持未独立验证，Timing 只显示回放信息。原有 `siant-bf16-v1` 及未注明转换器的旧结果无需补字段。可分别将 `SIANT_WEBUI_CHANNEL_W8A8`、`SIANT_WEBUI_CHANNEL_W4A8` 指向含独立校验的对应仿真运行目录，再执行 `node --test tests/webui/reference.test.mjs` 和 `node --test --test-name-pattern='balanced decoder' tests/webui/browser.test.mjs`。未指定目录时使用有界夹具。

Linux 已用两份离线仿真的贪心解码结果与独立参考完成核对。W8A8 样例含 217008 个批次和 8 个已提交位置，截图见 `tests/webui/test-results/simulation-balanced.png` 与 `simulation-balanced-mobile.png`。

## UI2 · 终端缓冲和缺失记录

当终端只剩最近 64 帧，网页用实际保留的序号和当前游标计算缺口。重连补发时，服务端缓冲覆盖与页面本地淘汰都包括在内。缺失帧提示固定在日志区上方，暂停滚动也能看到。导出文件中的 `missing_ranges` 是所有缺失区间的数组，两端均包含。只有一个区间时旧字段 `missing` 也会返回该范围。切换目标或重开会话时清空当前日志和缺失提示。

`node --test tests/webui/terminal.test.mjs` 和 `node --test --test-name-pattern='terminal overflow|same terminal' tests/webui/browser.test.mjs` 覆盖断线时收到第 3–114 帧、重连仅保留第 51–114 帧，及再接收一帧后缺口更新。浏览器未自动重发，截图见 `tests/webui/test-results/terminal-gap.png` 与 `terminal-gap-mobile.png`。

## UI2 · REPORT 回执与异常

交互终端仅允许独立控制台或只读 REPORT。消息回执包含 `tx_frame_seq`、`rx_frame_seq`，超时不产生 RX 帧。命令口用 `probe_error` 区分未应答与校验失败，用 `report_issue` 记录固定错误类型。相同消息 ID 和相同内容重复提交时返回原回执，不再次发送。每次只允许当前会话、目标、代次、本次消息 ID 的一次应答更新状态。

帧长、端点或探测序号不符时不显示无关字节。通过目标与探测帧头检查的错误 CRC 帧留在当前私有日志中，明确标出失败，保留上次有效观测的值与时间。终端和轮询使用同一个模拟应答器，失败注入仅限进程内测试。终端的独占查询不计入后台轮询次数。模拟控制台的 RX 是字节回显，不能证明设备执行了命令。

可运行 `node --test tests/webui/{router,report-polls}.test.mjs` 和 `node --test --test-name-pattern='terminal REPORT|mobile command' tests/webui/browser.test.mjs`。截图在 `tests/webui/test-results/terminal-invalid.png` 与 `terminal-invalid-mobile.png`。

## UI4 · 模拟 Host 接纳

更新后的两项结论分开记录。命令自检通过需要 FW1 声明的命令功能、FW3 本目标的身份、代次、回读、启动、自检和池容量证据一致。允许恢复派发还需要 MockHost 已排空并同意接纳。调试路径确认断开、接纳结果写入日志后才退出维护。未由 Host 管理的端点注明 `UNMANAGED`。写入和未知写入使旧任务、执行状态与进度失效，历史观测仍可查看。成功接纳时模拟 Host 发布一次 IDLE，旧 GEMV 不自动恢复。服务重启只还原诊断时间和历史结果，不把写入前的执行进度作为当前状态。

- 当测试替身暂不接纳，任务停在 `awaiting_host`，本目标保持维护，其他未执行目标不自动开始，也无法对该目标重新预检写入。可从原任务“重新申请接纳”。网页不能更改 Host 许可，拒绝策略只在进程内测试设置。
- `POST /api/v1/jobs/{id}/admit` 需要 `mode=mock`、当前 `inventory_revision`、`service_id`、原任务 `revision`、`plan_digest` 和 `confirmed=true`。服务复查证据及当前诊断，不申请调试路由，不调用写入、复位或自检。通过后有剩余目标的任务显示已停止后续任务，允许重新预检未执行目标。
- 每颗 `admission` 存档关联任务、映射、固件和镜像摘要、原通路及 Host 代次、证据摘要与时间。未消费的依据自模拟自检起 60 秒有效，重启、过期、时钟倒退、映射、诊断或能力不符都不能复用。证据失效时保持维护，当前无实物诊断通道可据此重新授权。

`node --test --test-name-pattern='admission' tests/webui/{jobs,fw3,browser}.test.mjs` 可复现不同许可、证据失效、重启与并行终端不被打断。截图见 `tests/webui/test-results/host-admission.png` 和 `host-admission-mobile.png`。

## W4A8 逐行拟合

`--simulation` 支持单独的 `siant-row-fit-v1`，仅限 W4A8 与 `row-symmetric-rne-fitted-w4-v1`。`row_fit` 必须记录版本 1、语料、步长和 F32 源映像三种摘要，不能同时声明通道均衡。已附独立参考时需匹配清单字段和三个紧凑文件摘要。网页不会读取权重或原始文本。可设置 `SIANT_WEBUI_ROW_W4A8` 指向对应独立校验目录并运行 `node --test --test-name-pattern='W4 row|row-fitted decoder' tests/webui/{reference,browser}.test.mjs`。截图为 `tests/webui/test-results/simulation-row-fit.png` 和 `simulation-row-fit-mobile.png`。

## Linux CubeMX · OSPI 资源与模型归档

`node apps/manager/server.mjs --cubemx-report <ospi-v2目录>` 在启动时只读 `resource-boot.json` 和固定的 `ospi-rx0`、`ospi-rx2` 两份 `ospi-resources.json`，也可只载入其一的资源目录。配置页的 CubeMX 页签列出八线、时钟、片选共 10 个封装引脚，以及无 DQS、D1HCLK 四分频、MDMA 通道 0 请求 22、两个中断关闭和原有命令串口分配。65 MHz 是配置时钟，接口协议、板级走线、器件及带宽均未验证。

- 资源工程核对生成和链接记录、SysTick 源码检查与清洁重建的 BIN/HEX 一致性。该工程不含命令运行时，不参与网页重建。
- 独立 M7 模拟绑定使用临时测试镜像，核对资源报告原始字节摘要、厂商树与生成 .ioc、模型编号、双精度指令、复跑一致性、六项拒绝检查、RAM 自检、对齐后的 DTCM 余量和临时 BIN。模型只访问合成 MMIO。旧 `ospi-v1` 缺少资源报告直接绑定、独立指令与复跑记录，界面保留明确提示。
- 可设置 `SIANT_WEBUI_OSPI`、`SIANT_WEBUI_OSPI_LEGACY` 指向对应正式归档，再运行 `node --test --test-name-pattern='OSPI' tests/webui/{ospi,browser}.test.mjs`。不设置时使用离线夹具。截图在 `tests/webui/test-results/cubemx-ospi*.png`。

## UI4 · 选路超时和恢复边界

单共享组模拟器在服务启动时保留端点、板与槽位、身份、路由标识、板型、串口用途和内部选择值。申请前后及读写、订阅、续租、释放、服务端持有检查都重新核对，映射和能力改变即隔离。映射异常的审计保留原预期 UID 和映射版本，并单列实读 UID。内部选择值不进事件、审计或浏览器。

模拟选路超时会留下可能迟到的切换。此时通路可能尚未选中、仍为忙碌。恢复必须有能力确认、限时内完整重同步回执和独立空闲回读，并且无待处理请求。拒绝未知、过期、未来时间和互相矛盾的证据。仅进程内测试能注入迟到的选路操作，网页不提供故障注入。实际适配器的重同步机制仍待设备协议确认。

可运行 `node --test tests/webui/{router,route-audit,report-polls,jobs}.test.mjs` 检查晚到切换、虚假空闲、映射与能力变化、更新独占和重启隔离。

## Linux H723 套件总览

`node apps/manager/server.mjs --cubemx-report <套件根目录>` 支持 `siant-h723-linux-lab` 的根目录或其 `acceptance.json`。固定读取 `boards`、`commands`、`ram`、`ospi` 各自 RX0 和 RX2 的紧凑报告，沿用各自的限制。单独载入命令、RAM 和 OSPI 子目录的用法不变。确认启动参数后服务不再接受 HTTP 路径。

- 服务复算 8 份工程报告和 3 份启动记录的原始字节 SHA-256，检查资源文件、厂商树、.ioc 与模拟器包摘要关联，逐项比较 ELF、BIN 和 HEX 记录。核对清单中各区域、对齐和栈堆边界。源码、MAP 和镜像本体不由网页重读。摘要关联只能说明归档内部一致。
- `GET /api/v1/firmware/cubemx-report` 返回 `acceptance_sha256`、`boot_sha256`、`groups`。四组各两项，切换组时保留 RX 通道。HAL 基础板只有生成与链接证据。OSPI 工程的 Flash 与临时 M7 绑定镜像的 Flash、DTCM 分开显示。仅命令工程可在另行配置 `--cubemx-root` 时申请受限重建，默认只读。
- 可用 `SIANT_WEBUI_SUITE=<套件根目录> node --test --test-name-pattern='H723 suite' tests/webui/{cube-suite,browser}.test.mjs` 核对。浏览器测试使用进程内替身检查重建入口归属，不执行生成。截图见 `tests/webui/test-results/cubemx-suite.png` 和 `cubemx-suite-mobile.png`。

### 可选的时钟复核

Linux 管理服务可在启动时同时指定已生成的套件目录和 `board_suite.py --clocks` 保存的 JSON。未提供时钟报告时，套件和单工程入口保持原样。

```sh
node apps/manager/server.mjs --cubemx-report "$SUITE" --cubemx-clocks "$CLOCKS"
```

在“外设配置预览 → Linux CubeMX 证据”选择工程与 DMA1 RX0 / RX2。`GET /api/v1/firmware/cubemx-report` 仅在载入时钟报告后增加 `clocks`。服务启动时只读本地文件并固定摘要，HTTP 不接收文件名。时钟文件须为单链接常规 JSON，最多 64 KiB。文件缺失、声明冲突、格式不符或摘要错配会阻止启动。此参数不启动 CubeMX、模拟器、编译器或探针。

- 以 `acceptance.json` 原始字节的 SHA-256 和模拟器包摘要绑定套件。8 份工程 BIN 对应清单中的固定工程，另外 2 份临时 BIN 对应 OSPI 绑定报告且 `project=null`。临时镜像的结果单列，不能移给基础资源工程。管理台核对归档记录，不重新读取 BIN 或重放镜像。
- 支持 STM32H723ZE 实验配置和当前独立 ST 读回程序。按 `tests/firmware/test_clock.py` 的三份 ST 源码及读回程序标识、时钟夹具版本、启动模型摘要、24 个模拟寄存器和 9 项读回值核对。更换读回程序或时钟夹具需要重新审查其约定。应用镜像的摘要从实际套件获取。
- 以 HSE 25 MHz 为假设。SYSCLK 520 MHz、HCLK 260 MHz、USART3 120 MHz 和 OSPI 65 MHz 均为标称值。复位启动时 Flash 等待周期在切换后由 7 降至 3。异常继承 `FLASH_ACR=0x07` 时，原始 HAL 基础板和 OSPI 资源镜像未修正 `WRHIGHFREQ`，命令、RAM 与临时绑定镜像在切换前完成修正。只验证模拟条件，不推断其他引导环境、物理带宽或实板表现。

可用以下命令核对。第二套 `SIANT_WEBUI_SUITE_ALT` 与 `SIANT_WEBUI_CLOCKS_ALT` 仅在跨套件比对时提供。省略全部变量会用合成标识和 `tests/webui/h723-clock-snapshot.json` 中的公共读回样本。桌面与手机截图在 `tests/webui/test-results/cubemx-clocks*.png`。

```sh
SIANT_WEBUI_SUITE="$SUITE" SIANT_WEBUI_CLOCKS="$CLOCKS" \
  node --test --test-name-pattern='H723 clocks|H723 suite' tests/webui/{cube-clocks,cube-suite,browser}.test.mjs
```

## P3 至 P6 · 主因统计与 Host 派发

载入带 `primary_ns` 的既有实验目录时，“节点耗时主因”按全体或单节点展示九类互斥时长。检查每个节点之和等于虚拟时长，全体各项等于对应节点之和。CPU、DMA 原始占用可重叠，单列展示。有效与执行乘加、最长窗口、AXI 和 DTCM 有效字节、高水位按报告给出。没有对应字段的历史报告仍按原样读取。

`host_dispatches` 统计已开始的派发，允许计入仿真终点被中断的最后一次。区分共享 Host 的忙时、累计排队和请求帧数。时间线在提供真实区间时加入 Host 全局轨道，并核对其始终属于第 0 次尝试，累计忙时和次数与摘要一致。模型首个位置中止且无有效数值输出时不宣称已经完成计算。

可选 `SIANT_WEBUI_METRICS` 指向含 `p3-w8a8`、`tiny-dense`、`paired` 的目录，`SIANT_WEBUI_HOST` 指向含 `p3`、`p3-stop`、`tiny`、`paired`、`decoder-stop` 的目录。运行 `node --test --test-name-pattern='primary|Host dispatch' tests/webui/{metrics,browser}.test.mjs`。截图见 `tests/webui/test-results/simulation-causes.png` 和 `simulation-causes-mobile.png`。

## Qwen3.5-0.8B · 有界文本实验

7fe1345 的双精度贪心小档请参阅 [单目录参考档与逐位置复核](webui-qwen.md)。`--simulation` 直接指向 `qwen-greedy-512/w8a8` 或 `qwen-greedy-512/w4a8`，不能把它们的父目录当成四路对照目录。

可选 `node apps/manager/server.mjs --simulation <Qwen 对照目录>`。对照目录必须有 `w8a8-tile`、`w8a8-group`、`w4a8-tile`、`w4a8-group` 四个固定子目录。也可显式指定其中一个子目录或它的 `result.json`。标准计时仿真继续使用已有目录入口。访问 `/#/simulation` 查看只读结果。

- `GET /api/v1/simulation` 返回 `kind=qwen` 和 `entries`。单目录读取固定的 `manifest.json`、`result.json`、`layout.json`，限制分别为 64、128、256 KiB。贪心单目录如有 `reference.json`，还会核对其字段和摘要绑定，文件上限 1 MiB。服务不读取权重、二进制 logits、操作日志或报告内指定的文件名。
- 只有显式指定对照目录时，才读取根目录同名的四个可选 `.ref.log` JSON，每份上限 32 KiB。检查独立 CPU 记录的 F32 库摘要一致性、精度、元素数、位置数、生成 ID、Top-1、差异计数及 logits 摘要。显示的是独立参考工具的结论。网页不会重新计算 logits，也不把生成记录自身的 `numeric_checked=false` 改成已验证。单目录不向上级查找日志。
- 对照页比较同一精度下的投影分块与分组，按请求帧数绘图。无仿真计时、吞吐和加速比结论。核对每帧 52 B、分指令计数、读写流量、容量和对齐区间。六类本地扩展的读写单计，不能通过 ISA v0.1 直接载入和重放。
- 单目录另可读取前缀实验。逐层按 24 层及输出头关联输入摘要、校验和投影次数。回滚尝试仅计入实际发生的流量和尝试次数，已提交位置按报告展示，不将部分重算外推为一轮完整计算。

可设置 `SIANT_WEBUI_QWEN_GREEDY` 指向 7fe1345 的 `qwen-greedy-512`，`SIANT_WEBUI_QWEN` 指向四组对照目录，`SIANT_WEBUI_QWEN_RETRY` 指向带回滚的单次前缀目录。执行 `node --test --test-name-pattern=Qwen tests/webui/{qwen,browser}.test.mjs`。截图为 `tests/webui/test-results/simulation-qwen*.png`。

## 服务时间异常

按 `received_at_ms ≤ 当前服务时刻 < received_at_ms + ttl_ms` 判断观测新鲜度。未来时刻的诊断不参与模拟跳过或写入，控制台通信时间异常时停止发送。服务时钟回到本次授予或续租之前的交互会话按到期处理。预检有效期从 `issued_ms` 起算，提交时钟早于预检发放时间则拒绝。已经受理的重复请求仍返回原作业。排空过程中发生倒退时，任务以 `CLOCK_CHANGED` 记录失败，保持目标维护且不切路。

可用 `node --test --test-name-pattern='backwards clock|age comes' tests/webui/{state,router,jobs}.test.mjs` 复核。

## 生成核查 · 五路短程、宿主 C 长程与 M7 注意力

Linux 管理台的[生成核查](http://127.0.0.1:8787/#/feedback)读取 [0aaad35 版实验记录](acceptance.md#实时选词和四节点-hal-初始化)。启动时用 `--feedback` 指定该版的 `runs` 根目录，或正式包解压后的 `evidence/runs`。两者都可与 `--simulation`、`--cubemx-report` 和 `--cubemx-clocks` 同时使用。缺少 `--feedback` 时显示启动提示，其他页面照常使用。

```sh
node apps/manager/server.mjs --port 8787 --feedback "$PWD/runs"
```

选择模型后，流水与配对调度始终并列。可以用数字框、滑块、方向键或位置按钮切换。长程默认到位置 511，支持从位置 0–6 跳到同一位置的 M7 短程，也可从 9 个抽查点直接核对对应的注意力记录。手机点击当前位置的批次栏可跳到全程对照。核查依据中可查每个节点的工作量、路径、报告与读回摘要。

| 验证范围 | 管理台实际核对与边界 |
|---|---|
| M7 短程 | Tiny 和 SmolLM2 各 60 路。每个模型与调度各有直连、原生串口 RX0 和 RX2、HAL RX0 和 RX2。按一次调度列工作量。SmolLM2 完整解码器仅覆盖前 7 个位置。 |
| 四节点宿主 C 长程 | 6 套映像、2 种调度，共 6,144 个位置。各自对照 `full512.json` 的分数、输入、输出及逐步读回摘要。5 个提示输入，位置 4 选出首词元，508 个输出中前 507 个回送。Timing 仅回放。 |
| M7 注意力 | 24 条 HAL 记录，只执行注意力子任务。抽查位置为 0、6、127、128、255、256、383、384、511。在内存中复原交付包的共享输出，核对原始报告 SHA-256，重新计算各位置与各层的输出摘要。可查看分块、单路计数和第 0–29 层摘要。 |

管理服务只按登记的目录、报告名和体积上限读取本地普通文件。三个总表为 `ca7983f/hal-feedback/routes.json`、`dc076eb/long/summary.json`、`3c78dcc/attention/summary.json`，所需子报告也包含 `b5ea543/feedback` 的原生记录。加载前核对锁定摘要与引用，拒绝链接、缺失、改动及混用两种打包格式。若另有 `89faa13/trace.json`，按独立摘要核对原生 Transformers 固定前缀 F32 记录，在基础 F32 的“查看归档和读回摘要”下单列 20 / 1,029,504 项超差。未重算模型权重或原始数值向量。

`GET /api/v1/feedback` 返回模型索引、覆盖量及来源。无归档时仅返回 `available=false`。`GET /api/v1/feedback/{key}` 只按索引中的逻辑名称取单组内存快照。索引与单组响应均声明 `archive=0aaad35`、`hardware_verified=false`、`deployable=false`、`timed=false`。响应版本不符、标志缺漏或样本数不全时，浏览器清除旧的匹配结论。网页不接收主机路径，不传出完整张量，不执行生成、选路或写入。界面重读只更新服务快照，切换档案需重启服务。所有路径均为软件功能验证，工作批次数的变化不能外推至实板速度。

在有上述资产的项目根目录运行以下两组测试。前者使用服务器原件，后者使用解包后的模板和共享读回。

```sh
export SIANT_WEBUI_FEEDBACK="$PWD/runs"
node --test --test-concurrency=1 tests/webui/feedback*.test.mjs
SIANT_WEBUI_FEEDBACK="$PWD/runs/0aaad35/deliverables/SiANT-Linux-0aaad35/evidence/runs" \
  node --test --test-concurrency=1 tests/webui/feedback*.test.mjs
```

未指定测试资产时运行缺省、错误输入和独立的合成分段测试。真实归档测试还核对全部模型、两种调度及篡改反例，并由 Chromium 检查 1440、820、390、320 像素布局、切换和键盘操作。截图写入 `tests/webui/test-results/feedback-*.png`。

### M7 HAL 整程与独立段

同一个 `--feedback` 根目录可另含 `d9387a0/review.json`。缺少该文件时原索引、模型快照及核查页保持原样。文件存在时，服务要求它与 `apps/manager/hal-review.mjs` 中的 `reviewSha256` 匹配，且逐项通过核对。此值为 `null` 时尚无批准的正式汇总，任何候选文件都会被拒绝。审核完成后仅由维护者在源码锁定正式文件的 SHA-256。服务没有运行时换摘要或上传入口。

审核索引上限 8 MiB、3,072 条记录、每个模型 512 条。服务复核固定版本、Full 摘要、模型、HAL ELF、逐位置摘要和同调度宿主 C 的批次合计。每条独立段含 1 到 16 个位置和恢复元数据摘要。工作批次与 MCU 生成帧均不含启动与恢复，恢复帧另列。页面显示的是索引中已审核的记录及相关摘要，未在浏览器运行 M7 或重算模型张量。

- 只有一次 `continuous` 运行覆盖 0 到 511，才显示整程连跑。起点为 0 的独立段也单列。同一路线各段按位置去重，即使去重后覆盖全部位置，也不据此认定连跑。
- 在核查页选择长程模型和位置，可分别查看流水、配对调度在 RX0、RX2 的覆盖范围，展开记录可查看摘要及跳转到首尾位置。127/128、255/256、383/384、510/511 分别标出同段、分段或缺项，末位无下一次输入。原有九位置注意力抽查仍单列，不能当作完整解码记录。
- 展开“记录范围与摘要”时，默认筛出含当前位置的所有记录，优先显示最短的一条。手选记录在筛选范围内继续保留。取消筛选可查看本路全部记录，选中范围不含当前位置时有提示。边界显示“同段及分段”时，既有单次覆盖两步的段，也有分属相邻两段的证据。按回车跳转后可直接用方向键切换位置。
- 同页“重读归档”会保留可用的模型、模式、位置和层号，重新核验全部响应并清除旧结论。切换到缺少补充证据的归档后不沿用旧范围。浏览器重新打开页面仍从默认模型开始。
- 记录详情中的 `mmio` 只说明 Linux 上四节点 M7 软件模型访问外设的方式。`hooks` 使用常规访问钩子，`pages` 使用外设页模拟，`audit` 在钩子方式下额外记录外设访问轨迹。该字段不表示实板测量或 Timing 带宽。同一模型、调度、RX 和运行类型内的记录须使用同一方式。旧档案整组缺少该字段时显示“未记录”，不根据同一 ELF 的其他运行推断访问方式。未知值、同组混用或仅部分记录缺失会被拒绝。`/segments` 按原值返回已登记的方式，并将它纳入每个模型的响应摘要。
- 额外索引为 `hal_review`。`GET /api/v1/feedback/{key}/segments` 仅适用于长程模型，带原档案及新增档案标识、Full 与审核摘要，以及 `hardware_verified=false`、`deployable=false`、`timed=false`。浏览器核对响应摘要、模型及范围，丢弃换模或断线前的迟到响应。全部结果仅限 M7 软件模型的功能核查。

单独执行 `node --test --test-concurrency=1 tests/webui/feedback-hal.test.mjs` 可用合成数据检查边界、摘要、重叠去重和迟到响应。另有 217 条内存样例覆盖六个映像、四条通路、同一位置的多份证据、窄屏键盘操作和换用记录较少的归档。测试不在归档中写入文件，`feedback-synthetic-hal-*.png` 仅供检查布局与交互。

### 临时测试工程的启动与内存

`--feedback` 已指定基础归档时，可在同一目录放置可选的 `5fe02d5/`。有完整记录时，从“生成核查”页打开“启动与内存”。用 Tab 移动焦点，方向键选择 Tiny 或 SmolLM2、RX0 或 RX2，再选择“启动记录”“内存边界”或“核查依据”。Esc 关闭并回到原入口。该视图独立于主页面的 512 步模型选择，无需 `--cubemx-report`。

- 发布时在 `apps/manager/boot-review.mjs` 的 `bootSha256` 分别登记 `edges.json` 和 `tiny/`、`smol0/`、`smol2/` 各自的 `summary.json` 原始 SHA-256。三个子目录还各需同次执行的 `evidence.json` 和 `checkpoints.bin`。四个登记键分别为 `edges`、`tiny`、`smol0`、`smol2`。缺少整个目录时旧版照常可用。目录存在但未登记、缺件、越界或摘要不符时，服务拒绝启动。
- 启动时核对十个文件、两套临时 ELF 的记录、12 个段、启动符号、四个实例的执行与栈写入记录，并与原短程配对调度按位置核对回读。Tiny 共 8,960 B，SmolLM2 各 588,288 B。浏览器按需请求 `GET /api/v1/feedback/boot` 并核对索引中的摘要，只接收归纳后的数据。没有执行 ELF、调用生成器、接管 Host、访问实板或授予部署权限。
- 复验从向量表进入 Reset_Handler，在生成的 main 副本中加入对 `fixture_start()` 的调用。四个 Cortex-M7 软件实例使用合成外设和测试名册，宿主 C 提供控制端与 DDR。Tiny Dense 处理 5 步，生成 3 个词元。SmolLM2 只处理第一个提示输入 504，首选 3427 仅供核对，未执行生成。
- 实际执行的未填充测试映像载荷 42,312 B，含向量空洞的跨度 42,620 B。Flash 尾部 481,668 B，模型返回位占 4 B，可试填 481,664 B。七个分区分别试填，链接拒绝量指超过对应物理容量 1 B 的增量。STACK 为整段预留，最深观测写入不保证最坏栈深，中断由模型派发且未模拟异常压栈。未测物理带宽，也没有实板核验。
- 对有登记且齐全的发布副本运行 `SIANT_WEBUI_FEEDBACK="$PWD/runs" node --test --test-concurrency=1 tests/webui/boot-review.test.mjs tests/webui/feedback*.test.mjs`。实档用例检查原件、重绑后互相矛盾的副本、移动端、键盘、断线和迟到响应。测试只改临时副本。

### 基础 F32 的原生框架对照

`--feedback` 可另读 `d5-native-512/comparison.json`。仅 `canonical-f32` 的长程页展示它。管理服务核对 `apps/manager/native-f32.mjs` 中的 `nativeSha256` 和 2 MiB 上限。未登记时值为 `null`，有文件则拒绝加载。缺少该目录或文件时旧归档可继续使用。

宿主 C 对有序 F32 参考逐位一致。原生 Transformers 4.52.4 与有序参考的逐值验收另列。单线程 CPU、F32、eager 注意力下，绝对误差超过 `0.0001 + 0.001 × |有序值|` 才计超差。位模式不同可能仍在门槛以内。选词一致也不能证明逐值通过。

| 单线程调用 | 全程超差 / 检查项 | 超差位置数 | logits 超差 | 生成选词一致 |
|---|---:|---:|---:|---:|
| 整段输入 512 个已记录 ID | 255 / 75,300,864 | 50 | 16 | 508 / 508 |
| 缓存生成，先读 5 个再逐次回送 507 次 | 250 / 75,104,256 | 51 | 2 | 508 / 508 |

- 位置从 0 开始。缓存生成在 0–3 只核对每步 97,920 个层内数值，没有 logits 和原生首选。位置 4 才给出首次选词。整段输入在 0–3 另有 196,608 个 logits，其中 14 项超差。限于两路都有的 75,104,256 项，整段超差 241 项，缓存超差 250 项，重合 174 项。
- 移动端从位置控件下方跳到原生核查。选择“查看最大超差倍数”可定位至位置 37，查看两种调用各自的误差坐标与数值。该倍数以所在值的门槛为分母，与最大绝对误差区分。另有 7 个固定输入的对照，双线程为 20 / 1,029,504（原 `89faa13` 口径），单线程为 23 / 1,029,504。
- 服务核对映像、Full 验证文件与参考摘要、两份宿主 C 报告、固件读回、输入与选词序列、有序前两名及分数、调用形状、分块计数与误差坐标。`native_long` 索引绑定 `GET /api/v1/feedback/canonical-f32/native` 的响应摘要，只返回计数、首选和超差位置的代表值。页面未重读完整向量或权重，未执行固件或实板测量。
- `node --test tests/webui/feedback-native.test.mjs` 使用内存合成数据测试矛盾记录、位置边界、迟到与缺档。另将 `SIANT_WEBUI_FEEDBACK` 设为具备正式归档的根目录时，测试额外检查两路计数、首选、位置 0–4、37、50、分块边界和 511，并生成 `tests/webui/test-results/native-512-*.png`。

#### 可选双精度诊断

在原生 F32 区展开“双精度诊断”，用原有位置控件查看本步或按“查看最小首选余量”定位。这里固定原有 512 步贪心输入，以 PyTorch 双精度计算为参考，另用 NumPy 双精度交叉复核。使用 `0.0001 + 0.001 × |双精度值|` 作为超差门槛。仅解释已记录的 CPU 结果，保留原生框架对有序 F32 的逐值未通过判定。

| F32 来源 | 对双精度超差 / 检查项 | 最小首选余量 | 位置 |
|---|---:|---:|---:|
| 有序 | 242 / 75,300,864 | 0.051658 | 10 |
| 原生整段 | 8 / 75,300,864 | 0.051679 | 10 |
| 原生缓存 | 1 / 75,104,256 | 0.051691 | 10 |

首选余量等于双精度前两名分差减去该步最大 logits 绝对误差的两倍。它为正时，首选在该误差范围内保持不变。位置 0–3 尚未选词，缓存分支只检查层内值。位置 4–511 共 508 次选词，三路余量均为正。前两名顺序还需要考虑第二、三名分差，网页仅展示首选余量。

`--feedback` 另读同根下的 `d5-double-512/double.json`，限 1 MiB。没有该文件时沿用原生报告。若有文件，要求同时具备已核验的原生 F32 归档，并在 `apps/manager/double-diagnostic.mjs` 中独立登记 `doubleSha256`。服务核对来源、固件、权重、输入配置、诊断口径和超差坐标与计数，用原生及有序前两名分数逐行复核 1,524 组余量。核对依据是归档中的误差上界，未重新计算全部数值。沿用原生接口及响应摘要，逐位置余量显示六位小数，总响应小于 64 KiB。登记两份报告后，前述原生测试还核对位置 3、37 和最小余量，生成 `native-double-{1440,390,320}.png`。

### 流式 Timing 逐位置对照

`--feedback` 可独立读取 `f5277be/comparison.json`。只对基础 F32、W8A8、W4A8 的长程页显示时序。流式归一化的模拟器按已记录的输入 ID 回放，不重新计算选词或模型数值。64、52 MB/s 为有效载荷假设，全部时长来自合成参数。页面的首词与稳态指标不混用常驻归一化结果，也不能用来推断实板速度。

- 拖动位置滑块或用方向键逐步比较流水、配对两种调度。四行依次是 64 MB/s 的流水与配对、52 MB/s 的流水与配对。表中每步和首词耗时以秒显示，稳态单位为词元/秒。
- 首词耗时是位置 0 到 4 的时长总和。稳态速度为 507 除以位置 5 到 511 的总秒数。展开“纳秒读数与来源”可核对当前步骤、首词、其余间隔的原始纳秒合计及摘要。请求与应答摘要只计 512 个位置的工作帧，不含启动帧。
- 读取器限定 1 MiB，要求 `apps/manager/stream-timing.mjs` 内的 `comparisonSha256` 与正式文件原始字节一致。值为 `null` 时拒绝候选文件。读取器要求严格的 12 种组合，逐位置核对输入 ID 序列和宿主 C 批次数。同一调度仅改变有效载荷时，两份记录须使用相同的逻辑帧与交叉核查报告。
- 索引字段 `stream_timing` 和 `GET /api/v1/feedback/{key}/timing` 绑定版本、Full 摘要、时序汇总和每个模型的响应摘要。没有时序档案时保留旧版响应。时序与 HAL 各自读取，互不依赖。重读或切换模型后清除旧判断，某一份响应不匹配时仅该部分撤下数据并显示未核验。

`node --test --test-concurrency=1 tests/webui/feedback-timing.test.mjs` 使用内存合成样例覆盖乱序、重复与缺项、数值边界、跨速率一致性、位置选择、窄屏、迟到和断线。`feedback-synthetic-timing-*.png` 仅用于界面检查。

### 接板前的单因素时序对照

选择基础 W4A8 的长程生成，展开 Timing 区内的“接板优先测什么”。仅使用四节点、配对调度、流式归一化、52 MB/s 假设的原始记录。切换上方的位置或查看另一行耗时，不会改变这组实验。先读首词耗时与稳态吞吐，再按 Tab 进入选择框，用方向键比较五个服务项。稳态延迟按每步平均值计算，四段分别覆盖 5–127、128–255、256–383、384–511，第 0–4 步仅计入首词。

每次只增加一项单位服务时间 25%。命令口串行时间、数据口有效载荷和共享 DDR 的传输速率相应下降 20%，例如 52 MB/s 变为 41.6 MB/s。I8 GEMV 只调整每次乘加的周期数。DMA 只调整每次提交的固定开销。排序提示首次接板时优先记录的项目，不能直接推算实板速度、参数误差或多项同时改变的结果。

- 共享工作量包含 MCU 与交换控制的逻辑请求和应答，排除 16 个初始化批次。MCU 命令帧数另列，和右边宿主 C 的应答帧相差 8 个启动帧。每组使用相同输入与工作量，实际排队次序、换向数可能随服务改变。
- 在 `--feedback` 目录下可选放置 `0fbcf98` 的十份原始文件。`apps/manager/board-sensitivity.mjs` 中 `sensitivitySha256` 仅登记 `summary.json` 原始字节的固定 SHA-256，未登记时拒绝候选。`experiment.json` 绑定单因素设置、旧流式时序汇总、`reference.json`、`firmware.json` 与既有宿主 C。还要求 `baseline.json`、`command.json`、`payload.json`、`ddr.json`、`gemv.json`、`setup.json` 均与汇总一致。
- 服务核对每步、每 16 个位置及整程的帧摘要，复查字节数、传输与计算成本、首词、稳态、分段和延迟排序。只读核查未重放原始帧，未执行硬件测试。`stream_timing.sensitivity` 标记可用性，只有 `GET /api/v1/feedback/canonical-w4a8/timing` 附带 `sensitivity` 汇总，并按原模型响应整体校验。缺少整个单因素归档时仍可查看原 Timing，也可仅加载生成记录。存在部分文件、损坏或缺少对应 Timing 时拒绝加载。
- `node --test tests/webui/feedback-timing.test.mjs` 包含临时合成样例、重新计算摘要后的语义冲突、键盘切换和 320 像素布局。`feedback-synthetic-sensitivity-*.png` 只记录合成界面。指定 `SIANT_WEBUI_FEEDBACK` 时，`tests/webui/feedback.test.mjs` 还会检查已登记归档的响应和文件损坏。

## 模拟故障注入与复现

以下故障仅在测试进程或独立浏览器上下文注入。没有新增 HTTP、WebSocket、启动参数或页面注入入口。测试使用临时回环端口、模拟调试适配器、独立内存或临时任务库。无需运行 CubeMX、连接设备或执行板级写入。原预检页中可选的第二颗 UID 不符、写入超时、自检失败三种模拟场景仍然可用。

在 Linux 仓库根目录按本文开头安装离线依赖后，可一次运行以下用例。命令只运行指定名称的测试，不依赖归档报告。模拟器时钟仅在测试进程中改变。

```sh
node --test --test-concurrency=1 \
  --test-name-pattern='job selection|first failing route readback|mobile shows UID|offline terminal|rejoining the same|Host command link|live Host ownership|selector deadline' \
  tests/webui/{browser,jobs,router,route-audit}.test.mjs
```

### 三个独立客户端共享一条模拟通路

在 Linux 仓库根目录运行 `node --test --test-concurrency=1 tests/webui/multi-client.test.mjs`。测试用同一个 Chromium 的三个独立浏览器上下文，分别维护会话、网络状态和 WebSocket。服务只监听临时回环端口，使用临时 SQLite。测试固定模拟时钟，按阶段推进 MockRouter 和实际的 FW3 离线执行器，不用于评价硬件时序。

1. 客户端 A 释放 MCU 00 后，B 接通 MCU 01。拒绝旧代次的尾帧、发送和释放请求。C 预览与导出 FW4 的 RX Stream 7，A 仍读到默认 Stream 0。配置预览不创建更新作业，也不切换路由。
2. B 短时掉线。C 提交四颗 MCU，服务保存后测试主动丢弃首次响应。C 重试以及 A、B 复用同一请求都返回同一作业，改动计划摘要则拒绝。B 在原会话仅补回缺少的一帧，没有重复发送。三个客户端的消息逐条核对，公共事件不含终端正文和令牌。
3. B 释放后 C 掉线。前两颗各模拟写入一次，第二颗自检失败并保持维护，后两颗未执行。核对各阶段的目标与占用、公共游标、作业步骤和单板报告里的复制失败证据。C 错过的事件超出缓存时，检查缺口起止与补取快照。
4. 另起一批，在模拟写入后、校验前关闭服务。用原数据库和端口重新创建服务，三个客户端重新读取清单。上次操作结果未知，保留原记录、隔离通路并阻止自动重试或跳到下一颗。前一批的失败告警仍只有一条。

界面记录为 `tests/webui/test-results/clients-self-test-failure.png` 和 `clients-after-restart.png`。这些步骤只覆盖模拟任务和软件服务重启，未验证实板、烧录器或掉电恢复。

### 器件容量与应用分区

模拟身份回读 `flash_bytes` 要与 `artifact.flash.device_bytes` 的器件总容量一致。镜像大小、受影响扇区仍受 `artifact.flash.bytes` 的应用分区和保留扇区限制。固定样例两者同为 524,288 B。测试另用 262,144 B 的应用分区并保留扇区 2、3，确保合法身份可完成模拟流程，容量报告错误会在进入模拟写入前被拒绝。

`node --test --test-name-pattern='reserved sectors shrink|physical capacity' tests/webui/jobs.test.mjs` 同时检查总量缺失、总量小于应用分区、镜像超界和选中保留扇区。测试不改变登记样例或支持的设备类型。

模拟执行器的 `siant-mock-text-v1` 制品只占从 `0x08000000` 开始的一段连续字节。管理台按 H723 示例的四个 128 KiB 扇区独立计算擦除范围。长度 131,072 B 只需扇区 0，增加 1 B 后须覆盖扇区 0 和 1。应用分区按扇区对齐，保留扇区不能与之重叠。制品、预检及写入回执的扇区列表须按序完全一致，模拟身份限唯一匹配的 `DEMO-PROBE` 和登记的目标 UID。

重启后，已排队任务先重新核对预检结果再占用路线。恢复历史诊断时仅使用本地保存的回执，不执行外部工具。完成记录若与制品、预检、身份或写入回执矛盾，保留原始审计，撤下当前版本结论并保持维护。较新的合格记录仍可生效。身份异常或写入结果未知时，复核必须重新核对预检与身份，不能重放写入。

`node --test --test-concurrency=1 tests/webui/{jobs,fw3}.test.mjs` 检查上述边界和重启顺序，同时用固定的离线固件工具复核模拟回执。这套连续文本制品的判定不用于任意 ELF 或真实设备。

### 任务切换与请求乱序

任务选择改变时，管理台立即撤下原任务的停止、复核、接纳、重试和导出入口。收到对应任务号、模拟模式与清单版本相符的详情后才显示新任务。切回其他任务会使未返回的请求失效。读取错误时可点“任务记录”重新读取当前选择。断线清除勾选的复核与接纳确认，重连后重新核对当前任务。

`node --test --test-name-pattern='job selection' tests/webui/browser.test.mjs` 在 Chromium 中延缓第二个任务的应答、切回首个任务、注入错误任务号，再在手机宽度重新读取。唯一一条停止请求须指向明确选中的第二个任务。

### 预检和提交期间关窗或重连

为 MCU 00 生成预检，在结果返回前按 Esc 关闭面板，改选 MCU 01 再打开。旧应答不能覆盖 MCU 01 的选择或激活确认按钮。提交已被服务受理后即使关窗，也可从任务记录找到它。迟到的回执不会把新面板切回原任务或重试。模拟目标、场景、原任务、功能集和制品须与当前预检一致。服务断开或更换时撤下预检和确认，重连后只保留选择并重读板型，不自动提交。

在 Linux 上运行 `node --test --test-concurrency=1 --test-name-pattern='^(Escape |a )' tests/webui/preview-race.test.mjs`。Chromium 只延迟回环管理服务的应答，使用内存任务库并停用自动执行。把同一测试文件放入 `4a00d5b` 的独立源码副本，四项分别在旧目标预检、重试回执、重启后旧确认、错误预检响应处失败。修正后 4/4 通过。另用 `--test-name-pattern='^job selection|^desktop previews|^mobile shows UID|^Host admission|^three independent clients|^process death after'` 运行 `tests/webui/{browser,lifecycle,multi-client}.test.mjs`，6/6 通过。未调整用例时限，未访问真实设备。

### 刷新回执与当前节点

2026-12-28 用 Chromium 在回环服务延迟 MCU 02 的 REPORT 应答，再切到 MCU 03。旧版会在“数据过期”和“未声明安全探测能力”旁显示“已收到模拟 REPORT”。底层 MCU 03 的状态和时间未变。现在提示注明发起节点，切换时撤下刷新提示。切回同一目标仍须等原请求结束，旧提示不会重新出现。其他目标可独立请求刷新。断开连接后撤销本页等待状态，旧回执不能解锁新请求。服务端选路、同目标轮询合并和组内互斥均未改变。

在 Linux 运行 `node --test --test-concurrency=1 --test-name-pattern='^refresh ' tests/webui/preview-race.test.mjs`。测试使用内存任务库、1440 和 390 像素视口。用相同测试脚本替换 `cf0d444` 的隔离源码副本中的测试文件，四项分别在跨节点成功提示、切回后的迟到错误、同服务重连及更换服务后的旧请求占用处失败。修正后 4/4 通过，也核对了应答目标不符、Host 刷新和实际轮询次数。执行 `node --test --test-concurrency=1 tests/webui/{preview-race,router,report-polls}.test.mjs` 共 29/29 通过，另以 `--test-name-pattern='^three observing pages'` 运行 `tests/webui/browser.test.mjs` 通过 1 项。未接实板或串口。

### 选路异常与故障时身份

管理服务保留触发隔离的那次模拟回读。执行器稍后遇到同一目标的同次隔离时，不再用先前核对过的 UID 覆盖它。任务报告的 `items[].actual_uid` 是选路阶段的值，`items[].route_fault` 单列故障时的代次、原因、目标及预期和观测 UID。回读过期或适配器失联时，观测 UID 为 `null`。复核成功不改变早前故障记录。

`node --test --test-name-pattern='first failing route readback|mobile shows UID' tests/webui/{jobs,browser}.test.mjs` 注入瞬时 UID 改变、另一目标、离线及过期回读，核对未调用模拟写入、未切到下一目标、隔离与告警只各记一次，并在手机端检查冲突详情。

### 断线与通路持有者

浏览器失联时保留带时间的上次观测、终端收发记录和本地草稿，撤下当前身份、调试通路与选择代次的核验结论。重连后只有服务实例、映射、用途、目标和选择代次均一致的会话可重新订阅并续租。接收或发送均不转交给后来者，草稿不自动重发。服务仍独立管理租约和模拟更新。

`node --test --test-name-pattern='offline terminal|rejoining the same' tests/webui/browser.test.mjs` 以两个独立 Chromium 上下文测试断线、租约到期、另一页面申请、重连及回读身份变化。桌面和手机截图位于 `tests/webui/test-results/terminal-disconnected.png`、`terminal-replaced-mobile.png`。

### 事件连接在线时丢失续租回执

终端每 6 秒尝试续租。即使页面显示“服务已连接”，HTTP 续租结果仍可能未知。此时页面暂停发送，撤下已确认目标和选择代次，通过原有 WebSocket 的订阅接口重新核实同一会话及帧游标。核实通过后才允许恢复正常收发。订阅本身不延长租期，也不发送串口数据。服务确认租约过期或通路已转交时，旧页面撤下释放入口，保留原草稿和收发记录，不再占住目标选择器。

```sh
node --test --test-name-pattern='^lost terminal renewal' tests/webui/browser.test.mjs
```

2026-12-29 在 Linux 回环内存服务中让续租成功后丢失 HTTP 回执，只延迟会话订阅的确认，公共事件持续送达。390 像素终端先恢复原会话，再模拟租期到期、另一页面接管并补到迟到的旧确认。两轮保留相同草稿和原来的两帧，只有一次用户发送。用相同测试替换到 9a82eed 的隔离副本，在首次续租核验处失败。修正后相关浏览器 13 项、终端与路由等接口和状态 40 项通过。未修改后端租期、设备操作和路由仲裁。

### Host 命令口与独立控制台

服务端只从 `MockHost.inspect(target_id)` 取得当前模拟所有权与在途任务。Host 初始化时记录其链路类型，之后更改清单中的端口名、提示或安全探测标志不会移交命令口。`target.host` 供界面展示，不能授权发送。Host 返回的 `observed_at_ms` 是最近状态变化时间，长时间空闲依然允许安全探测。选路回读另按独立的 1 秒时限核对。

- `Host command link` 在仲裁器创建前和创建后分别给 MCU 04 设置错误的端口用途、安全标志和显示状态。在无在途任务、命令与 DMA 等待中、只等 DMA 以及 Host 失联时，均不准通过终端或轮询向该目标发送。手机界面的刷新和申请按钮同步禁用。
- `live Host ownership` 在 MCU 02 的有效 REPORT 后，依次模拟所有权变化、未归还的命令、DMA、窗口、依赖、证据缺失或适配器异常。后续帧须被阻断，观测时间不更新。对照用例中 MCU 00 的独立控制台可与正常 Host 计算并行。
- `selector deadline` 使用过期的独立选择器回读和模拟适配器故障，确认旧读取无权继续发送，共享组在重新同步前保持隔离。

## 待验证

网页导入的候选配置仍为 `generator_verified=false`。只有上述登记样例可选用受限 Linux 离线重建，未执行实板操作。UI4 需要正式设备映射与调试板协议。真实 Host、独立遥测、串口、探针、真实烧录和板级自检均未验证。
